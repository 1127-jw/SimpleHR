"""Prometheus 指标定义（进程级单例，import 即注册到默认 Registry）。

命名规范：simplejob_<域>_<指标>_[单位]
标签规范：只允许低基数标签（status/node/service/result/reason），
          **禁止** candidate_id / email / user_id 等高基数值
          （它们属于日志和链路，不属于指标）。
"""
from __future__ import annotations

import time
from typing import Mapping

from prometheus_client import Counter, Gauge, Histogram

# ==================== 登录 / 鉴权 ====================
LOGIN_FAILED = Counter(
    "simplejob_login_failed_total",
    "登录失败次数",
    ["reason"],        # invalid_credentials / user_inactive / other
)
LOGIN_RATE_LIMITED = Counter(
    "simplejob_login_rate_limited_total",
    "登录限流触发次数",
    ["dimension"],     # ip / email
)
TOKEN_REFRESH_FAILED = Counter(
    "simplejob_token_refresh_failed_total",
    "刷新令牌失败次数",
    ["reason"],        # expired / invalid / wrong_type / revoked
)

# ==================== 简历 ====================
RESUME_UPLOAD_TOTAL = Counter("simplejob_resume_upload_total", "简历上传次数")
RESUME_PARSE_FAIL_TOTAL = Counter(
    "simplejob_resume_parse_fail_total", "简历解析失败次数", ["stage"]   # ocr / llm / io
)
RESUME_PARSE_DURATION = Histogram(
    "simplejob_resume_parse_duration_seconds",
    "简历解析耗时（秒）",
    buckets=[1, 5, 10, 30, 60, 120, 300],
)
RESUME_DOWNLOAD_TOTAL = Counter(
    "simplejob_resume_download_total",
    "简历下载次数",
    ["result"],        # ok / denied / missing
)

# ==================== 工作流（LangGraph） ====================
WORKFLOW_STAGE_TOTAL = Counter(
    "simplejob_workflow_stage_total",
    "工作流阶段完成次数",
    ["stage", "result"],   # result: ok / error
)
WORKFLOW_NODE_DURATION = Histogram(
    "simplejob_workflow_node_duration_seconds",
    "工作流节点耗时（秒）",
    ["node"],
    buckets=[0.1, 0.5, 1, 2, 5, 10, 30, 60],
)
WORKFLOW_NODE_FAIL_TOTAL = Counter(
    "simplejob_workflow_node_fail_total",
    "工作流节点失败次数",
    ["node"],
)

# ==================== 外部服务（OCR / AI / 钉钉 / 邮件） ====================
EXT_REQUEST_TOTAL = Counter(
    "simplejob_external_request_total",
    "外部服务调用次数",
    ["service", "result"],   # result: ok / error
)
EXT_REQUEST_DURATION = Histogram(
    "simplejob_external_request_duration_seconds",
    "外部服务耗时（秒）",
    ["service"],
    buckets=[0.1, 0.5, 1, 2, 5, 10, 30, 600],
)

# ==================== 后台任务调度健康 ====================
# ⚠️ 不要用固定静默阈值：周期巡检生产走 daily_times（默认 08:00,12:00,17:00,24:00），
#    最大间隔 8 小时；邮件轮询固定 15 秒。阈值必须由调度配置推导，见 §2.5。
BG_TASK_LAST_RUN = Gauge(
    "simplejob_bg_task_last_run_seconds",
    "后台任务最后一次【成功】执行的时间戳（失败不更新）",
    ["job"],
    multiprocess_mode="mostrecent",
)
BG_TASK_EXPECTED_INTERVAL = Gauge(
    "simplejob_bg_task_expected_interval_seconds",
    "后台任务的期望执行间隔（由调度配置推导）",
    ["job"],
    multiprocess_mode="mostrecent",
)
BG_TASK_CONSECUTIVE_FAILURES = Gauge(
    "simplejob_bg_task_consecutive_failures",
    "后台任务连续失败次数（重试耗尽才 +1）",
    ["job"],
    multiprocess_mode="max",
)

