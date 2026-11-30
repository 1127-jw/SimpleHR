"""健康检查路由：liveness / startup / readiness。

- /healthz   只证明进程活着（不查依赖）       → liveness 探针
- /startupz  应用初始化完成                    → startup 探针
- /readyz    依赖（PG / Redis）可用，结果缓存  → readiness 探针

三个端点必须分开：用 readiness 当 liveness 会让「DB 抖动」升级成「容器重启」，
反而放大故障。详见 docs/monitoring-alerting-healthcheck.md §1。
"""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.db import AsyncSessionFactory
from app.core.redis_client import get_redis

router = APIRouter(tags=["health"])

# readiness 结果缓存：探针每 10s 一次，不能每次真打 DB/Redis
_READY_CACHE: dict = {"at": 0.0, "body": None, "status": 503}
_READY_TTL_SECONDS = 5.0
# 单飞锁：并发探针同时到达时，只让一个真去打依赖，其余等它的结果。
# 没有它的话，一次探针风暴就会变成 N 次 DB+Redis 查询。
_READY_LOCK = asyncio.Lock()


def _cached_response() -> JSONResponse | None:
    """缓存仍在有效期内就返回它，否则 None（调用方需持锁调用）。"""
    cached = _READY_CACHE
    if cached["body"] is None:
        return None
    if time.monotonic() - cached["at"] >= _READY_TTL_SECONDS:
        return None
    return JSONResponse(status_code=cached["status"], content=cached["body"])


@router.get("/healthz", summary="存活探针")
async def healthz():
    """只证明进程活着。依赖挂了不应触发容器重启。"""
    return {"status": "ok"}


@router.get("/startupz", summary="启动探针")
async def startupz():
    """lifespan 初始化完成后才返回 200（见 app/core/lifespan.py）。"""
    from app.core.lifespan import is_started

    if not is_started():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="starting"
        )
    return {"status": "ok"}


@router.get("/readyz", summary="就绪探针")
async def readyz():
    """依赖可用才返回 200；结果缓存 5 秒，避免探针打爆依赖。
    两个关键点：

    1. **单飞（single-flight）**：并发探针只让一个真去打 DB/Redis，
       其余等待并复用结果。
    2. **时间戳在检查完成后打点**：如果在函数开头记 ``now``，
       一次耗时 4 秒的慢检查会让缓存在结果刚写回时就已「过期」，
       等于没有缓存。

    注意 ``get_redis()`` 是**同步** getter（11-18 起），未初始化时会抛
    RuntimeError —— 这里必须兜住，否则探针自己 500。
    """
    # 快路径：无锁读缓存
    cached = _cached_response()
    if cached is not None:
        return cached

    async with _READY_LOCK:
        # 双检：等锁期间可能已被并发的那个请求刷新
        cached = _cached_response()
        if cached is not None:
            return cached

        checks: dict[str, str] = {}

        try:
            async with AsyncSessionFactory() as session:
                await session.execute(text("SELECT 1"))
            checks["postgres"] = "ok"
        except Exception as e:  # noqa: BLE001 - 探针要兜住任何异常
            checks["postgres"] = f"error: {type(e).__name__}"

        try:
            await get_redis().ping()
            checks["redis"] = "ok"
        except Exception as e:  # noqa: BLE001
            checks["redis"] = f"error: {type(e).__name__}"

        healthy = all(v == "ok" for v in checks.values())
        body = {"status": "ok" if healthy else "degraded", "checks": checks}
        code = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE

        # ⚠️ 在完成检查后打点：TTL 应该衡量「结果的新鲜度」
        _READY_CACHE.update({"at": time.monotonic(), "body": body, "status": code})
        return JSONResponse(status_code=code, content=body)
