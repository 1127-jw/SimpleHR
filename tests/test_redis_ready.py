"""``init_redis`` 必须在启动时真正连一次。

背景：redis-py 的 ConnectionPool 是**懒连接**的。早期实现只 ``from_url()``
就返回，结果 Redis 不可用时应用照样「启动成功」，直到第一个请求
（登录限流 ``eval``）才 500——CI 冒烟测试就是这么挂的。
"""
from __future__ import annotations

import types

import pytest

import app.core.redis_client as rc


class _FakeClient:
    def __init__(self, fail: bool = False):
        self._fail = fail
        self.pings = 0

    async def ping(self):
        self.pings += 1
        if self._fail:
            raise RuntimeError("connection refused")
        return True

    async def aclose(self):
        pass


@pytest.fixture
def fake_redis(monkeypatch):
    """替掉连接池与客户端，只观察 init_redis 有没有真的 ping。"""
    holder: dict = {}

    def _install(client):
        holder["client"] = client
        monkeypatch.setattr(
            rc, "ConnectionPool", types.SimpleNamespace(from_url=lambda *a, **k: object())
        )
        monkeypatch.setattr(rc.redis, "Redis", lambda *a, **k: client)
        monkeypatch.setattr(rc, "pool", None)
        monkeypatch.setattr(rc, "redis_client", None)
        monkeypatch.setattr(rc, "REDIS_READY_ATTEMPTS", 3)
        monkeypatch.setattr(rc, "REDIS_READY_INTERVAL_SECONDS", 0)

    return _install, holder


async def test_init_redis_really_pings(fake_redis):
    install, holder = fake_redis
    client = _FakeClient()
    install(client)

    await rc.init_redis()

    assert client.pings == 1, "init_redis 必须真的连一次（懒连接会掩盖 Redis 不可用）"
    assert rc.get_redis() is client


async def test_init_redis_retries_then_raises(fake_redis):
    """Redis 没起来时，应该在启动阶段就失败，而不是带着坏依赖对外服务。"""
    install, _ = fake_redis
    client = _FakeClient(fail=True)
    install(client)

    with pytest.raises(RuntimeError, match="Redis 连接失败"):
        await rc.init_redis()

    assert client.pings == 3, "应该按 REDIS_READY_ATTEMPTS 重试"