def heartbeat(job: str, expected_interval_seconds: float, ok: bool = True) -> None:
    """后台任务每轮调用一次。

    **由 ``PeriodicTaskManager`` 基类统一调用**（见 §2.5.2），
    业务 ``_run_once`` 里不要再自己调，否则新任务容易漏埋点。

    Args:
        job: 任务标识，统一用 ``PeriodicTaskManager._log_name()``
            （形如 ``MailPollTimer:邮件轮询``）。
        expected_interval_seconds: 相邻两次执行的最大间隔（秒）。
            `interval` 模式 = 配置间隔；`daily_times` 模式 = 时刻表最大间隔。
        ok: 本轮是否成功。False 时只更新期望间隔，**不刷新成功时间**。
    """
    BG_TASK_EXPECTED_INTERVAL.labels(job=job).set(expected_interval_seconds)
    if ok:
        # 失败不刷新：否则「任务卡死」会被自己的失败心跳掩盖成正常运行
        BG_TASK_LAST_RUN.labels(job=job).set(time.time())


# ==================== 日志链路（项目特有） ====================
LOG_QUEUE_SIZE = Gauge(
    "simplejob_log_queue_size",
    "日志队列积压条数",
    multiprocess_mode="mostrecent",
)
LOG_LISTENER_ALIVE = Gauge(
    "simplejob_log_listener_alive",
    "日志监听进程是否存活（1/0）",
    multiprocess_mode="max",
)


def sample_log_pipeline(queue, listener_process) -> None:
    """采样日志链路健康。由定时任务周期性调用。

    监听进程静默死亡后：应用照常打日志，文件却不再增长，而且没人知道。
    """
    try:
        LOG_QUEUE_SIZE.set(queue.qsize() if queue is not None else 0)
    except Exception:  # noqa: BLE001 - 采样失败不应影响主流程
        LOG_QUEUE_SIZE.set(0)
    LOG_LISTENER_ALIVE.set(
        1 if (listener_process is not None and listener_process.is_alive()) else 0
    )


# ==================== 业务分布（看板/告警用） ====================
CANDIDATE_STATUS = Gauge(
    "simplejob_candidate_status_count",
    "候选人状态分布",
    ["status"],
    multiprocess_mode="mostrecent",
)


# 上一次采样到的状态集合：用来清理「已经归零/消失」的状态。
# 多进程下每个 worker 各存一份（配合 multiprocess_mode="mostrecent"，
# 任一路径写入即生效），单 worker 场景就是唯一事实来源。
_LAST_CANDIDATE_STATUSES: set = set()


def reset_candidate_status_cache() -> None:
    """清空状态缓存（供测试 / 手动复位用）。"""
    _LAST_CANDIDATE_STATUSES.clear()


def set_candidate_status(counts: Mapping[str, int]) -> None:
    """按候选人状态写 Gauge，并**清理已经消失的状态**。

    注意两点：

    1. 只能 ``.set()`` 已存在的 status，不要 ``inc()``——否则重启后数值会累加。
    2. **必须把上一轮有、这一轮没有的状态置 0**。Gauge 一旦写过某个 label
       就会永久留在序列里；只增不减的话，「状态从 60 变成不存在」之后
       指标仍停在 60，`CandidateStuckProcessing` 之类的告警再也归不了零。
    """
    global _LAST_CANDIDATE_STATUSES

    current = {str(status_name) for status_name in counts}

    # 先清掉消失的，避免残留旧值
    for stale in _LAST_CANDIDATE_STATUSES - current:
        CANDIDATE_STATUS.labels(status=stale).set(0)

    for status_name, count in counts.items():
        CANDIDATE_STATUS.labels(status=str(status_name)).set(int(count))

    _LAST_CANDIDATE_STATUSES = current


# ==================== 调度模式（防御性） ====================
# 调度模式由 Settings.PERIODIC_TASK_MODE 按 DEBUG 推导：
# 生产若误设 DEBUG=True，巡检会从「每日时刻」退化成「每 15 秒一轮」。
DEBUG_MODE_IN_PRODUCTION = Gauge(
    "simplejob_debug_mode_in_production",
    "生产环境是否误开 DEBUG（1=是，后台巡检退化为 15 秒一轮）",
    multiprocess_mode="max",
)


def init_defensive_metrics(settings) -> None:
    """启动时设置不随时间变化的防御性指标。"""
    is_prod_debug = str(settings.environment).lower() == "production" and bool(settings.debug)
    DEBUG_MODE_IN_PRODUCTION.set(1 if is_prod_debug else 0)
