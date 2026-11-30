"""健康检查三端点的回归测试（阶段一）。

验证「三个端点各司其职」的核心契约：
* /healthz 只证明进程活着 —— 依赖挂了也必须 200
* /startupz 反映初始化是否完成
* /readyz 反映依赖是否可用 —— 503 但不影响 /healthz
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.routers.health_router as hr


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, *args, **kwargs):
        return None


class _Redis:
    def __init__(self, ok: bool = True):
        self._ok = ok

    async def ping(self):
        if not self._ok:
            raise RuntimeError("Redis 未初始化")
        return True


@pytest.fixture
def client(monkeypatch):
    """只挂健康检查路由的最小 app，依赖用替身。"""
    app = FastAPI()
    app.include_router(hr.router)

    monkeypatch.setattr(hr, "AsyncSessionFactory", lambda: _Session())
    monkeypatch.setattr(hr, "get_redis", lambda: _Redis(ok=True))
    monkeypatch.setattr("app.core.lifespan.is_started", lambda: False)

    # 每个用例都用干净的缓存
    hr._READY_CACHE.update({"at": 0.0, "body": None, "status": 503})
    return TestClient(app)


def test_healthz_always_ok_even_if_dependencies_down(client, monkeypatch):
    """liveness 不查依赖：Redis/PG 全挂也必须 200，否则会误触发重启。"""
    monkeypatch.setattr(hr, "get_redis", lambda: _Redis(ok=False))

    class _DownSession:
        async def __aenter__(self):
            raise RuntimeError("db down")

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(hr, "AsyncSessionFactory", lambda: _DownSession())

    assert client.get("/healthz").status_code == 200


def test_readyz_ok_when_dependencies_up(client):
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json()["checks"] == {"postgres": "ok", "redis": "ok"}


def test_readyz_degraded_when_redis_down_but_healthz_still_ok(client, monkeypatch):
    """readiness 失败 → 503；但 liveness 不受影响（这是三个端点存在的意义）。"""
    monkeypatch.setattr(hr, "get_redis", lambda: _Redis(ok=False))

    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["status"] == "degraded"
    assert r.json()["checks"]["redis"].startswith("error:")

    assert client.get("/healthz").status_code == 200


def test_readyz_degraded_when_postgres_down(client, monkeypatch):
    class _DownSession:
        async def __aenter__(self):
            raise RuntimeError("db down")

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(hr, "AsyncSessionFactory", lambda: _DownSession())

    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["postgres"].startswith("error:")


def test_readyz_caches_result(client, monkeypatch):
    """结果缓存 5 秒：依赖恢复后不会立刻翻正（避免探针反复穿透）。"""
    monkeypatch.setattr(hr, "get_redis", lambda: _Redis(ok=False))
    assert client.get("/readyz").status_code == 503

    # 依赖已恢复，但缓存未过期 → 仍是 503
    monkeypatch.setattr(hr, "get_redis", lambda: _Redis(ok=True))
    assert client.get("/readyz").status_code == 503

    # 过期后重新探测
    hr._READY_CACHE["at"] = 0.0
    assert client.get("/readyz").status_code == 200


def test_startupz_reflects_lifespan_flag(client, monkeypatch):
    assert client.get("/startupz").status_code == 503

    monkeypatch.setattr("app.core.lifespan.is_started", lambda: True)
    assert client.get("/startupz").status_code == 200


def test_submodule_is_not_shadowed_by_alias():
    """回归：包属性必须仍是子模块，不能被 router 别名覆盖。

    曾经 ``app/routers/__init__.py`` 在模块层写
    ``from app.routers.health_router import router as health_router``，
    导致 ``import app.routers.health_router as m`` 拿到 APIRouter。
    """
    import types

    import app.routers

    attr = getattr(app.routers, "health_router", None)
    assert isinstance(attr, types.ModuleType), (
        f"app.routers.health_router 被覆盖成了 {type(attr).__name__}，"
        "外部 `import app.routers.health_router as m` 会拿到错误对象"
    )

    # 所有子路由模块都应可被 import ... as 正常拿到
    for name in (
        "user_router",
        "position_router",
        "candidate_router",
        "mail_submission_router",
        "mail_review_router",
        "calendar_router",
        "health_router",
    ):
        module = __import__(f"app.routers.{name}", fromlist=["router"])
        assert isinstance(module, types.ModuleType), f"app.routers.{name} 不是模块"
