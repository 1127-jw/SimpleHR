"""后台任务「失败却刷新成功心跳」的回归测试。

背景：``PeriodicTaskManager`` 的心跳语义是「本轮没抛异常 = 成功」。
但若干子类把失败吞掉了，导致：

* Redis 故障 → ``return 0`` → 监控显示健康
* 候选人推进失败 → 记完日志继续 → 监控显示健康
* 状态采样失败 → ``return`` → 指标停更、监控显示健康

本文件锁死这三条路径：**失败必须以异常形式冒泡到基类**。
"""
from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import patch

import pytest

from app.models.candidate import CandidateStatusEnum
from app.tasks import metrics_sampler, timeout_tasks
from app.workflow.candidate_state import EMAIL_REPLY_INTERRUPT, is_waiting_on
from langgraph.types import Interrupt


# ==================== 公共替身 ====================

class _Tx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    """够用的 session 替身；``execute`` 返回可配置结果。"""

    def __init__(self, value=None, *, raises: Exception | None = None):
        self._value = value
        self._raises = raises
        self.status_to_return = CandidateStatusEnum.NEGOTIATING

    def begin(self):
        return _Tx()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, statement):
        if self._raises is not None:
            raise self._raises
        return _ScalarResult(self._value)


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


# ==================== 1. Redis 故障不能算成功 ====================

async def test_sweep_raises_when_redis_unavailable(monkeypatch):
    """Redis 挂掉时必须抛异常，否则基类刷新「成功」心跳。"""
    monkeypatch.setattr(timeout_tasks.settings, "GRAPH_OPEN", True)

    def _boom():
        raise RuntimeError("Redis 未初始化")

    monkeypatch.setattr(timeout_tasks, "get_redis", _boom)

    with pytest.raises(RuntimeError, match="Redis"):
        await timeout_tasks.sweep_stale_email_replies()


async def test_sweep_lock_miss_is_not_failure(monkeypatch, fake_redis):
    """抢不到锁 = 别的 worker 在跑，这是正常情况，不该记为失败。"""
    monkeypatch.setattr(timeout_tasks.settings, "GRAPH_OPEN", True)
    monkeypatch.setattr(timeout_tasks, "get_redis", lambda: fake_redis)

    # 先占住锁
    await fake_redis.set(timeout_tasks._SWEEP_LOCK_KEY, "other-worker", ex=60)

    swept = await timeout_tasks.sweep_stale_email_replies()
    assert swept == 0


# ==================== 2. 采样失败不能算成功 ====================

async def test_sampler_raises_when_status_query_fails(monkeypatch):
    """候选人状态查询失败必须冒泡，否则指标停更而监控显示健康。"""
    broken = _Session(raises=RuntimeError("DB down"))
    monkeypatch.setattr(metrics_sampler, "AsyncSessionFactory", lambda: broken)

    with pytest.raises(RuntimeError, match="指标采样失败"):
        await metrics_sampler.MetricsSampler._run_once()


async def test_sampler_success_when_both_ok(monkeypatch):
    """两项都成功时不该抛。"""

    async def _ok_log_pipeline(cls):
        return None

    async def _ok_candidate_status(cls):
        return None

    monkeypatch.setattr(
        metrics_sampler.MetricsSampler,
        "_sample_log_pipeline",
        classmethod(_ok_log_pipeline),
    )
    monkeypatch.setattr(
        metrics_sampler.MetricsSampler,
        "_sample_candidate_status",
        classmethod(_ok_candidate_status),
    )

    await metrics_sampler.MetricsSampler._run_once()   # 不该抛


# ==================== 3. 全部推进失败不能算成功 ====================

@dataclass
class _Row:
    candidate_id: str = "cand-001"
    candidate_email: str = "c@example.com"


class _StubGraph:
    """aget_state 放行、ainvoke 必失败的图替身。"""

    def __init__(self):
        self.resumed = []

    async def aget_state(self, config):
        class _Snap:
            interrupts = [Interrupt(value=EMAIL_REPLY_INTERRUPT)]

        return _Snap()

    async def ainvoke(self, cmd, config):
        raise RuntimeError("resume failed")


