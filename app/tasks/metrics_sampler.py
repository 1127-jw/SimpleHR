"""指标采样任务：把「没有事件可埋点」的被动状态周期写进 Prometheus。

两件事：

1. **日志链路健康**（队列积压 / 监听器存活）
   两种部署模式都覆盖，具体判断委托给 ``logging_config``：

   * gunicorn（含 ``workers=1``）：``when_ready`` → ``bootstrap_logging()``
     → 跨进程队列 + 独立监听**进程**；
   * uvicorn / 单进程回退：进程内 ``QueueListener`` **线程**。

   > 早先这里判断 ``_SHARED_QUEUE is None`` 就直接 return，导致 uvicorn 形态下
   > 这两个指标永远没有数据，``LogListenerDead`` / ``LogQueueBacklog``
   > 两条告警形同虚设。

2. **候选人状态分布**（看板饼图）
   查一次库写成 Gauge，避免每个列表请求都现场聚合。

固定间隔，不跟随 ``PERIODIC_TASK_MODE``——它是「监控监控本身」的采样器，
频率必须独立可控。
"""
from __future__ import annotations

import logging

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.db import AsyncSessionFactory
from app.core.metrics import (
    LOG_LISTENER_ALIVE,
    LOG_QUEUE_SIZE,
    set_candidate_status,
)
from app.models.candidate import CandidateModel
from app.tasks import scheduler
from app.tasks.periodic_task import PeriodicTaskManager

logger = logging.getLogger(__name__)
settings = get_settings()


class MetricsSampler(PeriodicTaskManager):
    """周期性采样器（固定间隔）。"""

    _task_name = "指标采样"

    # ---------- 调度：恒为 interval ----------

    @classmethod
    def _resolve_mode(cls) -> str:
        return scheduler.MODE_INTERVAL

    @classmethod
    def _next_delay_seconds(cls) -> float:
        return scheduler.delay_seconds(
            cls._resolve_mode(),
            dev_interval=settings.PERIODIC_TASK_DEV_INTERVAL_SECONDS,
            interval_seconds=settings.METRICS_SAMPLE_INTERVAL_SECONDS,
            daily_times=settings.PERIODIC_TASK_DAILY_TIMES,
        )

    @classmethod
    def _max_interval_seconds(cls) -> float:
        return cls._next_delay_seconds()

    # ---------- 采样 ----------

    @classmethod
    async def _run_once(cls) -> None:
        """两项采样互相独立，但任一失败都要抛出去。

        采样失败却正常返回，会让指标停更而监控仍显示「健康」——
        这正是「状态采样失败被监控为健康」的根因。
        """
        errors: list[Exception] = []

        try:
            await cls._sample_log_pipeline()
        except Exception as e:  # noqa: BLE001 - 汇总后统一抛出
            logger.warning("指标采样：日志链路采样失败", exc_info=True)
            errors.append(e)

        try:
            await cls._sample_candidate_status()
        except Exception as e:  # noqa: BLE001
            logger.warning("指标采样：候选人状态采样失败", exc_info=True)
            errors.append(e)

        if errors:
            raise RuntimeError(
                f"指标采样失败 {len(errors)} 项: {errors[0]}"
            )

    @classmethod
    async def _sample_log_pipeline(cls) -> None:
        """采样日志链路健康——**两种部署模式都覆盖**。

        判断逻辑在 ``logging_config``（``log_queue_size`` /
        ``log_listener_is_alive``），那里才知道当前跑的是哪种模式。
        """
        from app.core.logging_config import (
            log_listener_is_alive,
            log_queue_size,
        )

        LOG_QUEUE_SIZE.set(log_queue_size())
        LOG_LISTENER_ALIVE.set(1 if log_listener_is_alive() else 0)

    @classmethod
    async def _sample_candidate_status(cls) -> None:
        # 不吞异常：查询失败必须让基类记为执行失败，否则指标停更 = 监控失明
        async with AsyncSessionFactory() as session:
            rows = (
                await session.execute(
                    select(CandidateModel.status, func.count())
                    .group_by(CandidateModel.status)
                )
            ).all()
        set_candidate_status({str(status): int(count) for status, count in rows})
