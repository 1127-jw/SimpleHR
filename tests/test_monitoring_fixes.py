"""监控链路加固的回归测试（2026-11-24 一批）。

覆盖：
* 候选人状态 Gauge 消失后必须归零（否则 CandidateStuckProcessing 永不归零）
* readiness 探针的**单飞**与**缓存时间戳打点位置**
* Alertmanager 抑制规则的 ``equal`` 维度必须是跨 job 存在的标签
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
import yaml

from app.core import metrics as metrics_mod
from app.routers import health_router as hr


# ==================== 1. 状态 Gauge 残留 ====================

def test_candidate_status_clears_vanished_labels():
    """上一轮有、这一轮没有的状态必须置 0。

    背景：Gauge 一旦写过某个 label 组合就会永久留在序列里，
    只 set 不清理的话「状态从 60 变不存在」之后指标仍停在 60。
    """
    metrics_mod.reset_candidate_status_cache()
    try:
        metrics_mod.set_candidate_status({"待人工确认": 60, "已投递": 3})
        assert metrics_mod.CANDIDATE_STATUS.labels(status="待人工确认")._value.get() == 60

        metrics_mod.set_candidate_status({"已投递": 3})
        assert metrics_mod.CANDIDATE_STATUS.labels(status="待人工确认")._value.get() == 0
        assert metrics_mod.CANDIDATE_STATUS.labels(status="已投递")._value.get() == 3

        # 再来一轮，仍是 0（不会因为反复写而回升）
        metrics_mod.set_candidate_status({"已投递": 5})
        assert metrics_mod.CANDIDATE_STATUS.labels(status="待人工确认")._value.get() == 0
    finally:
        metrics_mod.reset_candidate_status_cache()


def test_candidate_status_handles_churn():
    """状态集合来回变化时不应残留任何旧值。"""
    metrics_mod.reset_candidate_status_cache()
    try:
        metrics_mod.set_candidate_status({"处理异常": 7})
        metrics_mod.set_candidate_status({"面试时间协商中": 2})
        assert metrics_mod.CANDIDATE_STATUS.labels(status="处理异常")._value.get() == 0
        assert metrics_mod.CANDIDATE_STATUS.labels(status="面试时间协商中")._value.get() == 2
    finally:
        metrics_mod.reset_candidate_status_cache()


# ==================== 2. readiness 单飞 + 时间戳 ====================

class _FakeSession:
    def __init__(self, probe):
        self._probe = probe

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, statement):
        await self._probe()


class _SessionFactory:
    def __init__(self, probe):
        self._probe = probe

    def __call__(self):
        return _FakeSession(self._probe)


@pytest.fixture
def ready_env(monkeypatch):
    """构造一个可控的 readyz 环境，返回 (calls, reset)。"""
    calls = {"db": 0, "redis": 0}

    async def _db():
        calls["db"] += 1
        await asyncio.sleep(0.01)

    async def _ping():
        calls["redis"] += 1
        return True

    monkeypatch.setattr(hr, "AsyncSessionFactory", _SessionFactory(_db))
    monkeypatch.setattr(hr, "get_redis", lambda: type("_R", (), {"ping": staticmethod(_ping)})())
    monkeypatch.setattr(hr, "_READY_LOCK", asyncio.Lock())
    monkeypatch.setattr(hr, "_READY_TTL_SECONDS", 5.0)

    def _reset():
        hr._READY_CACHE.update({"at": 0.0, "body": None, "status": 503})

    _reset()
    yield calls, _reset
    _reset()


async def test_readyz_single_flight(ready_env):
    """10 个并发探针只应真打一次 DB / Redis。"""
    calls, _ = ready_env

    responses = await asyncio.gather(*[hr.readyz() for _ in range(10)])

    assert len(responses) == 10
    assert all(r.status_code == 200 for r in responses)
    assert calls["db"] == 1, f"并发探针重复打了 DB：{calls['db']} 次"
    assert calls["redis"] == 1


async def test_readyz_cache_served_without_second_probe(ready_env):
    """缓存在有效期内时不再打依赖。"""
    calls, _ = ready_env

    first = await hr.readyz()
    second = await hr.readyz()

    assert first.status_code == 200 and second.status_code == 200
    assert calls["db"] == 1
    assert calls["redis"] == 1


async def test_readyz_timestamp_taken_after_slow_check(ready_env, monkeypatch):
    """慢检查返回后缓存仍应有效。

    如果 ``at`` 在函数开头打点，一次耗时超过 TTL 的检查会让结果
    刚写回就已「过期」，等于没有缓存。
    """
    monkeypatch.setattr(hr, "_READY_TTL_SECONDS", 0.3)

    calls = {"n": 0}

    async def _db_slow():
        calls["n"] += 1
        await asyncio.sleep(0.6)

    monkeypatch.setattr(hr, "AsyncSessionFactory", _SessionFactory(_db_slow))

    await hr.readyz()
    assert calls["n"] == 1

    # 检查刚结束，缓存必须是新鲜的
    age = time.monotonic() - hr._READY_CACHE["at"]
    assert age < 0.3, f"时间戳疑似在检查开始前打点（age={age:.2f}s）"

    await hr.readyz()
    assert calls["n"] == 1, "慢检查后缓存失效了"


# ==================== 3. Alertmanager 抑制规则 ====================

def test_inhibit_rules_match_on_cluster_not_instance():
    """抑制规则的 equal 必须用跨 job 都存在的标签。

    跨 job 的 instance 完全不同（postgres-exporter:9187 vs blackbox 探针地址），
    聚合类告警更是压根没有 instance——用 instance 做 equal 等于永不匹配。
    ``cluster`` 由 Prometheus external_labels 统一附加，才可靠。
    """
    path = Path(__file__).resolve().parents[1] / "deploy" / "alertmanager" / "alertmanager.yml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))

    rules = config["inhibit_rules"]
    assert rules, "至少应有一条抑制规则"

    for rule in rules:
        assert rule.get("equal") == ["cluster"], (
            f"抑制规则 {rule} 的 equal 应为 ['cluster']"
        )


def test_candidate_stuck_alert_targets_real_enum_values():
    """CandidateStuckProcessing 匹配的状态必须在枚举里真实存在。"""
    from app.models.candidate import CandidateStatusEnum

    path = Path(__file__).resolve().parents[1] / "deploy" / "prometheus" / "alerts.yml"
    groups = yaml.safe_load(path.read_text(encoding="utf-8"))["groups"]

    expr = ""
    for group in groups:
        for rule in group["rules"]:
            if rule["alert"] == "CandidateStuckProcessing":
                expr = rule["expr"]
    assert expr, "没找到 CandidateStuckProcessing 规则"

    valid = {item.value for item in CandidateStatusEnum}
    for name in ("待人工确认", "面试时间协商中", "处理异常"):
        assert name in valid, f"{name} 不在枚举里"
        assert name in expr, f"表达式未包含 {name}"
