import asyncio

import redis.asyncio as redis
from redis.asyncio import ConnectionPool
from app.core.config import get_settings

settings = get_settings()

REDIS_URL = settings.REDIS_URL
pool: ConnectionPool | None = None
redis_client: redis.Redis | None = None

# 启动时探活的重试参数：Redis 作为 service container 启动有先后，
# 给几次重试避免「应用比 Redis 先起来」就直接失败。
REDIS_READY_ATTEMPTS = 5
REDIS_READY_INTERVAL_SECONDS = 1.0


async def init_redis():
    """初始化 Redis 客户端与连接池，并**真的连一次**。

    ⚠️ ``ConnectionPool`` 是**懒连接**的：只 ``from_url()`` 而不实际通信，
    Redis 不可用会推迟到**第一个请求**才暴露（表现为 500），
    应用却看起来「已启动」。所以这里显式 ping，让启动阶段就失败——
    交给编排器/CI 重试，而不是带着坏依赖对外服务。
    """
    global pool, redis_client

    pool = ConnectionPool.from_url(
        REDIS_URL,
        max_connections=20,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=10,
        retry_on_timeout=True,
    )
    redis_client = redis.Redis(connection_pool=pool)

    last_exc: Exception | None = None
    for attempt in range(REDIS_READY_ATTEMPTS):
        try:
            await redis_client.ping()
            return
        except Exception as e:  # noqa: BLE001 - 连接类异常统一重试
            last_exc = e
            if attempt + 1 < REDIS_READY_ATTEMPTS:
                await asyncio.sleep(REDIS_READY_INTERVAL_SECONDS)

    raise RuntimeError(
        f"Redis 连接失败（已重试 {REDIS_READY_ATTEMPTS} 次）：{last_exc}"
    ) from last_exc


async def close_redis():
    global pool, redis_client

    if redis_client:
        await redis_client.aclose()
    if pool:
        await pool.disconnect()


def get_redis() -> redis.Redis:
    """返回全局 Redis 客户端（单例）。

    刻意**不是** async：这里只是取一个模块级单例，没有任何 I/O。

    曾经写成 ``async def``，结果三处调用方漏了 await，拿到的 ``r`` 其实是
    coroutine，一调 ``.set()`` / ``.eval()`` 就报
    ``'coroutine' object has no attribute 'set'`` —— 超时巡检因此连续失败几十轮。
    与 ``get_http_client()`` / ``get_checkpointer()`` 保持同一种写法。
    """
    if redis_client is None:
        raise RuntimeError("Redis 未初始化")
    return redis_client