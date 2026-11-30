"""FastAPI 应用入口。

职责：组装应用（中间件、异常处理器、路由、生命周期），不含具体业务逻辑。
"""
import logging
import sys
import asyncio

from fastapi import FastAPI
from prometheus_fastapi_instrumentator import Instrumentator

from app.core.config import get_settings
from app.core.metrics import init_defensive_metrics
from app.middleware import setup_middlewares
from app.core.exception_handlers import setup_exception_handlers
from app.routers import setup_routers
from app.core.lifespan import lifespan

logger = logging.getLogger(__name__)
settings = get_settings()

# Windows 事件循环策略设置（开发环境）
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    import uvicorn.loops.asyncio as _uvicorn_asyncio_loop
    _uvicorn_asyncio_loop.asyncio_loop_factory = lambda use_subprocess=False: asyncio.SelectorEventLoop


# HTTP 延迟直方图的分桶（带 handler 标签的低分辨率桶）。
#
# ⚠️ prometheus-fastapi-instrumentator 默认只有 (0.1, 0.5, 1)，
#    最大有限桶 1 秒 → P95 不可能超过 1s，「P95 > 2s」这类告警永远不触发。
#    这里扩到 30s，同时保持桶数可控（9 个），避免序列数爆炸。
LATENCY_LOWR_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30)


def create_app() -> FastAPI:
    """创建 FastAPI 应用实例。"""
    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        debug=settings.debug,
        lifespan=lifespan,
        # 接口文档一并挂到 /api 下，与业务路由保持同一前缀
        # （本地开发访问 http://127.0.0.1:8000/api/docs）
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
    )

    # 注册中间件
    setup_middlewares(app)
    # 注册异常处理器
    setup_exception_handlers(app)
    # 注册路由（含 /healthz /startupz /readyz）
    setup_routers(app)

    # HTTP RED 指标（http_requests_total / _duration_seconds_bucket）+ /metrics 端点
    # 探针与 metrics 自身不计入业务指标，避免探针流量稀释真实 QPS
    # ⚠️ 指标标签是 method / status / handler：
    #    handler 的值是路由模板路径，如 /candidate/{candidate_id}/resume。
    Instrumentator(
        excluded_handlers=["/metrics", "/healthz", "/readyz", "/startupz"],
    ).instrument(
        app,
        latency_lowr_buckets=LATENCY_LOWR_BUCKETS,
    ).expose(app, endpoint="/metrics", include_in_schema=False)

    # 不随时间变化的防御性指标（如生产误开 DEBUG）
    init_defensive_metrics(settings)

    @app.get("/")
    async def root():
        return {"message": "Hello World"}

    return app


app = create_app()
