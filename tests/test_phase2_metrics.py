"""阶段二指标与埋点的回归测试。

覆盖：
* 登录失败 / 限流计数
* 刷新令牌失败分类
* 简历下载的 result 分类（ok / denied / missing）
* 工作流节点失败计数与耗时
* 外部调用代理：成功失败都记、service 推导、显式 service 优先
* 日志链路采样与候选人状态分布
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app.core import auth, metrics
from app.core.metrics import (
    BG_TASK_CONSECUTIVE_FAILURES,
    EXT_REQUEST_DURATION,
    EXT_REQUEST_TOTAL,
    LOG_LISTENER_ALIVE,
    LOG_QUEUE_SIZE,
    RESUME_DOWNLOAD_TOTAL,
    TOKEN_REFRESH_FAILED,
    WORKFLOW_NODE_DURATION,
    WORKFLOW_NODE_FAIL_TOTAL,
    WORKFLOW_STAGE_TOTAL,
)


def _counter(metric, **labels) -> float:
    """读取 Counter 当前值（测试用）。"""
    return float(metric.labels(**labels)._value.get())


def _count_samples(histogram, **labels) -> int:
    """Histogram 已观测到的样本数（读 *_count 样本）。"""
    total = 0
    for mf in histogram.collect():
        for s in mf.samples:
            if s.name.endswith("_count") and all(
                s.labels.get(k) == v for k, v in labels.items()
            ):
                total += int(s.value)
    return total


# ==================== 登录 / 鉴权 ====================

async def test_login_failed_counts_reason(monkeypatch, fake_redis):
    import app.routers.user_router as ur

    async def boom(*args, **kwargs):
        raise HTTPException(status_code=400, detail="邮箱或密码错误")

    monkeypatch.setattr(ur.auth_ser, "authenticate_user", boom)

    req = SimpleNamespace(client=SimpleNamespace(host="1.2.3.4"))
    body = SimpleNamespace(email="a@b.com", password="wrong")
    before = _counter(metrics.LOGIN_FAILED, reason="invalid_credentials")

    with pytest.raises(HTTPException):
        await ur.login(req, body, session=object(), r=fake_redis)

    after_invalid = _counter(metrics.LOGIN_FAILED, reason="invalid_credentials")
    assert after_invalid == before + 1
    # 不应污染其他 reason
    assert _counter(metrics.LOGIN_FAILED, reason="user_inactive") == 0


async def test_login_failed_classified_as_user_inactive(monkeypatch, fake_redis):
    import app.routers.user_router as ur

    async def boom(*args, **kwargs):
        raise HTTPException(status_code=400, detail="账号已被禁用，请联系管理员")

    monkeypatch.setattr(ur.auth_ser, "authenticate_user", boom)

    req = SimpleNamespace(client=SimpleNamespace(host="1.2.3.4"))
    with pytest.raises(HTTPException):
        await ur.login(
            req, SimpleNamespace(email="a@b.com", password="x"),
            session=object(), r=fake_redis,
        )

    assert _counter(metrics.LOGIN_FAILED, reason="user_inactive") >= 1


async def test_login_rate_limited_counts_by_dimension(monkeypatch, fake_redis):
    import app.routers.user_router as ur

    async def limited(*args, **kwargs):
        raise HTTPException(status_code=429, detail="too many")

    monkeypatch.setattr(ur.rate_limit, "enforce", limited)
    req = SimpleNamespace(client=SimpleNamespace(host="1.2.3.4"))

    with pytest.raises(HTTPException):
        await ur.login(
            req, SimpleNamespace(email="a@b.com", password="x"),
            session=object(), r=fake_redis,
        )

    assert _counter(metrics.LOGIN_RATE_LIMITED, dimension="ip") == 1


async def test_token_refresh_failure_classified(monkeypatch):
    """刷新令牌失败要按原因分类，否则「密钥变更」和「用户乱刷」分不开。

    指标是进程级单例，测试里必须用差值断言（其他用例也会累加）。
    """
    before = _counter(TOKEN_REFRESH_FAILED, reason="invalid")
    with pytest.raises(ValueError):
        await auth.refresh_access_token("not-a-jwt", r=None)

    assert _counter(TOKEN_REFRESH_FAILED, reason="invalid") == before + 1


# ==================== 简历下载 ====================

class _NullACME:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def begin(self):
        return _NullACME()


async def test_resume_download_result_labels(monkeypatch):
    import app.routers.candidate_router as cr

    async def not_visible(self, candidate_id, current_user):
        return None

    monkeypatch.setattr(cr.CandidateRepo, "get_for_user", not_visible)

    before = _counter(RESUME_DOWNLOAD_TOTAL, result="denied")
    with pytest.raises(HTTPException) as exc:
        await cr.download_candidate_resume(
            candidate_id="c1",
            session=_FakeSession(),
            current_user=SimpleNamespace(id="u1"),
        )
    assert exc.value.status_code == 404
    assert _counter(RESUME_DOWNLOAD_TOTAL, result="denied") == before + 1


# ==================== 工作流节点 ====================

async def test_node_error_wrapper_records_fail_and_duration():
    from app.core.exceptions import BusinessException
    from app.workflow.error_handler import node_error_wrapper

    @node_error_wrapper
    async def bad_node(state):
        raise BusinessException(message="模拟失败", code="E_TEST")

    state = {"candidate": SimpleNamespace(id="c1"), "current_stage": "scoring"}
    before_fail = _counter(WORKFLOW_NODE_FAIL_TOTAL, node="bad_node")
    before_dur = _count_samples(WORKFLOW_NODE_DURATION, node="bad_node")

    result = await bad_node(state)

    assert result["current_stage"] == "error"
    assert _counter(WORKFLOW_NODE_FAIL_TOTAL, node="bad_node") == before_fail + 1
    assert _count_samples(WORKFLOW_NODE_DURATION, node="bad_node") > before_dur
    # 失败也计入 stage 统计
    assert _counter(WORKFLOW_STAGE_TOTAL, stage="scoring", result="error") >= 1


async def test_node_error_wrapper_records_success_duration():
    from app.workflow.error_handler import node_error_wrapper

    @node_error_wrapper
    async def ok_node(state):
        return {"current_stage": "done"}

    state = {"candidate": SimpleNamespace(id="c1"), "current_stage": "scoring"}
    before_dur = _count_samples(WORKFLOW_NODE_DURATION, node="ok_node")

    await ok_node(state)

    assert _count_samples(WORKFLOW_NODE_DURATION, node="ok_node") > before_dur
    assert _counter(WORKFLOW_STAGE_TOTAL, stage="scoring", result="ok") >= 1


# ==================== 外部调用代理 ====================

def _make_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_external_client_records_success():
    from app.core.http_client import InstrumentedClient, _service_from_url

    async def ok(request):
        return httpx.Response(200, json={"ok": True})

    url = "https://www.example.com/v1/ping"
    service = _service_from_url(url)      # 域名推导（去 www / 去 TLD）
    c = InstrumentedClient(_make_client(ok))
    before = _counter(EXT_REQUEST_TOTAL, service=service, result="ok")

    resp = await c.get(url)

    assert resp.status_code == 200
    assert _counter(EXT_REQUEST_TOTAL, service=service, result="ok") == before + 1


async def test_external_client_records_error(monkeypatch):
    """失败路径也必须计数，否则错误率永远算出 0。"""
    from app.core.http_client import InstrumentedClient, _service_from_url

    async def boom(request):
        raise httpx.ConnectError("connection refused", request=request)

    url = "https://www.example.com/v1/ping"
    service = _service_from_url(url)
    c = InstrumentedClient(_make_client(boom))
    before = _counter(EXT_REQUEST_TOTAL, service=service, result="error")

    with pytest.raises(httpx.ConnectError):
        await c.get(url)

    assert _counter(EXT_REQUEST_TOTAL, service=service, result="error") == before + 1


async def test_external_client_explicit_service_wins():
    from app.core.http_client import InstrumentedClient

    async def ok(request):
        return httpx.Response(200)

    c = InstrumentedClient(_make_client(ok))
    await c.post("https://www.example.com/v1/x", service="dashscope")

    assert _counter(EXT_REQUEST_TOTAL, service="dashscope", result="ok") == 1


def test_service_from_url_low_cardinality():
    from app.core.http_client import _service_from_url

    assert _service_from_url("https://maas.qianwenaiapi.com/v1") == "maas-qianwenaiapi"
    assert _service_from_url("http://localhost:9000/x") == "localhost"


async def test_external_client_counts_4xx_as_error():
    """4xx 必须记成 error——httpx 默认不对 4xx 抛异常。"""
    from app.core.http_client import InstrumentedClient

    async def not_found(request):
        return httpx.Response(404, text="nope")

    c = InstrumentedClient(_make_client(not_found))
    await c.get("https://www.example.com/v1/missing", service="paddleocr")

    assert _counter(EXT_REQUEST_TOTAL, service="paddleocr", result="error") >= 1
    assert _counter(EXT_REQUEST_TOTAL, service="paddleocr", result="ok") == 0


async def test_external_client_counts_5xx_as_error():
    """5xx 同理；这正是「外部服务失败率漏报」的根因。"""
    from app.core.http_client import InstrumentedClient

    async def boom(request):
        return httpx.Response(500, text="server error")

    c = InstrumentedClient(_make_client(boom))
    await c.post("https://www.example.com/v1/x", service="dingtalk")

    assert _counter(EXT_REQUEST_TOTAL, service="dingtalk", result="error") >= 1
    assert _counter(EXT_REQUEST_TOTAL, service="dingtalk", result="ok") == 0


async def test_external_client_3xx_is_success():
    """3xx 不算错误（本项目的外部 API 不会依赖重定向）。"""
    from app.core.http_client import InstrumentedClient, _service_from_url

    async def redirect(request):
        return httpx.Response(302, headers={"Location": "/v2/x"})

    c = InstrumentedClient(_make_client(redirect))
    await c.get("https://www.example.com/v1/redir")

    service = _service_from_url("https://www.example.com/v1/redir")
    assert _counter(EXT_REQUEST_TOTAL, service=service, result="ok") >= 1


# ==================== LLM 调用埋点 ====================
#
# ChatOpenAI 走 openai SDK 自带的 httpx，不经过 InstrumentedClient，
# 必须在调用层显式记录，否则告警规则 service=~"dashscope" 永远算不出失败率。

class _FakeRunnable:
    """够用的 Runnable 替身。"""

    def __init__(self, *, fail: bool = False, delay: float = 0.0):
        self._fail = fail
        self._delay = delay

    async def ainvoke(self, input_, **kwargs):
        if self._delay:
            import asyncio

            await asyncio.sleep(self._delay)
        if self._fail:
            raise RuntimeError("model down")
        return {"text": "ok"}


async def test_ainvoke_llm_records_success():
    from app.agents.llms import LLM_SERVICE, ainvoke_llm

    before = _counter(EXT_REQUEST_TOTAL, service=LLM_SERVICE, result="ok")
    out = await ainvoke_llm(_FakeRunnable(), {"messages": []})

    assert out == {"text": "ok"}
    assert _counter(EXT_REQUEST_TOTAL, service=LLM_SERVICE, result="ok") == before + 1


async def test_ainvoke_llm_records_error():
    from app.agents.llms import LLM_SERVICE, ainvoke_llm

    before = _counter(EXT_REQUEST_TOTAL, service=LLM_SERVICE, result="error")
    with pytest.raises(RuntimeError, match="model down"):
        await ainvoke_llm(_FakeRunnable(fail=True), {"messages": []})

    assert _counter(EXT_REQUEST_TOTAL, service=LLM_SERVICE, result="error") == before + 1


async def test_ainvoke_llm_records_timeout_as_error():
    """超时要记为失败，而不是静默丢失——否则失败率同样失真。"""
    from app.agents.llms import LLM_SERVICE, ainvoke_llm

    before = _counter(EXT_REQUEST_TOTAL, service=LLM_SERVICE, result="error")
    with pytest.raises(TimeoutError):
        await ainvoke_llm(
            _FakeRunnable(delay=0.2), {"messages": []}, timeout=0.01,
        )

    assert _counter(EXT_REQUEST_TOTAL, service=LLM_SERVICE, result="error") == before + 1


async def test_ainvoke_llm_explicit_service_wins():
    """调用方可以覆盖 service（多供应商/多模型时有用）。"""
    from app.agents.llms import ainvoke_llm

    await ainvoke_llm(_FakeRunnable(), {}, service="openai-fallback")
    assert _counter(EXT_REQUEST_TOTAL, service="openai-fallback", result="ok") == 1


# ==================== service 参数必须出现在签名上 ====================
#
# ``get_http_client()`` 返回的是 ``InstrumentedClient``（httpx 的透明代理），
# 额外的 ``service=`` 关键字必须**显式声明**在方法签名里——只靠 ``**kwargs``
# 接收的话，Pylance / PyCharm / mypy 看不到它，会在每个调用点报
# 「意外实参 service」（运行时其实正常，属于误报）。


def test_service_kwarg_is_declared_in_signature():
    import inspect
    import typing

    from app.core.http_client import InstrumentedClient, get_http_client

    for name in (
        "request", "get", "post", "put", "patch",
        "delete", "head", "options", "stream",
    ):
        sig = inspect.signature(getattr(InstrumentedClient, name))
        assert "service" in sig.parameters, f"{name}() 缺少 service 形参"
        assert sig.parameters["service"].kind is inspect.Parameter.KEYWORD_ONLY, (
            f"{name}() 的 service 应为 keyword-only"
        )

    # 工厂函数的返回类型必须标成代理类本身，不能是 httpx.AsyncClient
    hints = typing.get_type_hints(get_http_client)
    assert "InstrumentedClient" in str(hints.get("return")), (
        f"get_http_client 返回类型标注不对: {hints.get('return')}"
    )


# ==================== 日志链路与业务分布 ====================

def test_sample_log_pipeline_alive_and_dead():
    class _Q:
        def qsize(self):
            return 42

    class _P:
        def __init__(self, alive):
            self._alive = alive

        def is_alive(self):
            return self._alive

    metrics.sample_log_pipeline(_Q(), _P(True))
    assert LOG_QUEUE_SIZE._value.get() == 42
    assert LOG_LISTENER_ALIVE._value.get() == 1

    metrics.sample_log_pipeline(_Q(), _P(False))
    assert LOG_LISTENER_ALIVE._value.get() == 0


# ---------------- 日志链路采样：两种部署模式都要覆盖 ----------------
#
# 背景：``_SHARED_QUEUE`` 只在 gunicorn 下存在；uvicorn / 单进程回退用的是
# 进程内 ``QueueListener`` 线程。旧实现看到 ``_SHARED_QUEUE is None`` 就跳过，
# 于是 ``LogListenerDead`` / ``LogQueueBacklog`` 在 uvicorn 形态下永不触发。


def test_pipeline_status_shared_queue_mode(monkeypatch):
    """gunicorn 模式：跨进程队列 + 独立监听进程。"""
    from app.core import logging_config as lc

    class _Q:
        def qsize(self):
            return 7

    class _P:
        def is_alive(self):
            return True

    monkeypatch.setattr(lc, "_SHARED_QUEUE", _Q())
    monkeypatch.setattr(lc, "_LISTENER_PROCESS", _P())
    monkeypatch.setattr(lc, "_listener", None)

    assert lc.log_queue_size() == 7
    assert lc.log_listener_is_alive() is True


def test_pipeline_status_inline_listener_mode(monkeypatch):
    """uvicorn / 单进程回退：监听器是 QueueListener 持有的线程。"""
    from app.core import logging_config as lc

    class _Thread:
        def __init__(self, alive):
            self._alive = alive

        def is_alive(self):
            return self._alive

    class _Listener:
        def __init__(self, alive):
            self._thread = _Thread(alive)

    monkeypatch.setattr(lc, "_SHARED_QUEUE", None)
    monkeypatch.setattr(lc, "_LISTENER_PROCESS", None)
    monkeypatch.setattr(lc, "_listener", _Listener(True))

    assert lc.log_listener_is_alive() is True

    monkeypatch.setattr(lc, "_listener", _Listener(False))
    assert lc.log_listener_is_alive() is False


def test_pipeline_status_uninitialised_is_dead(monkeypatch):
    """lifespan 还没跑时，视为不健康——不能默认『活着』。"""
    from app.core import logging_config as lc

    monkeypatch.setattr(lc, "_SHARED_QUEUE", None)
    monkeypatch.setattr(lc, "_LISTENER_PROCESS", None)
    monkeypatch.setattr(lc, "_listener", None)

    assert lc.log_listener_is_alive() is False


async def test_sampler_writes_metrics_in_inline_mode(monkeypatch):
    """MetricsSampler 在 uvicorn 形态下也必须写出指标（修复前的盲区）。"""
    from app.core import logging_config as lc
    from app.tasks.metrics_sampler import MetricsSampler

    class _Thread:
        def is_alive(self):
            return True

    class _Listener:
        _thread = _Thread()

    monkeypatch.setattr(lc, "_SHARED_QUEUE", None)     # 模拟 uvicorn
    monkeypatch.setattr(lc, "_LISTENER_PROCESS", None)
    monkeypatch.setattr(lc, "_listener", _Listener())

    await MetricsSampler._sample_log_pipeline()

    assert LOG_LISTENER_ALIVE._value.get() == 1


def test_set_candidate_status_overwrites():
    metrics.set_candidate_status({"AI筛选通过": 7, "待面试": 3})
    assert metrics.CANDIDATE_STATUS.labels(status="AI筛选通过")._value.get() == 7

    # 再次设置必须覆盖，不能累加
    metrics.set_candidate_status({"AI筛选通过": 9})
    assert metrics.CANDIDATE_STATUS.labels(status="AI筛选通过")._value.get() == 9


# ==================== 指标命名与标签规范 ====================

def test_no_high_cardinality_label_names():
    """标签白名单：不允许出现 id / email / user_id 之类的高基数维度。"""
    banned = {"candidate_id", "email", "user_id", "request_id", "trace_id", "phone"}
    found = set()
    for name in dir(metrics):
        obj = getattr(metrics, name)
        try:
            labelnames = obj._labelnames
        except AttributeError:
            continue
        found |= (set(labelnames) & banned)
    assert not found, f"发现高基数标签: {found}"


def test_all_gauges_have_multiprocess_mode():
    """多 worker 下 Gauge 必须指定 multiprocess_mode，否则会被覆盖成错值。"""
    for name in dir(metrics):
        obj = getattr(metrics, name)
        if isinstance(obj, metrics.Gauge):
            assert obj._multiprocess_mode in (
                "mostrecent", "max", "min", "sum", "all",
            ), f"{name} 未指定 multiprocess_mode"
