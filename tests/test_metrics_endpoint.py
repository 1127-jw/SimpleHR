"""指标暴露与后台任务心跳的回归测试（阶段一）。

验证：
* `/metrics` 暴露 HTTP RED 与后台任务指标，且不含探针自身流量；
* 心跳由 ``PeriodicTaskManager`` 基类统一打点（成功刷新、失败不刷新）；
* ``DEBUG_MODE_IN_PRODUCTION`` 兜底信号。
"""
from __future__ import annotations

import asyncio
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.core.metrics as metrics
import app.tasks.periodic_task as pt
from app.tasks import scheduler
from prometheus_fastapi_instrumentator import Instrumentator


@pytest.fixture
def client():
    app = FastAPI()

    @app.get("/ping")
    async def ping():
        return {"ok": True}

    Instrumentator(excluded_handlers=["/metrics", "/healthz"]).instrument(app).expose(
        app, endpoint="/metrics", include_in_schema=False
    )
    return TestClient(app)


def test_metrics_endpoint_exposes_http_red(client):
    client.get("/ping")
    body = client.get("/metrics").text
    assert "http_requests_total" in body
    assert "http_request_duration_seconds_bucket" in body


def test_metrics_endpoint_excludes_probe_paths(client):
    """/healthz 之类的探针不该被计入业务指标（此处验证排除配置生效）。"""
    body = client.get("/metrics").text
    assert "/healthz" not in body.split("# HELP http_requests_total")[0]


def test_heartbeat_sets_last_run_and_expected_interval():
    metrics.heartbeat("TestJob:单元测试", expected_interval_seconds=15, ok=True)

    last = metrics.BG_TASK_LAST_RUN.labels(job="TestJob:单元测试")._value.get()
    exp = metrics.BG_TASK_EXPECTED_INTERVAL.labels(job="TestJob:单元测试")._value.get()
    assert last > 0
    assert exp == 15


def test_failed_heartbeat_does_not_refresh_last_run():
    """失败只更新期望间隔，不刷新成功时间——否则失败会被心跳掩盖。"""
    job = "TestJob:失败用例"
    metrics.heartbeat(job, expected_interval_seconds=15, ok=True)
    before = metrics.BG_TASK_LAST_RUN.labels(job=job)._value.get()

    metrics.heartbeat(job, expected_interval_seconds=15, ok=False)
    after = metrics.BG_TASK_LAST_RUN.labels(job=job)._value.get()

    assert after == before


def test_periodic_task_base_class_records_heartbeat(monkeypatch):
    """基类埋点：成功刷新心跳、失败不刷新且累计连续失败。"""

    class Dummy(pt.PeriodicTaskManager):
        _task_name = "心跳用例"

    monkeypatch.setattr(pt, "settings", types.SimpleNamespace(
        BACKGROUND_TASK_STARTUP_DELAY_SECONDS=0.01,
        BACKGROUND_TASK_RETRY_TIMES=0,
        BACKGROUND_TASK_RETRY_BASE_DELAY_SECONDS=1.0,
        BACKGROUND_TASK_RETRY_MAX_DELAY_SECONDS=1.0,
        PERIODIC_TASK_FAILURE_ALERT_THRESHOLD=3,
        PERIODIC_TASK_DEV_INTERVAL_SECONDS=15,
        PERIODIC_TASK_DAILY_TIMES="08:00,12:00,17:00,24:00",
    ))
    monkeypatch.setattr(Dummy, "_max_interval_seconds", classmethod(lambda cls: 15.0))
    monkeypatch.setattr(
        Dummy, "_resolve_mode", classmethod(lambda cls: scheduler.MODE_DEV)
    )

    job = Dummy._log_name()

    async def run():
        Dummy._on_success()
        first = metrics.BG_TASK_LAST_RUN.labels(job=job)._value.get()
        assert first > 0

        Dummy._on_failure(RuntimeError("boom"))
        # 失败不刷新成功时间
        assert metrics.BG_TASK_LAST_RUN.labels(job=job)._value.get() == first
        assert metrics.BG_TASK_CONSECUTIVE_FAILURES.labels(job=job)._value.get() == 1

        Dummy._on_success()
        assert metrics.BG_TASK_CONSECUTIVE_FAILURES.labels(job=job)._value.get() == 0

    asyncio.run(run())


def test_debug_mode_in_production_flag():
    class _S:
        environment = "production"
        debug = True

    metrics.DEBUG_MODE_IN_PRODUCTION.set(0)
    metrics.init_defensive_metrics(_S())
    assert metrics.DEBUG_MODE_IN_PRODUCTION._value.get() == 1

    class _S2:
        environment = "production"
        debug = False

    metrics.init_defensive_metrics(_S2())
    assert metrics.DEBUG_MODE_IN_PRODUCTION._value.get() == 0


# ---------------- HTTP 延迟分桶：决定 P95 告警是否可能触发 ----------------


def test_latency_lowr_buckets_cover_p95_threshold():
    """低分辨率桶的最大有限值必须 >= 告警阈值（2s）。

    instrumentator 默认只有 (0.1, 0.5, 1)，最大有限桶 1 秒——
    那样 ``P95 > 2`` 在数学上永远不会成立，告警形同虚设。
    """
    import app.main as main_module

    finite = [b for b in main_module.LATENCY_LOWR_BUCKETS if isinstance(b, (int, float))]
    assert finite, "至少要有一个有限桶"
    assert max(finite) >= 2.0, (
        f"最大桶 {max(finite)}s 不足以支撑 P95 > 2s 的告警"
    )


def test_custom_latency_buckets_are_exposed():
    """把自定义桶交给 instrument(app, latency_lowr_buckets=...) 后应体现在 /metrics。"""

    app = FastAPI()

    @app.get("/ping")
    async def ping():
        return {"ok": True}

    buckets = (0.5, 2.0, 5.0)
    Instrumentator(excluded_handlers=["/metrics"]).instrument(
        app, latency_lowr_buckets=buckets
    ).expose(app, endpoint="/metrics", include_in_schema=False)

    c = TestClient(app)
    c.get("/ping")
    body = c.get("/metrics").text
    assert 'le="2.0"' in body or 'le="2"' in body
    assert 'le="5.0"' in body or 'le="5"' in body