async def test_sweep_raises_when_all_candidates_fail(monkeypatch, fake_redis):
    """本轮处理了 N 个但全失败 → 系统性问题，必须抛给基类记为执行失败。"""
    monkeypatch.setattr(timeout_tasks.settings, "GRAPH_OPEN", True)
    monkeypatch.setattr(timeout_tasks, "get_redis", lambda: fake_redis)

    session = _Session(value=CandidateStatusEnum.NEGOTIATING)
    monkeypatch.setattr(timeout_tasks, "AsyncSessionFactory", lambda: session)

    class _HistoryRepo:
        def __init__(self, s=None):
            pass

        async def list_stale_negotiating(self, cutoff, limit=200):
            return [_Row()]

        async def mark_archived(self, cid, *, to_status, from_status=None, **kw):
            return None

    monkeypatch.setattr(timeout_tasks, "CandidateStatusHistoryRepo", _HistoryRepo)

    stub = _StubGraph()
    monkeypatch.setattr(timeout_tasks, "build_candidate_graph", lambda *a, **k: stub)
    monkeypatch.setattr(timeout_tasks, "get_checkpointer", lambda *a, **k: object())

    # mark_candidate_error 会真查库，这里换成空实现
    async def _mark_error(cid, msg, **kw):
        return None

    monkeypatch.setattr(timeout_tasks, "mark_candidate_error", _mark_error)

    with pytest.raises(RuntimeError, match="全部失败"):
        await timeout_tasks.sweep_stale_email_replies()


async def test_sweep_partial_failure_is_tolerated(monkeypatch, fake_redis):
    """部分失败：个别候选人问题已有 PROCESSING_ERROR 兜底，不拖垮整轮心跳。"""
    monkeypatch.setattr(timeout_tasks.settings, "GRAPH_OPEN", True)
    monkeypatch.setattr(timeout_tasks, "get_redis", lambda: fake_redis)

    # 2 个候选人：第一个失败，第二个成功 → 不该抛
    class _FlakyGraph:
        def __init__(self):
            self.calls = 0

        async def aget_state(self, config):
            class _Snap:
                interrupts = [Interrupt(value=EMAIL_REPLY_INTERRUPT)]

            return _Snap()

        async def ainvoke(self, cmd, config):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("boom")
            return {"current_stage": "negotiation_expired"}

    seq_rows = [_Row("cand-001"), _Row("cand-002")]

    class _HistoryRepo:
        def __init__(self, s=None):
            pass

        async def list_stale_negotiating(self, cutoff, limit=200):
            return seq_rows

        async def mark_archived(self, cid, *, to_status, from_status=None, **kw):
            return None

    monkeypatch.setattr(timeout_tasks, "CandidateStatusHistoryRepo", _HistoryRepo)

    graph = _FlakyGraph()
    monkeypatch.setattr(timeout_tasks, "build_candidate_graph", lambda *a, **k: graph)
    monkeypatch.setattr(timeout_tasks, "get_checkpointer", lambda *a, **k: object())

    async def _mark_error(cid, msg, **kw):
        return None

    monkeypatch.setattr(timeout_tasks, "mark_candidate_error", _mark_error)

    # 用一个简单工厂：始终返回同一个 session（状态查询不区分候选人）
    monkeypatch.setattr(timeout_tasks, "AsyncSessionFactory", lambda: _Session(value=CandidateStatusEnum.NEGOTIATING))

    swept = await timeout_tasks.sweep_stale_email_replies()
    assert swept == 1   # 只成功了一个，不算整体失败


# ==================== 4. 中断点身份仍生效（防回归） ====================

def test_interrupt_guard_still_works():
    """挂起的不是等待回复时，即使状态是协商中也不能 resume。"""
    assert is_waiting_on([Interrupt(value=EMAIL_REPLY_INTERRUPT)], EMAIL_REPLY_INTERRUPT)
    assert not is_waiting_on([Interrupt(value="OTHER")], EMAIL_REPLY_INTERRUPT)
