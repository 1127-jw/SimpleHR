"""LangGraph 节点级链路埋点（``langgraph:<节点名>`` span）的回归测试。

背景：只注册 FastAPIInstrumentor 时，请求下只有 root + BackgroundTask 两层，
图内部完全是黑盒——看不出走到哪一步、哪一步慢、为什么循环。
现在每个被 ``@node_error_wrapper`` 装饰的节点都会开一个 span。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from app.core.exceptions import BusinessException, ExternalServiceError
from app.workflow import error_handler


@pytest.fixture
def exporter(monkeypatch):
    """把模块级 tracer 换成本测试自己的 provider，避免污染全局 SDK。"""
    provider = TracerProvider()
    exp = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exp))
    monkeypatch.setattr(error_handler, "tracer", provider.get_tracer("test"))
    return exp


def _state(candidate_id: str = "cand-1", stage: str = "scoring") -> dict:
    return {
        "candidate": SimpleNamespace(id=candidate_id),
        "current_stage": stage,
    }


def _names(exp) -> dict[str, str]:
    return {format(s.context.span_id, "016x"): s.name for s in exp.get_finished_spans()}


# ==================== 成功路径 ====================

async def test_node_span_created_under_parent(exporter, monkeypatch):
    @error_handler.node_error_wrapper
    async def ok_node(state):
        return {"current_stage": "done"}

    provider_tracer = error_handler.tracer
    with provider_tracer.start_as_current_span("BackgroundTask run_candidate_agent"):
        await ok_node(_state())

    spans = list(exporter.get_finished_spans())
    node_span = next(s for s in spans if s.name == "langgraph:ok_node")
    assert format(node_span.parent.span_id, "016x") == "0000000000000000" or node_span.parent
    assert node_span.status.status_code != StatusCode.ERROR
    assert node_span.attributes["candidate.id"] == "cand-1"
    assert node_span.attributes["stage"] == "scoring"


# ==================== 失败路径 ====================

async def test_business_exception_recorded_on_span(exporter, monkeypatch):
    @error_handler.node_error_wrapper
    async def bad_node(state):
        raise BusinessException(message="模拟业务失败", code="E_TEST")

    result = await bad_node(_state(stage="screening"))

    # 状态图仍要拿到错误状态
    assert result["current_stage"] == "error"
    assert result["error_stage"] == "screening"

    span = next(s for s in exporter.get_finished_spans() if s.name == "langgraph:bad_node")
    assert span.status.status_code == StatusCode.ERROR
    assert any(ev.name == "exception" for ev in span.events)


async def test_external_service_error_also_recorded(exporter, monkeypatch):
    """冒泡给巡检重试的异常也要留在链路上，否则图上只看到「断了」。"""

    @error_handler.node_error_wrapper
    async def infra_node(state):
        raise ExternalServiceError(message="PG 超时", code="E_DB")

    with pytest.raises(ExternalServiceError):
        await infra_node(_state())

    span = next(s for s in exporter.get_finished_spans() if s.name == "langgraph:infra_node")
    assert span.status.status_code == StatusCode.ERROR
    assert any(ev.name == "exception" for ev in span.events)


async def test_unknown_exception_recorded_and_wrapped(exporter, monkeypatch):
    @error_handler.node_error_wrapper
    async def crash_node(state):
        raise RuntimeError("boom")

    with pytest.raises(Exception):
        await crash_node(_state())

    span = next(s for s in exporter.get_finished_spans() if s.name == "langgraph:crash_node")
    assert span.status.status_code == StatusCode.ERROR


# ==================== 与指标口径一致性 ====================

async def test_span_and_metric_fire_together(exporter, monkeypatch):
    """同一个节点失败时，span 与 WORKFLOW_NODE_FAIL_TOTAL 都要有——
    两条观测路径不能互相替代。"""
    from app.core.metrics import WORKFLOW_NODE_FAIL_TOTAL

    @error_handler.node_error_wrapper
    async def flaky(state):
        raise BusinessException(message="x", code="E")

    before = float(WORKFLOW_NODE_FAIL_TOTAL.labels(node="flaky")._value.get())
    await flaky(_state())
    after = float(WORKFLOW_NODE_FAIL_TOTAL.labels(node="flaky")._value.get())

    assert after == before + 1
    assert any(s.name == "langgraph:flaky" for s in exporter.get_finished_spans())
