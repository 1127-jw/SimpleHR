import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from app.core.config import get_settings
from app.core.redis_client import init_redis, close_redis
from app.core.http_client import close_http_client
from app.core.logging_config import setup_logging, stop_logging

logger = logging.getLogger(__name__)
settings = get_settings()

# 模块级标记：startup 探针（/startupz）读取。
# 放在这里而不是每次查状态，是为了让探针「零依赖、零 IO」。
_started = False


def is_started() -> bool:
    """应用初始化是否全部完成（供 /startupz 探针使用）。"""
    return _started


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理。"""
    global _started
    from app.core.checkpointer import init_checkpointer, close_checkpointer
    from app.core.tracing import init_tracing, shutdown_tracing
    from app.tasks.timeout_tasks import TimeoutSweepManager
    from app.tasks.mail_submission_tasks import MailSubmissionSweepManager
    from app.tasks.metrics_sampler import MetricsSampler
    from utils.emailbot.mail_manager import MailManager

    setup_logging(level="INFO")
    await init_redis()
    await init_checkpointer()

    # 链路追踪（阶段四）：先于业务初始化，启动路径上也会留下 span
    if init_tracing(app, settings):
        logger.info("链路追踪已启用 → %s", settings.OTEL_EXPORTER_OTLP_ENDPOINT)

    await MailManager.init(
        imap_host=os.getenv("IMAP_HOST", "imap.163.com"),
        smtp_host=os.getenv("SMTP_HOST", "smtp.163.com"),
        smtp_port=int(os.getenv("SMTP_PORT", "465")),
        email=os.getenv("MAIL_USERNAME"),
        password=os.getenv("MAIL_PASSWORD"),
        # IMAP socket 超时：对端假死时避免重连线程永久挂起
        imap_timeout=float(os.getenv("IMAP_TIMEOUT", "10")),
    )

    # 邮件回复超时巡检的生命周期管理器。
    await TimeoutSweepManager.init()
    # 待确认投递超期巡检的生命周期管理器
    await MailSubmissionSweepManager.init()
    # 指标采样（日志链路健康 / 候选人状态分布）
    await MetricsSampler.init()

    # 初始化全部完成（含较慢的 IMAP 连接）——此后 /startupz 才返回 200
    _started = True

    yield

    _started = False
    await MetricsSampler.close()
    await MailSubmissionSweepManager.close()
    await TimeoutSweepManager.close()
    await MailManager.close()
    await close_redis()
    await close_http_client()
    await close_checkpointer()
    shutdown_tracing()      # 放在最后：先把业务 span flush 完
    stop_logging()