# 监控 / 告警 / 健康检查 —— 具体实施方案

> 适用范围：`simplejob`（FastAPI + gunicorn 单 worker + LangGraph + PostgreSQL + Redis + 邮件机器人 + OCR/AI 外部调用）。
>
> 本文只给出「要新增什么、加在哪、怎么配」，**不改动现有业务代码**。所有代码块都是待新增文件 / 待插入片段，落地时按需复制。
>
> 与 `docs/ops_plan.md` §4 的关系：本文是它的**可执行展开版**（补全代码、配置、告警规则、看板与验收）。
>
> **配套入门教程**：[总览篇](./监控告警教程/00-监控告警健康检查-总览.md) —— 0 基础版，讲清楚「为什么要这么做」，含 5 张图解与 PromQL / LogQL 速查。

---

## 0. 方案总览

### 0.1 总体架构

```
                    ┌────────────────────── 采集层 ──────────────────────┐
  FastAPI ──/metrics──► Prometheus ──► Alertmanager ──► 钉钉 / 企微 / 电话 / 邮件
  日志文件 ──Alloy─────► Loki     ──► Grafana（看板 + 日志检索）
  Trace    ──OTel─────► Tempo/Jaeger ──► Grafana（链路下钻）
  合成拨测 ──Cron──────► Pushgateway ──► Prometheus
                    └───────────────────────────────────────────────────┘
```

### 0.2 组件清单

| 层 | 组件 | 作用 | 本项目中的采集对象 |
|---|---|---|---|
| 健康检查 | FastAPI 路由 + Docker/K8s 探针 | 进程/启动/依赖三级探活 | `/healthz` `/startupz` `/readyz` |
| 指标 | Prometheus + Exporter | RED、依赖、业务指标 | `/metrics`、PG/Redis/Node/Blackbox exporter |
| 日志 | Loki + Grafana Alloy | 日志集中、检索、日志告警（Promtail 已 EOL，用 Alloy） | `logs/workflow.log`、`error.log`、`nodes.log`、`audit.log` |
| 追踪 | OpenTelemetry + Tempo | 请求链路、节点耗时 | FastAPI / SQLAlchemy / Redis / httpx / LangGraph 节点 |
| 告警 | Alertmanager | 分级、路由、抑制、静默 | 见 §5.2 规则表 |
| 看板 | Grafana | 总览/依赖/业务/后台任务 | 见 §7 |
| 合成监控 | Cron + Pushgateway | 外部视角拨测 | 复用 `scripts/ci/smoke.py` |

### 0.3 与现有能力的复用

| 现有能力 | 复用方式 |
|---|---|
| `request_id`（`app/core/request_context.py` + 中间件） | 作为日志、指标、追踪的关联键 |
| `logs/audit/audit.log`（JSON Lines） | 安全告警与合规审计数据源（登录、简历下载、删除） |
| `logs/error.log` | 日志告警规则落点（ERROR 突增） |
| `gunicorn` 单 worker（`gunicorn.conf.py`） | 探针与告警按「单点」设计，后台任务与 API 同进程 |
| `app/tasks/scheduler.py`（调度策略） | 后台任务健康检查的阈值全部由它推导（§2.5） |
| `PeriodicTaskManager` / `MailPollTimer` | 心跳 + 重试 + 执行失败告警，避免「进程活着但任务死了」的静默故障（§2.5） |
| CI `scripts/ci/smoke.py` | 改造为定时合成监控（§9） |

### 0.4 实现状态（截至 2026-11-18）

### 0.4 实现状态（截至 2026-11-24）

**✅ 阶段五已落地**（合成监控与运营闭环，见 §12.6）

| 内容 | 位置 |
|---|---|
| 合成探测脚本（外部视角拨测登录链路） | `scripts/ci/synthetics.py` |
| 周期执行（每 5 分钟推 Pushgateway） | `deploy/scripts/synthetics-loop.sh`、compose `synthetics` 服务 |
| 告警：`SyntheticProbeFailing` + 死开关 `MonitoringItselfDown` | `deploy/prometheus/alerts.yml` |
| 合成指标面板 ×2 | `deploy/grafana/dashboards/simplejob-overview.json` |
| Runbook 全量（索引 / 值班模板 / 月度演练清单） | `docs/runbook/README.md` + 25 份单册 |
| 回归测试 | `tests/test_synthetics.py`（11 条） |

> ⬜ **前端 Sentry 未做**（需账号与 DSN，属独立决策）。

**✅ 阶段四已落地**（链路追踪，见 §12.5）

| 内容 | 位置 |
|---|---|
| OTel 初始化 + FastAPI 自动埋点 | `app/core/tracing.py`、`app/core/lifespan.py` |
| 采样 / 开关配置 | `TRACE_ENABLED`、`OTEL_EXPORTER_OTLP_ENDPOINT`、`TRACE_SAMPLE_RATE`（`app/core/config.py`） |
| 日志注入 trace_id / span_id | `app/core/logging_config.py`（扩展 `_RequestIdFilter`） |
| Alloy OTLP 接收 → Tempo | `deploy/loki/alloy.alloy` |
| Tempo 单二进制 | `deploy/tempo/tempo-config.yml`、编排 |
| 依赖 | `opentelemetry-sdk/exporter-otlp/instrumentation-fastapi` |

**✅ 阶段三已落地**（日志与看板，见 §12.4）

| 内容 | 位置 |
|---|---|
| Loki 单二进制 + Ruler | `deploy/loki/loki-config.yml` |
| Alloy 日志采集（River） | `deploy/loki/alloy.alloy` |
| 日志告警 4 条 | `deploy/loki/rules/simplejob.yaml` |
| Grafana 数据源 ×3 | `deploy/grafana/provisioning/datasources/*.yml` |
| 总览看板（13 面板） | `deploy/grafana/dashboards/simplejob-overview.json` |
| 编排启用 loki/alloy/grafana | `deploy/docker-compose.monitoring.yml` |
| 部署产物结构校验 | `tests/test_monitoring_stack.py`（16 条） |
| 采集收敛：postgres/redis/blackbox 内嵌 Alloy | `deploy/loki/alloy.alloy`、`deploy/docker-compose.monitoring.yml`、`deploy/prometheus/prometheus.yml`（§5.3） |

**✅ 阶段二已落地**（指标与告警补全，见 §12.3）

| 内容 | 位置 |
|---|---|
| 15 项自定义指标 | `app/core/metrics.py` |
| 登录失败 / 限流 / 令牌刷新 | `app/routers/user_router.py`、`app/core/auth.py` |
| 简历上传 / 解析 / 下载 | `app/service/candidate_ser.py`、`app/tasks/ocr_tasks.py`、`app/routers/candidate_router.py` |
| 工作流节点耗时 / 失败 / 阶段 | `app/workflow/error_handler.py`（`node_error_wrapper` 内统一埋点） |
| 外部调用（零侵入代理） | `app/core/http_client.py::InstrumentedClient` |
| 日志链路健康 + 候选人状态分布 | `app/tasks/metrics_sampler.py`、`app/core/logging_config.py` |
| 告警规则 22 条（6 group） | `deploy/prometheus/alerts.yml` |
| 抑制规则扩展 | `deploy/alertmanager/alertmanager.yml` |
| Runbook ×10 | `docs/runbook/*.md` |
| 阶段二回归测试 | `tests/test_phase2_metrics.py`（16） |

**✅ 阶段一已落地**（最小可用监控，见 §12.2）

| 内容 | 位置 |
|---|---|
| 健康检查三端点 + 容器探针 | `app/routers/health_router.py`、`app/core/lifespan.py`、`deploy/docker/Dockerfile.backend`、`deploy/docker-compose.yml` |
| `/metrics` + HTTP RED + 后台任务指标 | `app/core/metrics.py`、`app/main.py` |
| 后台任务心跳（基类统一埋点） | `app/tasks/periodic_task.py` |
| Prometheus 配置 + 最小 5 条告警 | `deploy/prometheus/prometheus.yml`、`deploy/prometheus/alerts.yml` |
| Alertmanager + 自建钉钉转发服务 | `deploy/alertmanager/alertmanager.yml`、`deploy/dingtalk-webhook/server.py` |
| 依赖 exporter + Blackbox | `deploy/docker-compose.monitoring.yml`、`deploy/blackbox/blackbox.yml` |
| 阶段一回归测试 | `tests/test_health_router.py`（7）、`tests/test_metrics_endpoint.py`（6）、`tests/test_dingtalk_webhook.py`（8） |

**✅ 后台任务调度与失败处理**（先于阶段一完成，代码已存在、已测）

| 内容 | 位置 |
|---|---|
| 调度策略（按模式算延迟 / 最大间隔，参数按需取值） | `app/tasks/scheduler.py` |
| 失败重试（指数退避） | `app/tasks/retry.py` |
| 邮件轮询计时器（**已并入 `PeriodicTaskManager`**） | `app/tasks/mail_poll_loop.py` |
| 周期任务：启动宽限钩子 + 重试 + `_on_failure`/`[bg_task_alert]` + `_log_name()` | `app/tasks/periodic_task.py` |
| 调度模式 computed field（`PERIODIC_TASK_MODE` / `MAIL_POLL_MODE`） | `app/core/config.py`（见 §6） |
| 中断节点修复（`GraphInterrupt` 不再被吞） | `app/workflow/candidate_nodes/check_availability_node.py` |

> **11-18 的调度简化**（与本文早期版本的重要差异）：
>
> * 周期巡检不再有 `PERIODIC_TASK_SCHEDULING` 三选一，改由
>   `Settings.PERIODIC_TASK_MODE`（computed field）按 **`DEBUG`** 推导：
>   `DEBUG=True` → `dev_interval`（15 秒一轮），`DEBUG=False` → `daily_times`。
> * 邮件轮询不再有模式开关，**恒为固定间隔** `MAIL_POLL_INTERVAL_SECONDS`
>   （默认 **15 秒**），不看 `DEBUG`、不跟随全局。
> * `MailPollTimer` 继承 `PeriodicTaskManager`，**邮件轮询也有连续失败计数与
>   `[bg_task_alert]`**（此前它丢掉 `run_with_retry` 返回值，失败从不计数）。
> * 随之删除：`EMAIL_REPLY_SWEEP_INTERVAL_MINUTES`、`MAIL_SUBMISSION_SWEEP_INTERVAL_MINUTES`、
>   `_interval_setting`、`scheduler.resolve_mode()` / `resolve_following()`。

**⬜ 待落地**（阶段五，见 §12）

| 内容 | 章节 | 阶段 |
|---|---|---|
| 合成监控（Cron + Pushgateway） | §8 / §9 | 五 |
| 死开关（`MonitoringItselfDown`） | §10.3 | 五 |
| Runbook 全量 + 值班 + 演练 | §10.2 / §10.3 | 五 |

> 一句话：**阶段一～四已完成**——从「知道挂了」到「知道为什么挂、影响多大、卡在哪一环」都打通了；
> 剩下的是把监控从「有工具」推进到「有流程」。

---

## 1. 健康检查

### 1.1 三个端点的语义

| 端点 | 语义 | 检查内容 | 失败处置 |
|---|---|---|---|
| `GET /healthz` | 存活（liveness） | 进程在、事件循环未卡死 | 重启容器/进程 |
| `GET /startupz` | 启动完成（startup） | `lifespan` 中 Redis/checkpointer/MailManager/巡检初始化完成 | 就绪前不接流量 |
| `GET /readyz` | 就绪（readiness） | PostgreSQL、Redis（结果缓存 5s） | 从负载均衡摘除，**不重启** |

> **为什么必须分开**：用 readiness 做 liveness，DB 抖动会导致容器被反复重启，放大故障。

### 1.2 新增文件：`app/routers/health_router.py`

```python
"""健康检查路由：liveness / startup / readiness。

- /healthz   只证明进程活着（不查依赖）       → liveness 探针
- /startupz  应用初始化完成                    → startup 探针
- /readyz    依赖（PG / Redis）可用，结果缓存  → readiness 探针
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.db import AsyncSessionFactory
from app.core.redis_client import get_redis

router = APIRouter(tags=["health"])

# readiness 结果缓存：探针每 10s 一次，不能每次真打 DB/Redis
_READY_CACHE: dict = {"at": 0.0, "body": None, "status": 503}
_READY_TTL_SECONDS = 5.0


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
async def readyz(r: Redis = Depends(get_redis)):
    """依赖可用才返回 200；结果缓存 5 秒，避免探针打爆依赖。"""
    now = time.monotonic()
    if now - _READY_CACHE["at"] < _READY_TTL_SECONDS and _READY_CACHE["body"] is not None:
        return JSONResponse(status_code=_READY_CACHE["status"], content=_READY_CACHE["body"])

    checks: dict[str, str] = {}

    try:
        async with AsyncSessionFactory() as session:
            await session.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as e:  # noqa: BLE001 - 探针要兜住任何异常
        checks["postgres"] = f"error: {type(e).__name__}"

    try:
        await r.ping()
        checks["redis"] = "ok"
    except Exception as e:  # noqa: BLE001
        checks["redis"] = f"error: {type(e).__name__}"

    healthy = all(v == "ok" for v in checks.values())
    body = {"status": "ok" if healthy else "degraded", "checks": checks}
    code = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE

    _READY_CACHE.update({"at": now, "body": body, "status": code})
    return JSONResponse(status_code=code, content=body)
```

### 1.3 修改点：`app/routers/__init__.py` 注册路由

> ⚠️ **子路由的 import 必须写在函数内部**，不能写在模块层。
> 模块层的 `from app.routers.health_router import router as health_router` 会把父包属性
> `app.routers.health_router` 从「子模块」覆盖成 `APIRouter`，导致外部
> `import app.routers.health_router as m` 拿到 router 而不是模块（详见
> [change2026-11-23.md §七](./change2026-11-23.md)）。

```python
def setup_routers(app: FastAPI) -> None:
    """注册所有路由。"""
    # 函数内 import：避免别名覆盖 app.routers.<子模块> 属性
    from app.routers.health_router import router as health_router
    from app.routers.user_router import router as user_router
    from app.routers.position_router import router as position_router
    from app.routers.candidate_router import router as candidate_router
    from app.routers.mail_submission_router import router as mail_submission_router

    app.include_router(health_router)          # 健康检查（无业务前缀）
    app.include_router(user_router)
    app.include_router(position_router)
    app.include_router(candidate_router)
    app.include_router(mail_submission_router)
```

### 1.4 修改点：`app/core/lifespan.py` 暴露启动完成标记

```python
# 模块级标记：startup 探针读取
_started = False


def is_started() -> bool:
    return _started


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _started
    from app.core.checkpointer import init_checkpointer, close_checkpointer
    from app.tasks.timeout_tasks import TimeoutSweepManager
    from app.tasks.mail_submission_tasks import MailSubmissionSweepManager
    from utils.emailbot.mail_manager import MailManager

    setup_logging(level="INFO")
    await init_redis()
    await init_checkpointer()
    await MailManager.init(...)
    await TimeoutSweepManager.init()
    await MailSubmissionSweepManager.init()

    _started = True   # ← 新增：初始化全部完成

    yield

    _started = False
    await MailSubmissionSweepManager.close()
    await TimeoutSweepManager.close()
    await MailManager.close()
    await close_redis()
    await close_http_client()
    await close_checkpointer()
    stop_logging()
```

### 1.5 容器探针

**Dockerfile `HEALTHCHECK`**（只判 liveness，`ops_plan.md` 已约定）：

```dockerfile
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1
```

**docker-compose**：

```yaml
  app:
    healthcheck:
      test: ["CMD-SHELL", "curl -fsS http://127.0.0.1:8000/readyz || exit 1"]
      interval: 15s
      timeout: 3s
      retries: 3
      start_period: 40s      # 邮件机器人 IMAP 连接较慢
```

**Kubernetes**：

```yaml
startupProbe:
  httpGet: { path: /startupz, port: 8000 }
  failureThreshold: 30
  periodSeconds: 2
livenessProbe:
  httpGet: { path: /healthz, port: 8000 }
  periodSeconds: 10
  failureThreshold: 3
readinessProbe:
  httpGet: { path: /readyz, port: 8000 }
  periodSeconds: 10
  failureThreshold: 2
```

> ⚠️ 本项目 `gunicorn` 默认 `workers=1`（邮件机器人长连接约束）：**readiness 失败 = 整体不可用**，告警级别要更高；liveness 必须包含后台任务心跳（§2.5），不能只看进程。

---

## 2. 指标监控（Prometheus）

### 2.1 依赖

```bash
uv add prometheus-fastapi-instrumentator   # 自带 HTTP RED 指标
uv add prometheus-client                   # 自定义业务指标
# 可选：链路追踪
uv add opentelemetry-api opentelemetry-sdk opentelemetry-exporter-otlp \
       opentelemetry-instrumentation-fastapi opentelemetry-instrumentation-sqlalchemy \
       opentelemetry-instrumentation-redis opentelemetry-instrumentation-httpx
```

### 2.2 新增文件：`app/core/metrics.py`

```python
"""Prometheus 指标定义（进程级单例，import 即注册到默认 Registry）。

命名规范：simplejob_<域>_<指标>_[单位]
标签规范：只允许低基数标签（status/node/service/result/reason），
          **禁止** candidate_id / email / user_id 等高基数值。
"""
from __future__ import annotations

import time

from prometheus_client import Counter, Gauge, Histogram
from prometheus_client.core import GaugeMetricFamily

# ==================== 登录 / 鉴权 ====================
LOGIN_FAILED = Counter(
    "simplejob_login_failed_total", "登录失败次数", ["reason"]
)
LOGIN_RATE_LIMITED = Counter(
    "simplejob_login_rate_limited_total", "登录限流触发次数"
)
TOKEN_REFRESH_FAILED = Counter(
    "simplejob_token_refresh_failed_total", "刷新令牌失败次数"
)

# ==================== 简历 ====================
RESUME_UPLOAD_TOTAL = Counter("simplejob_resume_upload_total", "简历上传次数")
RESUME_PARSE_FAIL_TOTAL = Counter("simplejob_resume_parse_fail_total", "简历解析失败次数")
RESUME_PARSE_DURATION = Histogram(
    "simplejob_resume_parse_duration_seconds",
    "简历解析耗时（秒）",
    buckets=[1, 5, 10, 30, 60, 120, 300],
)
RESUME_DOWNLOAD_TOTAL = Counter(
    "simplejob_resume_download_total", "简历下载次数", ["result"]   # ok / denied / missing
)

# ==================== 工作流（LangGraph） ====================
WORKFLOW_STAGE_TOTAL = Counter(
    "simplejob_workflow_stage_total", "工作流阶段完成次数", ["stage", "result"]
)
WORKFLOW_NODE_DURATION = Histogram(
    "simplejob_workflow_node_duration_seconds",
    "工作流节点耗时（秒）",
    ["node"],
    buckets=[0.1, 0.5, 1, 2, 5, 10, 30, 60],
)
WORKFLOW_NODE_FAIL_TOTAL = Counter(
    "simplejob_workflow_node_fail_total", "工作流节点失败次数", ["node"]
)

# ==================== 外部服务（OCR / AI / 钉钉 / 邮件） ====================
EXT_REQUEST_TOTAL = Counter(
    "simplejob_external_request_total", "外部服务调用次数", ["service", "result"]
)
EXT_REQUEST_DURATION = Histogram(
    "simplejob_external_request_duration_seconds",
    "外部服务耗时（秒）",
    ["service"],
    buckets=[0.1, 0.5, 1, 2, 5, 10, 30, 600],
)

# ==================== 后台任务调度健康 ====================
# ⚠️ 不要用固定静默阈值：生产环境 PeriodicTaskManager 走 daily_times
#    （默认 08:00,12:00,17:00,24:00），最大间隔 8 小时。
#    阈值必须由任务自己的调度配置推导，见 §2.5。
BG_TASK_LAST_RUN = Gauge(
    "simplejob_bg_task_last_run_seconds",
    "后台任务最后一次【成功】执行的时间戳（失败不更新）",
    ["job"],
)
BG_TASK_EXPECTED_INTERVAL = Gauge(
    "simplejob_bg_task_expected_interval_seconds",
    "后台任务的期望执行间隔（由调度配置推导）",
    ["job"],
)
BG_TASK_CONSECUTIVE_FAILURES = Gauge(
    "simplejob_bg_task_consecutive_failures",
    "后台任务连续失败次数",
    ["job"],
)


def heartbeat(job: str, expected_interval_seconds: float, ok: bool = True) -> None:
    """后台任务每轮调用一次。

    Args:
        expected_interval_seconds: 相邻两次执行的最大间隔（秒）。
            interval 模式 = 配置间隔 × 60；daily_times 模式 = 时刻表最大间隔。
        ok: 本轮是否成功。False 时只更新期望间隔，不刷新成功时间。
    """
    BG_TASK_EXPECTED_INTERVAL.labels(job=job).set(expected_interval_seconds)
    if ok:
        # 失败不刷新：否则「任务卡死」会被自己的失败心跳掩盖成正常运行
        BG_TASK_LAST_RUN.labels(job=job).set(time.time())


# ==================== 调度模式（防御性） ====================
# 调度模式由 Settings.PERIODIC_TASK_MODE 按 DEBUG 推导：
# 生产若误设 DEBUG=True，巡检会从「每日时刻」退化成「每 15 秒一轮」。
DEBUG_MODE_IN_PRODUCTION = Gauge(
    "simplejob_debug_mode_in_production",
    "生产环境是否误开 DEBUG（1=是，后台巡检退化为 15 秒一轮）",
)


# ==================== 日志队列（项目特有） ====================
LOG_QUEUE_SIZE = Gauge("simplejob_log_queue_size", "日志队列积压条数")
LOG_LISTENER_ALIVE = Gauge("simplejob_log_listener_alive", "日志监听进程是否存活")

# ==================== 业务分布（看板/告警用） ====================
CANDIDATE_STATUS = Gauge(
    "simplejob_candidate_status_count", "候选人状态分布", ["status"]
)
```

### 2.3 修改点：`app/main.py` 接入 Instrumentator

```python
from prometheus_fastapi_instrumentator import Instrumentator

def create_app() -> FastAPI:
    app = FastAPI(...)

    setup_middlewares(app)
    setup_exception_handlers(app)
    setup_routers(app)

    # HTTP RED 指标 + /metrics 端点
    # 注意：instrumentator v8 的参数名是 excluded_handlers（列表），不是 excluded_urls
    Instrumentator(
        excluded_handlers=["/metrics", "/healthz", "/readyz", "/startupz"]
    ).instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)

    # 不随时间变化的防御性指标（如生产误开 DEBUG）
    init_defensive_metrics(settings)

    @app.get("/")
    async def root():
        return {"message": "Hello World"}

    return app
```

### 2.3.1 多 worker 下的指标聚合（`GUNICORN_WORKERS > 1` 时必看）

**问题**：`prometheus_client` 的指标是**进程内**的。多 worker 下每个 worker 各有一份
注册表，Prometheus 一次抓取只会落到其中一个 worker —— 另外几个 worker 的指标
**永久丢失**（不是少一点，是整段缺失）。

> 本项目默认 `GUNICORN_WORKERS=1`（邮件机器人长连接约束），所以**当前不受影响**；
> 但 `gunicorn.conf.py` 允许用环境变量调大，一旦调大就会踩。

#### 好消息：instrumentator 已内置支持

`prometheus_fastapi_instrumentator` 的 `expose()` 里已经写了：

```python
# prometheus_fastapi_instrumentator/instrumentation.py
def metrics(request: Request) -> Response:
    ephemeral_registry = self.registry
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:
        ephemeral_registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(ephemeral_registry)   # ← 自动聚合
    ...
    return Response(content=generate_latest(ephemeral_registry))
```

**所以只要设对环境变量，`/metrics` 就会自动聚合所有 worker，不用改代码。**

#### 要配的四件事

| # | 做什么 | 在哪 |
|---|---|---|
| 1 | 设 `PROMETHEUS_MULTIPROC_DIR`（所有 worker 可写的目录） | 环境变量 / compose |
| 2 | 确保目录**预先存在**（prometheus_client 不会自己建） | `gunicorn.conf.py` 的 `when_ready`（已加） |
| 3 | 自定义 Gauge 指定 `multiprocess_mode` | `app/core/metrics.py`（已加） |
| 4 | 清理幽灵文件（worker 异常退出留下的 pid 文件） | 定期任务或 `mark_process_dead()` |

```yaml
# deploy/docker-compose.yml（仅在多 worker 时设）
services:
  backend:
    environment:
      PROMETHEUS_MULTIPROC_DIR: /prometheus_multiproc
    volumes:
      - prom_multiproc:/prometheus_multiproc
```

```python
# gunicorn.conf.py
def when_ready(server):
    ...
    path = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if path:
        os.makedirs(path, exist_ok=True)
```

#### 聚合语义（`prometheus_client.multiprocess.merge`）

| 指标类型 | 跨 worker 行为 |
|---|---|
| Counter | **求和**（`accumulate=True`）—— `sum(rate(...))` 照常可用 |
| Histogram | `_bucket` / `_sum` / `_count` 分别累加——`histogram_quantile` 可用 |
| Gauge | 取决于 `multiprocess_mode`（见下） |

**Gauge 必须显式选模式**，默认值 `all` 的行为是**给每条序列加 `pid` 标签**，
于是同一个 `job` 会有 N 条序列（每个 worker 一条）。这不会导致抓取失败，
但告警表达式里若直接读该 Gauge，语义会变成「某一个 worker 的值」。

| 模式 | 含义 | 适用 |
|---|---|---|
| `mostrecent` | 取最近一次更新的值 | **时间戳类**（我们的 `BG_TASK_LAST_RUN` / `_EXPECTED_INTERVAL`） |
| `max` / `min` | 取最大 / 最小 | **计数/布尔类**（`BG_TASK_CONSECUTIVE_FAILURES`、`DEBUG_MODE_IN_PRODUCTION`） |
| `sum` | 求和 | 跨 worker 累加的量（如「总请求数」） |
| `all`（默认） | 保留 `pid` 标签，每 worker 一条 | 需要按 worker 区分时 |

> 本项目已在 `app/core/metrics.py` 里显式指定，**单 worker 时该参数被忽略**，
> 所以对现状零影响。

#### 单 worker 要不要关？

`PROMETHEUS_MULTIPROC_DIR` **不设**即可（默认就是单进程模式）。
设了反而要求目录存在、且会留下 pid 文件需要清理。

### 2.4 埋点位置（只列插入点，不改逻辑）

| 指标 | 插入位置 |
|---|---|
| `LOGIN_FAILED` | `app/routers/user_router.py` 登录 `except` 分支 |
| `LOGIN_RATE_LIMITED` | `app/core/rate_limit.py` 抛 429 前 |
| `TOKEN_REFRESH_FAILED` | `app/core/auth.py` `refresh_access_token` 失败分支 |
| `RESUME_DOWNLOAD_TOTAL` | `candidate_router.download_candidate_resume`（成功/403/404 分别打标签） |
| `WORKFLOW_STAGE_TOTAL` / `WORKFLOW_NODE_FAIL_TOTAL` | `app/workflow/error_handler.py` 的 `node_error_wrapper` 捕获点 |
| `WORKFLOW_NODE_DURATION` | 各节点函数入口/出口计时（可用装饰器统一处理） |
| `EXT_REQUEST_TOTAL` / `EXT_REQUEST_DURATION` | `app/core/http_client.py` 统一出口（OCR / DashScope / 钉钉 / 邮件） |
| `CANDIDATE_STATUS` | 定时任务（每 15 分钟）复用 `/candidate/candidate/distribution` 口径写 Gauge |

示例（HTTP 客户端统一埋点）：

```python
# app/core/http_client.py（片段）
import time
from app.core.metrics import EXT_REQUEST_TOTAL, EXT_REQUEST_DURATION

async def request(service: str, method: str, url: str, **kwargs):
    start = time.perf_counter()
    result = "ok"
    try:
        return await _client.request(method, url, **kwargs)
    except Exception:
        result = "error"
        raise
    finally:
        EXT_REQUEST_TOTAL.labels(service=service, result=result).inc()
        EXT_REQUEST_DURATION.labels(service=service).observe(time.perf_counter() - start)
```

### 2.5 后台任务健康（本项目重点）

`TimeoutSweepManager` 与 `MailManager` 与 API 同进程（gunicorn 单 worker），**进程活着 ≠ 任务在跑**。

#### 2.5.1 先看清调度模式（关键前提）

模式由 `app/core/config.py` 的 **computed field** 给出，`app/tasks/scheduler.py`
只负责「按模式算时间」：

| 任务 | 模式来源 | 生效模式 | 间隔 |
|---|---|---|---|
| 周期巡检（`TimeoutSweepManager` / `MailSubmissionSweepManager`） | `Settings.PERIODIC_TASK_MODE`（按 `DEBUG` 推导） | `DEBUG=True` → `dev_interval`；`DEBUG=False` → `daily_times` | 15 秒 / 每日时刻（`08:00,12:00,17:00,24:00`，**最大间隔 8 小时**） |
| 邮件轮询（`MailPollTimer`） | `Settings.MAIL_POLL_MODE` | **恒为 `interval`**（独立开关，不看 `DEBUG`、不跟随全局） | `MAIL_POLL_INTERVAL_SECONDS`（默认 **15 秒**） |

> ⚠️ **不要用固定静默阈值（如 300 秒）判断存活**：生产环境按每日时刻执行，
> 最大间隔 8 小时（`24:00 → 次日 08:00`），固定阈值会让「存活」指标几乎恒为 0，
> 告警变成永久误报。
>
> ⚠️ **任务失败不等于循环停止**：`PeriodicTaskManager._loop()` 会吞掉
> `_run_once()` 的异常继续下一轮，所以「心跳照常刷新」**查不出任务失败**，
> 必须单独暴露连续失败计数（§2.5.3）。
>
> ⚠️ **首次执行不要等一整个周期**：循环第一句等待是
> `_startup_delay_seconds()`（`BACKGROUND_TASK_STARTUP_DELAY_SECONDS`，默认 2 分钟），
> 否则 `daily_times` 下首次巡检要等最长 8 小时，这段空窗期反而会误触发 `BgTaskNotRunning`。
>
> ⚠️ **模式由 `DEBUG` 推导的副作用**：生产若被误设 `DEBUG=True`，
> 巡检会切换成「每 15 秒一轮」——频率暴增 120 倍。需靠 §5.2 的
> `DebugModeInProduction` 告警兜底。

#### 2.5.2 埋点：统一放在基类，不要各任务自己埋

**结论：心跳埋在 `PeriodicTaskManager` 基类里，业务 `_run_once` 只写业务。**

11-18 之后邮件轮询已并入基类（`MailPollTimer(PeriodicTaskManager)`），
`MailManager._poll_once` 也不再自己吞异常——所以**两类任务走的是同一条通路**：

```text
PeriodicTaskManager._loop
  └─ run_with_retry(cls._run_once)      ← 业务动作（不含任何埋点）
       ├─ 成功 → _on_success()  → heartbeat(job, expected, ok=True)
       └─ 耗尽 → _on_failure()  → heartbeat(job, expected, ok=False) + 计数/告警
```

**要新增的埋点（唯一插入点，`app/tasks/periodic_task.py`）**：

```python
# app/tasks/periodic_task.py
from app.core.metrics import heartbeat

    @classmethod
    def _on_success(cls) -> None:
        heartbeat(cls._log_name(), cls._max_interval_seconds(), ok=True)
        ...

    @classmethod
    def _on_failure(cls, exc: Exception) -> None:
        heartbeat(cls._log_name(), cls._max_interval_seconds(), ok=False)
        ...
```

> **为什么放基类**：
>
> * 新任务（含未来的邮件轮询）**自动有心跳**，不会因为「忘了埋点」而静默；
> * `job` 标签统一取 `_log_name()`（形如 `TimeoutSweepManager:邮件回复超时巡检`），
>   与日志标识一致，排障时能直接对上；
> * `expected` 统一取 `_max_interval_seconds()`，与 `_next_delay_seconds()` 同源，
>   不会出现「阈值和实际调度对不上」。
>
> **不要再在业务 `_run_once` 里调 `heartbeat()`**——11-18 之前的写法
> （每个任务各埋一次）已被废弃：邮件侧改成基类驱动后就没有埋点了。

各任务当前**保持纯净**（这是正确状态，不要往里加埋点）：

```python
# app/tasks/timeout_tasks.py —— TimeoutSweepManager._run_once
@classmethod
async def _run_once(cls) -> None:
    swept = await sweep_stale_email_replies()
    if swept:
        logger.info("邮件回复超时巡检：已推进 %s 个候选人", swept)
```

```python
# app/tasks/mail_submission_tasks.py —— MailSubmissionSweepManager._run_once
@classmethod
async def _run_once(cls) -> None:
    expired = await expire_stale_submissions()
    if expired:
        logger.info("待确认投递巡检：置为 EXPIRED %s 条", expired)
```

```python
# utils/emailbot/mail_manager.py —— MailManager._poll_once（异常上抛，不吞）
@classmethod
async def _poll_once(cls) -> None:
    """异常**不就地吞掉**：由基类的 run_with_retry 负责重试，耗尽后计数并告警。"""
    mgr = cls.get()
    if mgr._bot is None:
        raise RuntimeError("MailBot 未初始化")
    await mgr._bot.poll_once()
```

> `MailPollTimer`（`app/tasks/mail_poll_loop.py`）继承基类，
> 模式恒为 `interval`、间隔 `MAIL_POLL_INTERVAL_SECONDS`（默认 **15 秒**），
> 因此 `expected = 15s`；周期巡检在 `daily_times` 下 `expected = 8 小时`。

#### 2.5.3 失败重试 + 连续失败计数暴露成指标

**重试属于「一次执行」内部**：每次调度执行最多尝试 `1 + BACKGROUND_TASK_RETRY_TIMES`
次（默认 4 次），重试耗尽才记为一次「执行失败」。

```python
# app/tasks/retry.py
async def run_with_retry(fn, *, retries=3, base_delay=1.0, max_delay=30.0, on_retry=None):
    """失败后按指数退避重试；返回 None 表示成功，否则为耗尽时的最后一个异常。"""
```

```python
# app/tasks/periodic_task.py —— _loop 内
from app.tasks.retry import run_with_retry

        while True:
            last_exc = await run_with_retry(
                cls._run_once,
                retries=settings.BACKGROUND_TASK_RETRY_TIMES,
                base_delay=settings.BACKGROUND_TASK_RETRY_BASE_DELAY_SECONDS,
                max_delay=settings.BACKGROUND_TASK_RETRY_MAX_DELAY_SECONDS,
                on_retry=cls._on_retry,
            )
            if last_exc is None:
                cls._on_success()
            else:
                cls._on_failure(last_exc)      # 重试耗尽 → 记一次「执行失败」
            await asyncio.sleep(cls._next_delay_seconds())
```

**告警阈值**：`PERIODIC_TASK_FAILURE_ALERT_THRESHOLD` 默认 **3**
（即**容忍 2 次执行失败**，第 3 次才告警，恢复前只报一次）。

达到阈值时打一条带固定关键字的 ERROR 日志（供 Loki 日志告警匹配）：

```text
[bg_task_alert]TimeoutSweepManager:邮件回复超时巡检连续 3 次执行失败（每次已重试 3 次，阈值 3），需人工介入；恢复前不再重复告警
```

> 关键字前缀后的标识来自 `_log_name()`（`类名:任务名`）。
> **邮件轮询并入基类后同样走这条通路**——`MailPollTimer:邮件轮询` 也会触发
> `[bg_task_alert]`（11-18 之前它丢掉 `run_with_retry` 返回值，从不计数、从不告警）。

把计数同步成指标（与心跳同一批插入点，见 §2.5.2）：

```python
# app/tasks/periodic_task.py —— _on_failure / _on_success 内
from app.core.metrics import BG_TASK_CONSECUTIVE_FAILURES
BG_TASK_CONSECUTIVE_FAILURES.labels(job=cls._log_name()).set(cls._consecutive_failures)
```

#### 2.5.4 日志链路健康（项目特有）

```python
# 定时采样日志队列（可放在 TimeoutSweepManager 里，或独立 asyncio 任务）
from app.core.metrics import LOG_QUEUE_SIZE, LOG_LISTENER_ALIVE
from app.core.logging_config import _SHARED_QUEUE, _LISTENER_PROCESS

LOG_QUEUE_SIZE.set((_SHARED_QUEUE.qsize() if _SHARED_QUEUE else 0))
LOG_LISTENER_ALIVE.set(1 if (_LISTENER_PROCESS and _LISTENER_PROCESS.is_alive()) else 0)
```

### 2.6 指标清单（ Prometheus 侧可见）

| 指标 | 类型 | 标签 | 用途 |
|---|---|---|---|
| `http_requests_total` | Counter | method, status, handler | QPS / 错误率 |
| `http_request_duration_seconds_bucket` | Histogram | le, method, handler | 延迟分位（按接口定位） |
| `simplejob_login_failed_total` | Counter | reason | 爆破检测 |
| `simplejob_login_rate_limited_total` | Counter | – | 限流 |
| `simplejob_resume_download_total` | Counter | result | 敏感操作 |
| `simplejob_workflow_node_duration_seconds` | Histogram | node | 流程瓶颈 |
| `simplejob_workflow_node_fail_total` | Counter | node | 节点失败 |
| `simplejob_external_request_total` / `_duration_seconds` | Counter/Histogram | service, result | OCR（`paddleocr`）/ LLM（`dashscope`）/ 钉钉（`dingtalk`） |
| `simplejob_bg_task_last_run_seconds` | Gauge | job | 最后一次**成功**执行的时间戳（失败不刷新） |
| `simplejob_bg_task_expected_interval_seconds` | Gauge | job | 期望间隔（由调度配置推导，告警阈值的分母） |
| `simplejob_bg_task_consecutive_failures` | Gauge | job | 连续**执行**失败次数（重试耗尽才 +1） |
| `simplejob_log_listener_alive` / `simplejob_log_queue_size` | Gauge | – | 日志链路 |
| `simplejob_candidate_status_count` | Gauge | status | 业务漏斗 |
| `pg_up` / `pg_stat_activity_count` | Gauge | – | 数据库 |
| `redis_up` / `redis_connected_clients` | Gauge | – | 缓存 |

> **`job` 标签的取值**：统一用 `PeriodicTaskManager._log_name()`，
> 形如 `TimeoutSweepManager:邮件回复超时巡检`、`MailPollTimer:邮件轮询`。
> 与日志标识一致，排障时可直接对应。告警里按具体任务过滤时用
> `{job="MailPollTimer:邮件轮询"}` 或正则。

> **⚠️ HTTP RED 指标的标签是 `handler`，不是 `route`**
>
> `prometheus-fastapi-instrumentator` 产生的两个核心指标标签如下：
>
> | 指标 | 标签 |
> |---|---|
> | `http_requests_total` | `method`, `status`, `handler` |
> | `http_request_duration_seconds_bucket` | `le`, `method`, `handler` |
>
> `handler` 的值是**路由模板路径**（如 `/candidate/{candidate_id}/resume`），
> 未匹配到路由的请求会被归为 `none`。
>
> 按不存在的 `route` 分组在 PromQL 里不会报错，而是**静默地把所有接口合并成一条**——
> 告警看起来正常，实际无法定位慢接口。写表达式时请用 `by (le, handler, method)`。
>
> 另注：instrumentator 默认的低分辨率桶只有 `(0.1, 0.5, 1)`，
> 导致 `P95 > 2s` 在数学上不可能触发；项目已在 `app/main.py` 通过
> `latency_lowr_buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30)` 扩展。

> **⚠️ 外部调用指标的 `service` 标签约定**
>
> | service | 调用点 | 说明 |
> |---|---|---|
> | `paddleocr` | `utils/ocr_service.py` | 显式声明 |
> | `dingtalk` | `app/service/dingtalk_ser.py` | 显式声明 |
> | `dashscope` | `app/agents/llms.py::ainvoke_llm` | LLM 统一入口 |
>
> 三点都**显式传 `service=`**，不依赖 URL 域名推导——推导值形如
> `paddleocr-aistudio-app` / `api-dingtalk`，与告警规则里的语义名对不上，
> 而 PromQL 的 `=~` 是**全串锚定匹配**（`^(?:a|b)$`），子串写法规则直接失效。
>
> **LLM 为什么要单独包一层**：`ChatOpenAI` 底层用 openai SDK 自带的 httpx，
> 不经过 `app/core/http_client.py` 的 `InstrumentedClient`，代理拦不到。
> 所以所有模型调用统一走 `ainvoke_llm()`，由它记录成功/失败/耗时。
>
> **4xx/5xx 也算失败**：httpx 默认不对错误状态码抛异常，代理层显式判状态码
> （`200 <= status < 400` 才算成功），否则外部服务的错误响应会被统计成成功。

---

## 3. 日志采集（Loki + Grafana Alloy）

> **为什么不是 Promtail**：Promtail 已于 **2026-03-02 EOL**，官方不再维护，
> 并明确要求用户迁移到 **Grafana Alloy**
> （[官方迁移文档](https://grafana.com/docs/alloy/latest/set-up/migrate/from-promtail/)）。
> 本项目采用 Alloy，另有两条理由：
>
> 1. **阶段四无缝衔接**——Alloy 原生支持 OTLP 接收 / Tempo 导出，一套采集器同时管
>    日志、指标、链路，阶段三的成果不会被推翻。
> 2. **配置可平滑过渡**——`alloy run --config.format=promtail` 能直接吃旧 Promtail YAML。

### 3.1 `deploy/loki/alloy.alloy`

> ⚠️ River 是 Alloy 的配置语言，**不是 YAML**；属性名随版本变化。
> 下列配置按 Alloy v1.x 语法编写，部署前请对照所用版本的组件文档核对
> （官方也要求转换后必须 review）。

```alloy
// 业务日志（workflow.log / error.log / nodes.log）
local.file_match "simplejob" {
  path_targets = [{
    __path__ = "/var/log/simplejob/*.log*",
    job     = "simplejob",
    env     = "prod",
  }]
}

// 审计日志（JSON Lines，单独【目录】+ 单独标签便于告警）
// 放在 audit/ 子目录：通用流水线的 *.log* 不会进入子目录，两类日志靠目录边界隔离。
local.file_match "simplejob-audit" {
  path_targets = [{
    __path__ = "/var/log/simplejob/audit/*.log*",
    job     = "simplejob-audit",
  }]
}

loki.source.file "simplejob" {
  targets    = local.file_match.simplejob.targets
  forward_to = [loki.process.simplejob.receiver]
}

loki.source.file "simplejob-audit" {
  targets    = local.file_match.simplejob-audit.targets
  forward_to = [loki.process.simplejob_audit.receiver]
}

loki.process "simplejob" {
  forward_to = [loki.write.default.receiver]

  // 多行合并：日志以 "YYYY-MM-DD HH:MM:SS |" 开头
  stage.multiline {
    firstline     = "^\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2}"
    max_wait_time = "3s"
  }

  // 抽出 ts / level / logger / thread / request_id / msg
  stage.regex {
    expression = "^(?P<ts>\\S+ \\S+)\\s+\\|\\s+(?P<level>\\w+)\\s+\\|\\s+(?P<logger>[^|]+)\\s+\\|\\s+(?P<thread>[^|]+)\\s+\\|\\s+req=(?P<request_id>\\S+)\\s+\\|\\s+(?P<msg>.*)$"
  }

  // ⚠️ 只提升低基数维度。request_id / trace_id 是高基数字段，提为标签
  //    等于「每个请求一条独立日志流」，索引体积与查询成本都会暴涨。
  //    它们留在正文里即可：全文搜索可用，Grafana 跳转靠 derivedFields
  //    正则从正文提取 trace_id（不依赖标签）。
  stage.labels {
    values = {
      level = "",
    }
  }

  stage.timestamp {
    source = "ts"
    format = "2006-01-02 15:04:05"
  }
}

loki.process "simplejob_audit" {
  forward_to = [loki.write.default.receiver]

  stage.json {
    expressions = {
      ts         = "ts",
      action     = "action",
      request_id = "request_id",
    }
  }

  stage.labels {
    values = { action = "" }
  }

  stage.timestamp {
    source = "ts"
    format = "RFC3339"
  }
}

loki.write "default" {
  endpoint {
    url = "http://loki:3100/loki/api/v1/push"
  }
  external_labels = {}
}
```

**与 Promtail 的行为差异（迁移时必须知道）**：

| 项 | 差异 |
|---|---|
| positions 文件 | 路径与 Promtail 不同，若之前有持久化卷需要改路径 |
| 元监控指标名 | 由 `loki_promtail_*` 变为 Alloy 自己的名字，**告警和看板要同步改** |
| 自身日志 | Alloy 产出的日志格式与 Promtail 不同 |
| UI | Alloy 自带 Web UI（默认 `:12345`），比 Promtail 的 `:9080/metrics` 更完整 |
| K8s discovery | daemonset 假设不同——**本项目是 docker-compose 读文件，不受影响** |

### 3.2 Loki 告警（可选，替代「日志告警」）

用 Loki Ruler（或 Logcli + cron）对关键模式告警：

```yaml
# deploy/loki/loki-config.yml（片段：启用 ruler）
ruler:
  storage:
    type: local
    local:
      directory: /loki/rules
  rule_path: /loki/rules
  alertmanager_url: http://alertmanager:9093
  enable_alertmanager_v2: true
```

```yaml
# /loki/rules/simplejob.yaml
groups:
  - name: simplejob-logs
    rules:
      - alert: ResumeFileMissingSpike
        expr: |
          sum(count_over_time({job="simplejob"} |= "简历文件不存在" [10m])) > 20
        for: 10m
        labels: { severity: p2 }
        annotations:
          summary: "简历文件缺失日志激增（可能上传/存储链路异常）"

      - alert: WorkflowErrorSpike
        expr: |
          sum(count_over_time({job="simplejob"} |~ "ERROR|Exception" [5m])) > 30
        for: 5m
        labels: { severity: p1 }
```

---

## 4. 链路追踪（OpenTelemetry）

### 4.1 新增文件：`app/core/tracing.py`

```python
"""OpenTelemetry 链路追踪初始化（实现版，✅ 已落地）。

要点：
* 只有 ``TRACE_ENABLED`` 且配了 ``OTEL_EXPORTER_OTLP_ENDPOINT`` 才真正导出；
  否则只装非记录 provider（ALWAYS_OFF），日志里的 trace_id 恒为 "-"。
* 采样：生产 ``ParentBased(TraceIdRatioBased(TRACE_SAMPLE_RATE))``，
  ``DEBUG=True`` 时 ``ALWAYS_ON``。
* 走 **OTLP/HTTP**（不是 gRPC），对应 Alloy 的 ``:4318``。
* 只做 FastAPI（ASGI）自动埋点；SQLAlchemy / Redis / httpx 插桩是可选增强，
  需要各自额外的 instrumentation 包。
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

_provider = None          # TracerProvider 实例
_initialised = False
_enabled = False


def is_enabled(settings) -> bool:
    """缺 endpoint 视为未启用（避免误配成打本机）。"""
    return bool(getattr(settings, "TRACE_ENABLED", False)) and bool(
        getattr(settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "")
        or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    )


def init_tracing(app, settings) -> bool:
    """幂等：重复调用直接返回上次结果。False = 未启用。"""
    global _provider, _initialised, _enabled
    if _initialised:
        return _enabled

    _initialised = True
    _enabled = is_enabled(settings)

    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.sampling import (
        ALWAYS_OFF,
        ALWAYS_ON,
        ParentBased,
        TraceIdRatioBased,
    )

    resource = Resource.create(
        {
            "service.name": getattr(settings, "SERVICE_NAME", "simplejob-backend"),
            "service.version": getattr(settings, "SERVICE_VERSION", "unknown"),
            "deployment.environment": str(getattr(settings, "environment", "production")),
        }
    )

    if not _enabled:
        _provider = TracerProvider(sampler=ALWAYS_OFF, resource=resource)
        trace.set_tracer_provider(_provider)
        return False

    sampler = (
        ALWAYS_ON
        if bool(getattr(settings, "debug", False))
        else ParentBased(
            TraceIdRatioBased(float(getattr(settings, "TRACE_SAMPLE_RATE", 0.1)))
        )
    )
    _provider = TracerProvider(sampler=sampler, resource=resource)

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    endpoint = (
        getattr(settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "")
        or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    )
    _provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces"))
    )
    trace.set_tracer_provider(_provider)

    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, tracer_provider=_provider)
    return True


def shutdown_tracing() -> None:
    """退出时 force_flush，避免尾部 span 丢失。"""


def get_trace_ids() -> tuple[str, str]:
    """给日志格式化用；每条日志都会调用，必须极轻量。"""
```

> ⚠️ **实测踩过的坑**：OTel Python SDK 的常量名是 `ALWAYS_ON` / `TraceIdRatioBased`
> （不是其他语言 SDK 的 `AlwaysOnSampler` / `TraceIDRatioBased`），写错会 ImportError。

### 4.2 修改点：`app/core/lifespan.py` 调用（✅ 已落地）

放在 **lifespan** 而不是 `main.py`：这样启动路径上也会留下 span，
而且能和 Redis/DB 初始化保持同一处生命周期管理。

```python
from app.core.tracing import init_tracing, shutdown_tracing

@asynccontextmanager
async def lifespan(app: FastAPI):
    ...
    await init_redis()
    await init_checkpointer()

    if init_tracing(app, settings):          # ← 新增
        logger.info("链路追踪已启用 → %s", settings.OTEL_EXPORTER_OTLP_ENDPOINT)
    ...
    yield
    ...
    shutdown_tracing()                        # ← 退出时 flush，放在最后
    stop_logging()
```

### 4.3 日志注入 `trace_id` / `span_id`（✅ 已落地）

实现方式是**扩展既有的 `_RequestIdFilter`**（它本来就挂在所有写文件的 handler 上），
而不是新加 filter——避免漏挂：

```python
# app/core/logging_config.py
class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = "-"
        try:
            from app.core.tracing import get_trace_ids   # 懒加载，避免循环依赖
            record.trace_id, record.span_id = get_trace_ids()
        except Exception:
            record.trace_id = getattr(record, "trace_id", "-")
            record.span_id = getattr(record, "span_id", "-")
        return True

LOG_FORMAT = (
    "%(asctime)s | %(levelname)-8s | %(name)s:%(funcName)s:%(lineno)d | "
    "%(threadName)s | req=%(request_id)s | "
    "trace=%(trace_id)s span=%(span_id)s | %(message)s"
)
```

> **为什么带 `span_id`**：`trace_id` 定位到整条链路，`span_id` 定位到具体那一跳；
> 排查「这条日志是哪一次 DB 调用打的」时不用点开 Tempo 再猜。

> LangGraph 节点可用 `with get_tracer().start_as_current_span("node:scoring"):`
> 包裹，让「邮件协商流程」的每一步都能在 Tempo 里下钻。
> Grafana 侧：Loki 数据源配置 `derivedFields`，把日志里的 `trace=...`
> 抽成可点击链接跳到 Tempo（见 §7.1）。

### 4.4 LangGraph 节点级 span（✅ 已落地）

> **为什么必须做**：只插桩 FastAPI 时，图内部是黑盒——
> 「哪个候选人在哪一步挂的」要靠查库 + 翻日志；
> 「图是不是在两个节点之间循环」完全看不到（`GRAPH_RECURSION_LIMIT=40` 触发后
> 只知道最终抛了 `GraphRecursionError`）。

埋点位置选在 **`node_error_wrapper`**——所有业务节点共用这个装饰器，
它本来就要调用节点，而且手里已经有节点名 / `candidate_id` / `current_stage`：

```python
# app/workflow/error_handler.py
tracer = trace.get_tracer("simplejob.workflow")

@wraps(node_func)
async def wrapped(state):
    stage = str(state.get("current_stage") or "unknown")
    candidate_id = state["candidate"].id
    with tracer.start_as_current_span(
        f"langgraph:{node_func.__name__}",
        attributes={"candidate.id": candidate_id, "stage": stage},
    ) as span:
        try:
            result = await node_func(state)
            ...
        except BusinessException as e:
            span.record_exception(e)                    # 异常进 Tempo
            span.set_status(Status(StatusCode.ERROR, e.message))
            ...
```

链路于是变成三层：

```text
POST /api/candidate（root）
 └─ BackgroundTask run_candidate_agent
     ├─ langgraph:screening      ← 每步耗时、成功/失败一目了然
     ├─ langgraph:scoring
     └─ langgraph:error
```

**两个实现细节**：

1. `span.record_exception(e)` + `set_status(ERROR)` 是让「出错节点在 Tempo 里标红」的关键；
   漏掉 `record_exception` 就只能看到状态码，看不到异常类型与堆栈。
2. `ExternalServiceError` 会向上冒泡给巡检重试，**也要记进 span** 再抛，
   否则链路上看起来像「无缘无故断了」。

**刻意不装饰的节点**：`get_candidate_email_reply_node`（靠 `interrupt()` 挂起）、
`settle_node` / `archive_node`（终结语义）——它们没有节点指标，也没有节点 span。

### 4.5 尾部采样 tail_sampling（✅ 已落地）

应用侧 `ParentBased(TraceIdRatioBased(0.1))` 会在**源头**丢掉 90% 的 trace。
要「出错必留」，只能在采集侧做**尾部采样**——但前提是 SDK 把 trace 发过来。

```alloy
otelcol.receiver.otlp "traces" {
  grpc { endpoint = "0.0.0.0:4317" }
  http { endpoint = "0.0.0.0:4318" }
  output { traces = [otelcol.processor.tail_sampling.default.input] }   // 顺序很重要
}

// 多条 policy 之间是 OR：命中任一即保留整条 trace
otelcol.processor.tail_sampling "default" {
  policy {
    name = "keep-errors"
    type = "status_code"
    status_code { status_codes = ["ERROR"] }
  }
  policy {
    name = "keep-slow"
    type = "latency"
    latency { threshold = "1s" }
  }
  output { traces = [otelcol.exporter.otlphttp.tempo.input] }
}
```

> ⚠️ **尾部采样救不了被源头丢掉的 trace**。所以有两种玩法：
>
> | 方案 | 配置 | 代价 |
> |---|---|---|
> | a) 错误必留 | `TRACE_SAMPLE_RATE=1.0` + tail_sampling | Alloy 要收全量 span，CPU/内存上升 |
> | b) 省资源 | `TRACE_SAMPLE_RATE=0.1`（默认）+ tail_sampling | 只有被抽中的错误留得下来 |
>
> 本项目默认走 **b)**；排障期临时切 a)。若想「多条同时满足才保留」，
> 用 `type = "and"` + `and_sub_policy {}`。

### 4.6 后台任务与断链（实测结论）

- `BackgroundTasks` **不会断链**：Starlette 在响应发送阶段执行它，此时 ASGI 中间件
  仍 attach 着 context；OTel 还会为它单独建 `BackgroundTask xxx` span 作为父子枢纽。
- **会断链的**是：「span 之前创建的 task」、手工 `run_in_threadpool`、
  以及定时任务（本就无父 span，属预期）。
- 已在 `tests/test_workflow_tracing.py` 锁死节点 span 的父子关系与错误属性。

---

## 5. Prometheus 配置与告警规则

### 5.1 `deploy/prometheus/prometheus.yml`

> **采集分工（已实现）**：Prometheus 只抓**应用 `/metrics`**、`node-exporter`、
> `pushgateway`。`postgres` / `redis` / `blackbox` 三个无状态 exporter 已内嵌进
> **Grafana Alloy**，由 Alloy 抓取后 `remote_write` 回 Prometheus
> （`prometheus.remote_write` → `http://prometheus:9090/api/v1/write`）。
>
> 见 §5.3「采集收敛到 Alloy」——为什么不全交给 Alloy、以及这么切的理由。

```yaml
global:
  scrape_interval: 15s
  evaluation_interval: 15s
  external_labels:
    cluster: simplejob
    env: prod

rule_files:
  - /etc/prometheus/alerts.yml

alerting:
  alertmanagers:
    - static_configs:
        - targets: ["alertmanager:9093"]

scrape_configs:
  # 应用本身（HTTP RED + 后台任务健康）
  - job_name: simplejob
    metrics_path: /metrics
    static_configs:
      - targets: ["backend:8000"]
        labels: { service: simplejob, env: production }

  # 机器/系统层（保留独立容器：需要宿主机 /proc、网卡视角）
  - job_name: node
    static_configs:
      - targets: ["node-exporter:9100"]
        labels: { service: node }

  # 短死任务（合成监控）
  - job_name: pushgateway
    honor_labels: true
    static_configs:
      - targets: ["pushgateway:9091"]
```

> ⚠️ 编排里必须给 Prometheus 加 `--web.remote-write-receiver`，否则 Alloy 推不进来。
> **已经交出去的 job 不要再留在 `scrape_configs` 里**，否则同一份指标被采两次。

### 5.2 `deploy/prometheus/alerts.yml`（完整规则）

> **⭐ = 阶段一最小告警集**（见 §12.2），先只上这 5 条：
> `SimpleJobDown`、`SimpleJobReadyFailing`、`PostgresDown`、`RedisDown`、`HighErrorRate5xx`。
> 其余规则属于阶段二（§12.3）。

```yaml
groups:
  # ==================== 服务可用性 ====================
  - name: simplejob-availability
    interval: 30s
    rules:
      - alert: SimpleJobDown
        expr: up{job="simplejob"} == 0
        for: 1m
        labels: { severity: p0, team: hr }
        annotations:
          summary: "SimpleJob 服务不可达"
          description: "实例 {{ $labels.instance }} 已 1 分钟无指标"
          runbook: "https://git.example.com/simplejob/docs/runbook.md#simplejobdown"

      - alert: SimpleJobReadyFailing
        expr: probe_success{job="blackbox", module="http_2xx", instance=~".*readyz.*"} == 0
        for: 2m
        labels: { severity: p0 }
        annotations:
          summary: "就绪探针失败（依赖不可用或应用未就绪）"

      - alert: PostgresDown
        expr: pg_up == 0
        for: 1m
        labels: { severity: p0 }
        annotations: { summary: "PostgreSQL 不可用" }

      - alert: RedisDown
        expr: redis_up == 0
        for: 1m
        labels: { severity: p0 }
        annotations: { summary: "Redis 不可用（登录/限流/巡检锁都会受影响）" }

      - alert: MailBotDead
        expr: |
          (time() - simplejob_bg_task_last_run_seconds{job="MailPollTimer:邮件轮询"})
            > simplejob_bg_task_expected_interval_seconds{job="MailPollTimer:邮件轮询"} * 3
        for: 15m
        labels: { severity: p0 }
        annotations:
          summary: "邮件机器人超过 3 个周期没有成功轮询，面试协商邮件已停摆"

      - alert: BgTaskNotRunning
        expr: |
          (time() - simplejob_bg_task_last_run_seconds)
            > simplejob_bg_task_expected_interval_seconds * 3
        for: 10m
        labels: { severity: p1 }
        annotations:
          summary: "后台任务 {{ $labels.job }} 超过 3 个周期没有成功执行"

      - alert: BgTaskFailing
        # 「执行失败」= 重试耗尽；阈值 3 = 容忍 2 次执行失败
        # 邮件轮询（已并入 PeriodicTaskManager）同样会触发
        expr: simplejob_bg_task_consecutive_failures >= 3
        for: 15m
        labels: { severity: p1 }
        annotations:
          summary: "后台任务 {{ $labels.job }} 已连续 3 次执行失败（每次均已重试）"

      # 模式由 DEBUG 推导：生产误设 DEBUG=True 会让巡检变成每 15 秒一轮
      - alert: DebugModeInProduction
        expr: simplejob_debug_mode_in_production == 1
        for: 10m
        labels: { severity: p1 }
        annotations:
          summary: "生产环境 DEBUG=True，后台巡检已切换为 15 秒一轮"

# 日志告警（无需 prometheus-client，Loki Ruler 直接匹配告警关键字）
#   - alert: BgTaskRetryExhausted
#     expr: sum(count_over_time({job="simplejob"} |= "[bg_task_alert]" [5m])) > 0
#     labels: { severity: p1 }
#     annotations: { summary: "后台任务重试耗尽，连续执行失败已达阈值" }

  # ==================== 错误与延迟 ====================
  - name: simplejob-performance
    interval: 30s
    rules:
      - alert: HighErrorRate5xx
        expr: |
          sum(rate(http_requests_total{status=~"5.."}[5m]))
          / sum(rate(http_requests_total[5m])) > 0.01
        for: 5m
        labels: { severity: p0 }
        annotations: { summary: "5xx 比例 > 1%，持续 5 分钟" }

      - alert: HighErrorRate4xx
        expr: |
          sum(rate(http_requests_total{status=~"4.."}[5m]))
          / sum(rate(http_requests_total[5m])) > 0.10
        for: 10m
        labels: { severity: p2 }
        annotations: { summary: "4xx 比例 > 10%（可能是接口变更/前端异常）" }

      - alert: P95LatencyHigh
        expr: |
          histogram_quantile(0.95,
            sum by (le, handler, method)
              (rate(http_request_duration_seconds_bucket[5m]))) > 2
        for: 5m
        labels: { severity: p1 }
        annotations: { summary: "接口 P95 > 2s" }

      - alert: SlowQueries
        expr: |
          rate(simplejob_external_request_duration_seconds_sum{service=~"dashscope|paddleocr"}[5m])
          / rate(simplejob_external_request_duration_seconds_count{service=~"dashscope|paddleocr"}[5m]) > 30
        for: 10m
        labels: { severity: p1 }
        annotations: { summary: "OCR/AI 平均耗时 > 30s" }

  # ==================== 外部依赖 / 业务 ====================
  - name: simplejob-dependencies
    interval: 30s
    rules:
      - alert: AiOcrFailureRate
        expr: |
          sum(rate(simplejob_external_request_total{service=~"dashscope|paddleocr", result="error"}[10m]))
          / sum(rate(simplejob_external_request_total{service=~"dashscope|paddleocr"}[10m])) > 0.05
        for: 10m
        labels: { severity: p1 }
        annotations: { summary: "OCR/AI 调用失败率 > 5%" }

      - alert: LoginBruteForce
        expr: sum(increase(simplejob_login_failed_total[5m])) > 50
        for: 0m
        labels: { severity: p1 }
        annotations: { summary: "5 分钟内登录失败 > 50 次，疑似撞库" }

      - alert: ResumeDownloadAnomaly
        expr: |
          sum(increase(simplejob_resume_download_total{result="denied"}[1h])) > 20
        for: 10m
        labels: { severity: p2 }
        annotations: { summary: "简历下载被拒次数异常（越权尝试？）" }

      - alert: CandidateStuck
        expr: |
          simplejob_candidate_status_count{status="处理异常"} > 10
        for: 1h
        labels: { severity: p2 }
        annotations: { summary: "处理异常候选人积压 > 10" }

  # ==================== 日志链路 ====================
  - name: simplejob-logging
    interval: 30s
    rules:
      - alert: LogListenerDead
        expr: simplejob_log_listener_alive == 0
        for: 2m
        labels: { severity: p1 }
        annotations: { summary: "日志监听进程已退出，日志只会堆在队列里" }

      - alert: LogQueueBacklog
        expr: simplejob_log_queue_size > 10000
        for: 5m
        labels: { severity: p1 }
        annotations: { summary: "日志队列积压 > 1 万条（磁盘 IO 或监听进程异常）" }

  # ==================== 资源 / 证书 ====================
  - name: simplejob-resources
    interval: 60s
    rules:
      - alert: DiskUsageHigh
        expr: |
          (1 - node_filesystem_avail_bytes{mountpoint="/"}
          / node_filesystem_size_bytes{mountpoint="/"}) > 0.85
        for: 10m
        labels: { severity: p2 }
        annotations: { summary: "根分区使用率 > 85%" }

      - alert: CertExpiringSoon
        expr: (probe_ssl_earliest_cert_expiry{job="blackbox"} - time()) / 86400 < 7
        for: 1h
        labels: { severity: p2 }
        annotations: { summary: "TLS 证书 7 天内到期" }

      - alert: BackupFailed
        expr: increase(simplejob_backup_fail_total[24h]) > 0
        for: 0m
        labels: { severity: p2 }
        annotations: { summary: "最近 24 小时备份失败" }
```

### 5.3 采集收敛到 Alloy（✅ 已实现）

**问题**：`postgres-exporter` / `redis-exporter` / `blackbox-exporter` 三个容器，
每个都只是一份「无状态抓取 + 暴露 `/metrics`」，运维上是纯负担。

**做法**：内嵌进 Grafana Alloy，由 Alloy 抓取后 `remote_write` 回 Prometheus。

```alloy
prometheus.exporter.postgres "default" {
  data_source_names = [local.file.pg_dsn.content]     # 连接串来自文件，不入库
}

prometheus.exporter.redis "default" {
  redis_addr = "redis:6379"
}

prometheus.exporter.blackbox "default" {
  config_file = "/etc/alloy/blackbox.yml"

  target { name = "blackbox", address = "http://backend:8000/healthz", module = "http_2xx" }
  target { name = "blackbox", address = "http://backend:8000/readyz",  module = "http_2xx" }
}

// instance 标签改成被探测的 URL——告警靠它区分 healthz / readyz
discovery.relabel "blackbox" {
  targets = prometheus.exporter.blackbox.default.targets
  rule {
    source_labels = ["__param_target"]
    target_label  = "instance"
  }
}

prometheus.scrape "postgres" { targets = prometheus.exporter.postgres.default.targets, forward_to = [prometheus.remote_write.prometheus.receiver] }
prometheus.scrape "redis"    { targets = prometheus.exporter.redis.default.targets,    forward_to = [prometheus.remote_write.prometheus.receiver] }
prometheus.scrape "blackbox" { targets = discovery.relabel.blackbox.output,            forward_to = [prometheus.remote_write.prometheus.receiver] }

prometheus.remote_write "prometheus" {
  endpoint { url = "http://prometheus:9090/api/v1/write" }
}
```

#### 为什么不全交给 Alloy

| 组件 | 结论 | 理由 |
|---|---|---|
| postgres / redis / blackbox exporter | **收进 Alloy** | 无状态抓取，内嵌后白省 3 个容器 |
| 应用 `/metrics` | **留在 Prometheus 抓** | Prometheus 的价值在**存储 + 22 条告警规则 + Alertmanager 触达**，不在「抓」这个动作 |
| `node-exporter` | **保留独立** | 需要宿主机 `/proc`、网卡视角；塞进 Alloy 容器反而更麻烦 |
| `pushgateway` | **保留** | 短死任务语义，Alloy 覆盖不了 |

> **一句话**：Alloy 是「采集代理」，Prometheus 是「监控服务器」。
> 把采集挪走不会让系统更简单，只会多一个 remote_write 环节和一处单点
> （Alloy 挂 = 这三个依赖的指标一起断）。真要走全家桶，正路是
> **Alloy + VictoriaMetrics**（存储层也换掉），那是架构升级，不该顺手做。

#### 实现要点与代价

| 项 | 说明 |
|---|---|
| Prometheus 开关 | 必须加 `--web.remote-write-receiver`（v2.33+ 支持；项目用 v2.54） |
| 去重 | 交出去的 job **必须**从 `scrape_configs` 删除，否则同一指标采两次 |
| 标签保持 | Alloy 侧 `job` 名保持一致（`postgres`/`redis`/`blackbox`），22 条告警无需改动 |
| `instance` 语义 | blackbox 用 `discovery.relabel` 把 `instance` 设为被探测 URL，告警表达式 `instance=~".*readyz.*"` 才成立 |
| 连接串安全 | PG DSN 放 `deploy/loki/secrets/postgres-dsn.txt`（`.gitignore`），由 `local.file` 注入 |
| 新单点 | Alloy 成为这三个指标的采集单点——已在 §13 风险表登记 |

---

## 6. Alertmanager 配置

### 6.1 `deploy/alertmanager/alertmanager.yml`

> ⚠️ **`webhook_configs` 没有 `message` 字段**（字段只有 `send_resolved` /
> `http_config` / `url` / `url_file` / `max_alerts` / `timeout` / `payload`）。
> Alertmanager 用 `UnmarshalStrict` 解析，写了会直接**启动失败**：
> `field message not found in type webhook.WebhookConfig`。
> 钉钉消息的渲染由**转发服务**负责，不在这里。

```yaml
global:
  resolve_timeout: 5m
  smtp_smarthost: 'smtp.163.com:465'
  smtp_from: 'alert@example.com'
  smtp_auth_username: 'alert@example.com'
  smtp_auth_password: '${SMTP_PASSWORD}'
  smtp_require_tls: false

route:
  receiver: dingtalk
  group_by: ['alertname', 'severity', 'instance']
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h
  routes:
    - matchers: [ severity = "p0" ]
      receiver: dingtalk
      continue: true          # 同时发给 P0 与默认组，确保升级
    - matchers: [ severity =~ "p1" ]
      receiver: dingtalk
    - matchers: [ severity =~ "p2|p3" ]
      receiver: email

receivers:
  - name: dingtalk
    webhook_configs:
      # 只发标准 webhook；渲染 + 加签都在转发服务里做
      - url: 'http://dingtalk-webhook:8060/dingtalk'
        send_resolved: true
    # 电话/短信：接第三方告警平台（如阿里云语音、PagerDuty）
    # pagerduty_configs:
    #   - service_key: '${PAGERDUTY_KEY}'

  - name: email
    email_configs:
      - to: 'ops@example.com'
        send_resolved: true

# 抑制：避免告警风暴
inhibit_rules:
  # PG 挂了 → 抑制依赖它的应用告警
  - source_matchers: [ alertname = PostgresDown ]
    target_matchers: [ alertname =~ "SimpleJobReadyFailing|HighErrorRate5xx|SlowQueries" ]
    equal: [ instance ]

  # 服务整体不可达 → 抑制该实例的全部其他告警
  - source_matchers: [ alertname = SimpleJobDown ]
    target_matchers: [ alertname =~ ".*" ]
    equal: [ instance ]
```

### 6.2 钉钉转发服务（`deploy/dingtalk-webhook/server.py`）

Alertmanager 不能直接发钉钉——它只发**通用 webhook**。需要一层翻译：
收 webhook → 渲染 → 带 access_token（可选加签）调钉钉 OpenAPI。

**为什么自建而不用第三方适配器**：`prometheus-webhook-dingtalk` 的 v1（`/dingtalk/<token>/send`）
与 v2（`--config.file` + `targets`）配置格式完全不同，且**并不消费 Alertmanager 的
`message` 字段**——绑死它会持续踩版本坑。自建 80 行，模板与字段完全可控。

```python
@app.post("/dingtalk")
async def dingtalk(payload: WebhookPayload):
    if not payload.alerts:
        return JSONResponse({"code": 0, "message": "no alerts, skipped"})
    if not TOKEN:
        # 没配 token 必须报错，不能静默吞掉告警
        return JSONResponse({"code": 1, "message": "DINGTALK_TOKEN 未配置"}, status_code=500)

    text = render_markdown(payload)          # markdown 渲染
    url = _sign_url(int(time.time() * 1000)) if SECRET else f"{API}?access_token={TOKEN}"
    resp = httpx.post(url, json={
        "msgtype": "markdown",
        "markdown": {"title": title, "text": text},
    }, timeout=TIMEOUT)
    ...
```

渲染效果（多条告警会合并成一条消息）：

```markdown
## 🚨 告警触发

**【P0】PostgreSQL 不可用**
- 实例：`postgres:5432`
- 详情：pg_up == 0
- 开始：2026-11-23 10:23:00

> 共 1 条 | receiver=dingtalk
```

**加签**：机器人安全设置选「加签」时，URL 要带
`timestamp` + `sign`（`base64(HMAC-SHA256(timestamp + "\n" + secret))`），
已实现于 `_sign_url()`。

**本地核对模板**（不发钉钉）：

```bash
curl -s -XPOST http://127.0.0.1:8060/preview \
  -H 'Content-Type: application/json' -d @alert.json
```

> 生产建议：P0 必须**电话 + 钉钉**双通道；邮件系统本身故障时不能只靠邮件告警。

---

## 7. Grafana 看板

### 7.1 数据源 provisioning

```yaml
# deploy/grafana/provisioning/datasources/prometheus.yml
apiVersion: 1
datasources:
  - name: Prometheus
    type: prometheus
    uid: prometheus
    access: proxy
    url: http://prometheus:9090
    isDefault: true
```

```yaml
# deploy/grafana/provisioning/datasources/loki.yml
# derivedFields 是「日志 → 链路」的跳转点：正则必须与 LOG_FORMAT 里的 trace= 对齐
apiVersion: 1
datasources:
  - name: Loki
    type: loki
    uid: loki
    access: proxy
    url: http://loki:3100
    jsonData:
      maxLines: 1000
      derivedFields:
        - name: TraceID
          matcherRegex: 'trace=([0-9a-f]{32})'
          url: '${__value.raw}'
          datasourceUid: tempo
```

```yaml
# deploy/grafana/provisioning/datasources/tempo.yml（阶段四）
apiVersion: 1
datasources:
  - name: Tempo
    type: tempo
    uid: tempo
    access: proxy
    url: http://tempo:3200
    jsonData:
      tracesToLogV2:
        datasourceUid: loki
        filterByTraceID: true
```

> 三个数据源**拆成三个文件**而不是写在一起：Grafana 会按文件分别创建/更新，
> 改一个后端不会动到另外两个。

```yaml
# deploy/grafana/provisioning/dashboards/default.yml
apiVersion: 1
providers:
  - name: simplejob
    folder: SimpleJob
    type: file
    options:
      path: /var/lib/grafana/dashboards
```

### 7.2 看板 JSON（`deploy/grafana/dashboards/simplejob-overview.json`）

```json
{
  "uid": "simplejob-overview",
  "title": "SimpleJob 总览",
  "tags": ["simplejob"],
  "timezone": "browser",
  "schemaVersion": 39,
  "version": 1,
  "time": { "from": "now-6h", "to": "now" },
  "refresh": "30s",
  "templating": { "list": [] },
  "annotations": { "list": [] },
  "panels": [
    {
      "id": 1, "type": "stat", "title": "QPS",
      "gridPos": { "h": 6, "w": 6, "x": 0, "y": 0 },
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "targets": [
        { "expr": "sum(rate(http_requests_total[5m]))", "legendFormat": "req/s" }
      ],
      "fieldConfig": { "defaults": { "unit": "reqps", "decimals": 2 }, "overrides": [] },
      "options": { "colorMode": "value", "graphMode": "area", "textMode": "value" }
    },
    {
      "id": 2, "type": "stat", "title": "5xx 比例",
      "gridPos": { "h": 6, "w": 6, "x": 6, "y": 0 },
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "targets": [
        {
          "expr": "sum(rate(http_requests_total{status=~\"5..\"}[5m])) / sum(rate(http_requests_total[5m]))",
          "legendFormat": "error ratio"
        }
      ],
      "fieldConfig": {
        "defaults": {
          "unit": "percentunit", "decimals": 2,
          "thresholds": {
            "mode": "absolute",
            "steps": [
              { "color": "green", "value": null },
              { "color": "orange", "value": 0.01 },
              { "color": "red", "value": 0.05 }
            ]
          }
        },
        "overrides": []
      },
      "options": { "colorMode": "background", "graphMode": "none", "textMode": "value" }
    },
    {
      "id": 3, "type": "timeseries", "title": "P95 延迟（按接口）",
      "gridPos": { "h": 8, "w": 12, "x": 12, "y": 0 },
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "targets": [
        {
          "expr": "histogram_quantile(0.95, sum by (le, handler, method) (rate(http_request_duration_seconds_bucket[5m])))",
          "legendFormat": "{{ method }} {{ handler }}"
        }
      ],
      "fieldConfig": { "defaults": { "unit": "s" }, "overrides": [] }
    },
    {
      "id": 4, "type": "timeseries", "title": "QPS（按状态）",
      "gridPos": { "h": 8, "w": 12, "x": 0, "y": 8 },
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "targets": [
        {
          "expr": "sum by (status) (rate(http_requests_total[5m]))",
          "legendFormat": "{{ status }}"
        }
      ]
    },
    {
      "id": 5, "type": "piechart", "title": "候选人状态分布",
      "gridPos": { "h": 8, "w": 8, "x": 0, "y": 16 },
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "targets": [
        { "expr": "simplejob_candidate_status_count", "legendFormat": "{{ status }}" }
      ],
      "options": { "displayLabels": ["name", "value"], "legend": { "displayMode": "list", "placement": "right" } }
    },
    {
      "id": 6, "type": "stat", "title": "后台任务健康（存活 / 连续失败）",
      "gridPos": { "h": 8, "w": 8, "x": 8, "y": 16 },
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "targets": [
        {
          "expr": "(time() - simplejob_bg_task_last_run_seconds) > simplejob_bg_task_expected_interval_seconds * 3",
          "legendFormat": "停摆: {{ job }}"
        },
        {
          "expr": "simplejob_bg_task_consecutive_failures",
          "legendFormat": "连续失败: {{ job }}"
        }
      ],
      "fieldConfig": {
        "defaults": {
          "unit": "none",
          "thresholds": {
            "mode": "absolute",
            "steps": [
              { "color": "green", "value": null },
              { "color": "red", "value": 1 }
            ]
          }
        },
        "overrides": []
      },
      "options": { "colorMode": "background", "graphMode": "none" }
    },
    {
      "id": 7, "type": "timeseries", "title": "外部服务耗时（OCR/AI）",
      "gridPos": { "h": 8, "w": 8, "x": 16, "y": 16 },
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "targets": [
        {
          "expr": "rate(simplejob_external_request_duration_seconds_sum[5m]) / rate(simplejob_external_request_duration_seconds_count[5m])",
          "legendFormat": "{{ service }}"
        }
      ],
      "fieldConfig": { "defaults": { "unit": "s" }, "overrides": [] }
    },
    {
      "id": 8, "type": "timeseries", "title": "日志队列 / 监听进程",
      "gridPos": { "h": 8, "w": 24, "x": 0, "y": 24 },
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "targets": [
        { "expr": "simplejob_log_queue_size", "legendFormat": "queue size" },
        { "expr": "simplejob_log_listener_alive", "legendFormat": "listener alive" }
      ]
    }
  ]
}
```

> 建议再建「依赖」与「后台任务」两页，把 PG 连接池、Redis、邮件机器人轮询延迟放进去。

---

## 8. 监控栈编排

### 8.1 `docker-compose.monitoring.yml`

```yaml
name: simplejob-monitoring

services:
  prometheus:
    image: prom/prometheus:v2.54.0
    restart: unless-stopped
    volumes:
      - ./deploy/prometheus:/etc/prometheus:ro
      - prom_data:/prometheus
    command:
      - --config.file=/etc/prometheus/prometheus.yml
      - --storage.tsdb.retention.time=30d
      - --web.enable-lifecycle
    ports: ["9090:9090"]

  alertmanager:
    image: prom/alertmanager:v0.27.0
    restart: unless-stopped
    volumes: ["./deploy/alertmanager:/etc/alertmanager:ro"]
    command: ["--config.file=/etc/alertmanager/alertmanager.yml"]
    ports: ["9093:9093"]

  grafana:
    image: grafana/grafana:11.2.0
    restart: unless-stopped
    environment:
      GF_SECURITY_ADMIN_PASSWORD: ${GRAFANA_ADMIN_PASSWORD:?must set}
      GF_USERS_ALLOW_SIGN_UP: "false"
    volumes:
      - ./deploy/grafana/provisioning:/etc/grafana/provisioning:ro
      - ./deploy/grafana/dashboards:/var/lib/grafana/dashboards:ro
      - grafana_data:/var/lib/grafana
    ports: ["${MONITORING_BIND:-127.0.0.1}:3000:3000"]
    depends_on: [prometheus, loki]

  loki:
    image: grafana/loki:3.2.0
    restart: unless-stopped
    command: -config.file=/etc/loki/loki-config.yml
    volumes: ["./deploy/loki:/etc/loki:ro", loki_data:/loki]
    ports: ["3100:3100"]

  # Grafana Alloy：Promtail 的官方继任者（Promtail 已于 2026-03-02 EOL）
  alloy:
    image: grafana/alloy:v1.11.0
    restart: unless-stopped
    command:
      - run
      - --storage.path=/var/lib/alloy/data
      - /etc/alloy/config.alloy
    volumes:
      - ./deploy/loki/alloy.alloy:/etc/alloy/config.alloy:ro
      - ../logs:/var/log/simplejob:ro     # 与应用共享日志目录
    depends_on: [loki]

  postgres-exporter:
    image: promcommunity/postgres-exporter:v0.16.0
    environment:
      DATA_SOURCE_NAME: "postgresql://${DB_USERNAME}:${DB_PASSWORD}@postgres:5432/${DB_NAME}?sslmode=disable"

  redis-exporter:
    image: oliver006/redis_exporter:v1.64.0
    command: ["--redis.addr=redis:6379"]

  node-exporter:
    image: prom/node-exporter:v1.8.2
    volumes: ["/:/host:ro"]
    command: ["--path.rootfs=/host"]

  blackbox-exporter:
    image: prom/blackbox-exporter:v0.25.0
    volumes: ["./deploy/blackbox/blackbox.yml:/etc/blackbox_exporter/config.yml:ro"]

  pushgateway:
    image: prom/pushgateway:v1.9.0
    restart: unless-stopped

  otel-collector:
    image: otel/opentelemetry-collector-contrib:0.108.0
    restart: unless-stopped
    volumes: ["./deploy/otel/otel-collector-config.yml:/etc/otelcol-contrib/config.yaml:ro"]
    ports: ["4317:4317", "4318:4318"]

  tempo:
    image: grafana/tempo:2.6.0
    command: ["-config.file=/etc/tempo/tempo-config.yml"]
    volumes: ["./deploy/tempo:/etc/tempo:ro"]

volumes:
  prom_data:
  grafana_data:
  loki_data:
```

### 8.2 Blackbox 配置 `deploy/blackbox/blackbox.yml`

```yaml
modules:
  http_2xx:
    prober: http
    timeout: 5s
    http:
      valid_status_codes: [200]
      method: GET
      preferred_ip_protocol: ip4
```

---

## 9. 合成监控（主动拨测）

### 9.1 新增 `scripts/ci/synthetics.py`

复用 `smoke.py` 的检查项，结果推 Pushgateway，供 Prometheus 告警：

```python
#!/usr/bin/env python3
"""合成监控：从外部视角拨测核心链路，指标推 Pushgateway。"""
from __future__ import annotations

import os
import time

import httpx
from prometheus_client import CollectorRegistry, Gauge, push_to_gateway

BASE = os.environ.get("SMOKE_BASE_URL", "https://hr.example.com")
EMAIL = os.environ.get("SMOKE_SEED_EMAIL", "boss@qq.com")
PASSWORD = os.environ.get("SMOKE_SEED_PASSWORD", "111111")
GATEWAY = os.environ.get("PUSHGATEWAY_URL", "http://pushgateway:9091")

registry = CollectorRegistry()
_success = Gauge("simplejob_synthetic_probe_success", "合成探测成功(1)/失败(0)", ["check"], registry=registry)
_duration = Gauge("simplejob_synthetic_probe_duration_seconds", "合成探测耗时", ["check"], registry=registry)

_failed: list[str] = []


def run(check: str, fn) -> None:
    start = time.perf_counter()
    ok = 0.0
    try:
        r = fn()
        if r.status_code < 500:
            ok = 1.0
    except Exception:
        ok = 0.0
    _success.labels(check).set(ok)
    _duration.labels(check).set(time.perf_counter() - start)
    if ok == 0.0:
        _failed.append(check)


def main() -> int:
    with httpx.Client(base_url=BASE, timeout=10.0) as c:
        run("healthz", lambda: c.get("/healthz"))
        run("readyz", lambda: c.get("/readyz"))

        def login():
            r = c.post("/api/user/token", json={"email": EMAIL, "password": PASSWORD})
            token = r.json().get("access_token")
            c.headers["Authorization"] = f"Bearer {token}"
            return r

        run("login", login)
        run("candidate_list", lambda: c.get("/api/candidate/list", params={"page": 1, "size": 10}))
        run("dashboard_distribution", lambda: c.get("/api/candidate/candidate/distribution"))

    push_to_gateway(GATEWAY, job="simplejob-synthetics", registry=registry)
    if _failed:
        print(f"合成探测失败：{_failed}")
        return 1
    print("合成探测全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

### 9.2 定时执行

```bash
# crontab（每 5 分钟）
*/5 * * * * cd /opt/simplejob && uv run python scripts/ci/synthetics.py >> logs/synthetics.log 2>&1
```

```yaml
# 或 Kubernetes CronJob
apiVersion: batch/v1
kind: CronJob
metadata: { name: simplejob-synthetics }
spec:
  schedule: "*/5 * * * *"
  jobTemplate:
    spec:
      template:
        spec:
          restartPolicy: Never
          containers:
            - name: synthetics
              image: simplejob-app:latest
              command: ["python", "scripts/ci/synthetics.py"]
```

对应告警：

```yaml
- alert: SyntheticProbeFailing
  expr: simplejob_synthetic_probe_success == 0
  for: 5m
  labels: { severity: p0 }
  annotations: { summary: "外部拨测失败：{{ $labels.check }}" }
```

---

## 10. 告警分级 / 值班 / Runbook

### 10.1 分级与路由

| 级别 | 判定 | 通道 | 响应 |
|---|---|---|---|
| **P0** | 服务不可用、依赖宕机、邮件链路中断 | 电话 + 钉钉 | 5 分钟内响应，15 分钟未确认升级 |
| **P1** | 错误率/延迟劣化、后台任务死亡、AI 异常、爆破 | 钉钉 + 邮件 | 30 分钟内响应 |
| **P2** | 资源水位、证书、备份、业务积压 | 邮件 + 钉钉（静默时段） | 工作日内处理 |
| **P3** | 业务量异常、趋势类 | 日报/看板 | 无需即时响应 |

### 10.2 Runbook 模板（每条告警一份）

```markdown
# Runbook: {{ alertname }}

## 现象
- 告警表达式：`{{ expr }}`
- 当前值 / 阈值：
- Grafana：<面板链接>

## 快速定位
1. 看总览：QPS / 错误率 / P95 是否同时异常？
2. 看依赖：PG / Redis / 邮件 / OCR 是否同时告警？
3. 看日志（Loki）：
   `sum(count_over_time({job="simplejob"} |= "{{ 关键字 }}" [10m]))`
4. 看链路（Tempo）：按 trace_id 下钻。

## 处置
- 单点：`docker compose restart app`
- 依赖：切备用/降级（关闭 `GRAPH_OPEN` / `MAIL_BOT_ENABLED`）
- 回滚：`git revert` + 重新构建镜像

## 升级
- 5 分钟未恢复 → 二级值班；15 分钟 → 负责人

## 复盘
- 时间线 / 根因 / 改进项（落到 backlog）
```

**本项目必须覆盖的关键字**（写进 Runbook）：
`[timeout_sweep] 推进失败`、`node_error`、`简历文件不存在`、`Redis 未初始化`、`Token expired`、`登录失败`、`resume.download`。

### 10.3 告警自检（防「告警系统自己坏了」）

- **Dead man's switch**：合成监控每 5 分钟推一次心跳指标；若 10 分钟无数据 → 触发 `MonitoringItselfDown`。
- **通知渠道连通性**：每天发一条测试告警。
- **月度演练**：手动停 Redis、杀日志监听进程、停邮件机器人，验证告警可达且内容正确。

---

## 11. 前端监控（简述）

| 能力 | 方案 |
|---|---|
| JS 错误 / 性能 | Sentry（`@sentry/vue`）或前端 APM；DSN 走环境变量注入 |
| 关键操作 | 复用后端 `request_id` 上报，便于前后端串联 |
| 静态资源 | Nginx access log + Blackbox 拨测首页 |
| 白屏/接口 5xx | Sentry `beforeSend` 过滤；接口错误率进 Grafana |

> 前端告警与后端统一进同一个钉钉群，按 `service=hr-frontend` 区分。

---

## 12. 分阶段实施方案

整体拆成 **5 个阶段**：阶段一收敛到「最小可用」，上线即有价值；
后续阶段逐层补完，每个阶段**独立可用、独立验收**。

### 12.1 阶段总览

```mermaid
flowchart LR
    P1["阶段一 最小可用<br/>探针 + RED + 5 条告警"] --> P2["阶段二 指标与告警补全"]
    P2 --> P3["阶段三 日志与看板"]
    P3 --> P4["阶段四 链路追踪"]
    P1 --> P5["阶段五 合成监控与运营闭环"]
```

| 阶段 | 一句话目标 | 工期 | 依赖 | 主要章节 |
|---|---|---|---|---|
| **一** | 自动发现「服务挂了 / 依赖挂了」，1 分钟内到人 | 0.5～1 天 | 无 | §1、§2.1-2.3、§5、§6 |
| **二** | 指标与告警覆盖业务面，并做降噪 | 1～2 天 | 一 | §2.2、§2.4、§5.2、§6.1 |
| **三** | 出故障能查日志、能看曲线 | 2 天 | 一 | §3、§7 |
| **四** | 能定位「卡在哪一环」 | 2 天 | 三 | §4 |
| **五** | 外部视角兜底 + 运营闭环 | 1～2 天 + 持续 | 一 | §8、§9、§10、§11 |

> **前置说明**：后台任务这一层的调度/重试/告警判据代码**已经写完并测过**
> （§0.4），阶段一只要把它接入指标暴露即可，不需要再改业务代码。

---

### 12.2 阶段一：最小可用监控（0.5～1 天）　✅ 已落地

> **落地状态（2026-11-23）**：以下均已实现并通过回归测试
> （`tests/test_health_router.py` 6 条、`tests/test_metrics_endpoint.py` 6 条）。
> 新增文件见 §0.4。

**目标**：服务或依赖挂了，**1 分钟内通知到人**，且容器行为正确（该重启的重启、该摘流量的摘流量）。

**做什么**

| 项 | 章节 | 说明 |
|---|---|---|
| 健康检查三端点 | §1.2 / §1.3 / §1.4 | `/healthz` `/startupz` `/readyz`（readyz 带 5s 缓存） |
| 容器探针 | §1.5 | Dockerfile `HEALTHCHECK` 指 `/healthz`；compose 用 `/readyz` |
| `/metrics` + HTTP RED | §2.1 / §2.2 / §2.3 | 先只暴露 `http_requests_*` 与后台任务三个指标 |
| 依赖 exporter | §5.1 / §11 | node / postgres / redis / blackbox |
| Prometheus | §5.1 | 抓取配置（含 pushgateway） |
| 告警规则（最小集） | §5.2 中标 ⭐ 的 5 条 | 见下 |
| Alertmanager + 钉钉 | §6.1 / §6.2 | 只配 P0 通道 + 默认模板 |
| 后台任务心跳 | §2.5 | 代码已就绪，只补基类埋点 |

**最小告警集（⭐ = 阶段一必须上）**

```yaml
SimpleJobDown          # up == 0
SimpleJobReadyFailing  # readyz 探测失败
PostgresDown           # pg_up == 0
RedisDown              # redis_up == 0
HighErrorRate5xx       # 5xx 比例 > 1%
```

**验收**

- [ ] 停 Redis → `/readyz` 返回 503，**且容器不重启**
- [ ] 停 PG → 1 分钟内钉钉收到 P0
- [ ] `/metrics` 能看到 `http_requests_total` 与 `simplejob_bg_task_last_run_seconds`
- [ ] `docker compose ps` 全部 healthy；杀 app 能自动拉起

**本阶段明确不做**（留给后续）：业务埋点、Loki、Grafana 看板、Tempo、合成监控、Runbook。

> **为什么这样切**：阶段一已经覆盖「服务不可用」这个最高频、最致命的故障面，
> 且不依赖任何新组件（Prometheus + Alertmanager 是唯一新增）。

---

### 12.3 阶段二：指标与告警补全（1～2 天）　✅ 已落地

> **落地状态（2026-11-24）**：15 项自定义指标全部埋点完成，告警规则 22 条
> （6 个 group），新增 10 份 Runbook。回归测试见 `tests/test_phase2_metrics.py`（16 条）。
> 详细记录见 [change2026-11-24.md](./change2026-11-24.md)。

**目标**：从「知道挂了」升级到「知道为什么挂、影响多大」，并把噪声压下去。

**做什么**

| 项 | 章节 |
|---|---|
| 业务埋点（登录失败/限流、简历下载、工作流节点、外部调用） | §2.4 |
| 其余自定义指标（`simplejob_*` 全量） | §2.2 |
| 其余告警规则（P95、爆破、外部依赖失败率、后台任务失败、日志链路、证书、磁盘） | §5.2 |
| 抑制 / 静默规则 | §6.1 `inhibit_rules` |
| Runbook 雏形（先给 P0/P1 写） | §10.2 |

**验收**

- [ ] 5xx 比例 > 1% 触发 P0；P95 > 2s 触发 P1
- [ ] 5 分钟登录失败 > 50 → 爆破告警触发
- [ ] **停 PG 只发 1 条根因告警**（抑制生效，不再 5 条齐响）
- [ ] 后台任务连续 3 次执行失败 → `[bg_task_alert]` 触发（Loki 或指标任选其一）
- [ ] `daily_times` 模式下不因固定阈值误报（生产验证）

---

### 12.4 阶段三：日志与看板（2 天）　✅ 已落地

> **落地状态（2026-11-24）**：Loki + Grafana Alloy + Grafana 全部写入编排并启用；
> 4 条 Loki Ruler 日志告警；3 个数据源 + 13 面板总览看板。
> 结构校验见 `tests/test_monitoring_stack.py`（13 条）。
> 详细记录见 [change2026-11-24.md](./change2026-11-24.md)。

**目标**：出问题能查日志、能看曲线，排障从「猜」变成「看」。

**做什么**

| 项 | 章节 |
|---|---|
| Loki + Grafana Alloy 采集（**Promtail 已 EOL，勿用**） | §3.1 |
| 日志告警（ERROR 突增、关键关键字） | §3.2 |
| Grafana 数据源（Prometheus / Loki） | §7.1 |
| 总览看板（RED + 后台任务） | §7.2 |

> **采集器选型**：阶段三起统一用 **Grafana Alloy**。Promtail 已于 2026-03-02 EOL；
> Alloy 同时是阶段四 OTel/Tempo 的载体，避免中途换组件。详见 §3 开头说明。

**验收**

- [ ] 能按 `request_id` 检索到一次请求的全部日志
- [ ] Grafana 能同时看到 RED、依赖、业务分布、后台任务
- [ ] 1 分钟内定位一次模拟故障
- [ ] 杀日志监听进程 → `LogListenerDead` 触发
- [ ] `alloy` 容器 `ready`，Loki 里能查到 `{job="simplejob"}` 的数据

---

### 12.5 阶段四：链路追踪（2 天）　✅ 已落地

> **落地状态（2026-11-24）**：`app/core/tracing.py` + lifespan 接入；
> Tempo 与 Alloy 的 OTLP 接收/导出已启用；日志格式注入 `trace_id`/`span_id`；
> Loki→Tempo 互跳配置完成。回归测试见 `tests/test_monitoring_stack.py`。
> 详细记录见 [change2026-11-24.md](./change2026-11-24.md)。

**目标**：知道「这一次请求卡在哪一环」。

**做什么**

| 项 | 章节 |
|---|---|
| OpenTelemetry 初始化 + FastAPI 自动埋点 | §4.1 / §4.2 |
| 日志注入 `trace_id` / `span_id` | §4.3 |
| Alloy OTLP 接收 → Tempo | §4 / `deploy/loki/alloy.alloy` |
| Grafana Tempo 数据源 + 互跳 | §4.3 / §7.1 |

> **当前范围说明**：链路已覆盖到 **FastAPI（ASGI）→ BackgroundTask → LangGraph 节点**
> 三层（见 §4.4）。SQLAlchemy / Redis / httpx 的自动插桩仍属可选增强——
> 它们各自需要额外的 instrumentation 包，且会让单次请求的 span 数涨一个量级；
> 「等外部服务还是等 DB」目前由 `simplejob_external_request_duration_seconds` 回答。

**验收**

- [ ] 一个请求能看到 FastAPI → BackgroundTask → LangGraph 节点的 span
- [ ] 日志面板能点 `trace_id` 跳到 Tempo
- [ ] 出错节点在 Tempo 里是 ERROR 状态，且带异常事件
- [ ] （可选增强后）PG / Redis / 外部调用在 Tempo 里逐跳出 span

---

### 12.6 阶段五：合成监控与运营闭环（1～2 天 + 持续）　✅ 已落地

> **落地状态（2026-11-24）**：合成监控脚本 + 循环容器、两条告警（含死人开关）、
> Runbook 全量（28 份 + 索引/值班/演练清单）已完成。
> 回归测试见 `tests/test_synthetics.py`（11 条）。
>
> ⬜ **未做**：前端 Sentry 接入（需账号/DSN，属独立决策，见 §11 与 change 文档的
> 「需人工确认」章节）。

**目标**：内部监控之外再加「外部视角」，并把告警变成流程而不是配置。

**做什么**

| 项 | 章节 | 状态 |
|---|---|---|
| 合成监控（Cron + Pushgateway） | §8 / §9 | ✅ `scripts/ci/synthetics.py` + `deploy/scripts/synthetics-loop.sh` + compose 服务 |
| 死开关（`MonitoringItselfDown`） | §10.3 | ✅ 心跳指标 + 告警 + 演练清单 |
| Runbook 全量 + 值班 + 演练 | §10.2 / §10.3 | ✅ `docs/runbook/README.md`（索引/值班模板/月度演练） |
| 前端监控（Sentry / 接口错误率） | §11 | ⬜ 待决策 |

**验收**

- [ ] 断网 / 停服 → `SyntheticProbeFailing` 触发　　✅ 规则已就位，**演练待执行**
- [ ] 拔掉合成监控 → `MonitoringItselfDown` 触发（死开关有效）　　✅ 规则已就位，**演练待执行**
- [x] 每条告警有 Runbook；月度演练**清单**已就位（记录待每月执行）
- [x] 合成探测指标纳入看板（新增 2 个面板）

---

### 12.7 全局验收清单

- [ ] `/healthz` 不查依赖、`/readyz` 查依赖且带缓存
- [ ] `/metrics` 含全部 `simplejob_*` 自定义指标，且**无高基数标签**
- [ ] `docker compose ps` 全部 healthy；杀 app 能自动拉起
- [ ] 停 PG/Redis → 告警 1 分钟内到达钉钉
- [ ] 杀日志监听进程 → `LogListenerDead` 触发
- [ ] 邮件机器人超过 3 个周期未成功轮询 → `MailBotDead` 触发
- [ ] 巡检任务停摆 / 连续失败 → `BgTaskNotRunning` / `BgTaskFailing` 触发
- [ ] `daily_times` 模式下**不会**因固定阈值误报（生产环境验证）
- [ ] 重试耗尽 3 次后才记为一次「执行失败」，且连续 3 次执行失败才告警（§2.5.3）
- [ ] 启动 2 分钟后完成首次执行（`BACKGROUND_TASK_STARTUP_DELAY_SECONDS`），不出现长空窗
- [ ] 心跳埋点在基类（`_on_success`/`_on_failure`），业务 `_run_once` 里没有 `heartbeat()` 调用
- [ ] 邮件轮询 `expected` 为 15 秒（`MAIL_POLL_INTERVAL_SECONDS`），巡检在 `daily_times` 下为 8 小时
- [ ] `DEBUG=True` 未泄漏到生产（`DebugModeInProduction` 不触发）
- [ ] Grafana 能同时看到 RED、依赖、业务分布、后台任务
- [ ] **Loki 里能按 `request_id` / `trace_id` 检索到完整请求日志**（阶段三）
- [ ] **Grafana 日志面板点 `trace_id` 能跳到 Tempo**（阶段三/四打通）
- [ ] **Tempo 里能看到一次请求的 FastAPI span**，且带 service.name / env 资源属性（阶段四）
- [x] **合成探测指标已进看板；两条合成告警已就位**（阶段五，演练待执行）
- [x] **每条告警都有 Runbook 并在索引中登记**（阶段五）
- [ ] 合成监控断网/停服可告警（规则就绪，**需人工演练确认**）
- [ ] 每条告警有 Runbook，关键字已覆盖

---

## 13. 风险与注意事项

| 风险 | 影响 | 应对 |
|---|---|---|
| gunicorn 单 worker | 单点故障；后台任务与 API 同生共死 | 告警按单点设计；liveness 含后台任务心跳；未来拆邮件机器人以支持多 worker |
| 指标高基数（candidate_id/email） | Prometheus 内存暴涨 | 标签白名单审查，CI 加 `promtool check metrics` |
| readiness 直接打依赖 | 探针打爆 DB/Redis | 结果缓存 5s；探针超时 1s；连续失败才判不健康 |
| 日志监听进程静默死亡 | 日志丢失且无感知 | `LOG_LISTENER_ALIVE` + `LOG_QUEUE_SIZE` 双指标 |
| 邮件系统故障时告警丢失 | 告警静默 | P0 走电话/钉钉，不依赖邮件 |
| 告警风暴 | 淹没真实故障 | `group_*` + `inhibit_rules` + `for` 收敛 |
| 外部服务（OCR/AI）限流 | 简历解析积压 | 失败率告警 + 队列/积压指标 + 降级开关 |
| 证书/域名到期 | 站点不可用 | Blackbox 证书到期告警（<7 天） |
| **固定阈值判断后台任务存活** | `daily_times` 下最大间隔 8 小时，写死阈值会永久误报 | 阈值一律取 `simplejob_bg_task_expected_interval_seconds`（§2.5） |
| **多 worker 下指标丢失** | `prometheus_client` 指标是进程内的；多 worker 时 Prometheus 只抓到其中一个 | 设 `PROMETHEUS_MULTIPROC_DIR`（instrumentator 自动聚合）+ Gauge 指定 `multiprocess_mode`（§2.3.1） |
| **重试掩盖真实故障** | 重试 3 次后才记一次失败，瞬时抖动被吸收；但持续故障的感知延迟变长 | 重试次数可配（`BACKGROUND_TASK_RETRY_TIMES`）；同时看 `consecutive_failures` 与错误日志 |
| **邮件轮询节奏** | 现为固定 15 秒（`MAIL_POLL_INTERVAL_SECONDS`）；调大则候选人回复延迟变长 | 间隔纳入看板；按需调整该配置 |
| **`DEBUG=True` 泄漏到生产** | 调度模式按 `DEBUG` 推导，误设会让巡检从「每日时刻」变成「每 15 秒一轮」（频率 ×120） | `DebugModeInProduction` 告警（§5.2）；上线检查清单核对 `DEBUG` |
| **启动宽限期的监控空窗** | 启动后 2 分钟内没有心跳，`BgTaskNotRunning` 可能短时触发 | 告警 `for: 10m` > 启动宽限；或把启动标记纳入状态判断 |
| **中断节点被 `except Exception` 吞掉** | 状态图从不挂起，恢复接口收不到数据（已修，见 §0.4 / change2026-11-17） | 中断节点保持裸调用；不要加 `@node_error_wrapper` |
| **采集器选型踩坑** | Promtail 已于 2026-03-02 EOL；照抄旧教程会引入无人维护的组件 | 阶段三统一用 **Grafana Alloy**（§3）；配置用 River，迁移工具见官方文档 |
| **日志格式与采集正则脱节** | 改了 `LOG_FORMAT` 但没同步 Alloy 的 `stage.regex` → 日志进得去但抽不出 `request_id`/`trace_id` | `tests/test_monitoring_stack.py::test_alloy_regex_matches_real_log_lines` 双向锁死 |
| **链路导出端不可用** | Alloy/Tempo 挂掉时 span 丢失 | BatchSpanProcessor 自带重试与丢弃；OTel SDK 不会因此拖垮请求。需要「链路完整性」告警时再补 |
| **采样导致链路缺失** | 默认 10% 采样，问题请求可能没被采到 | `TRACE_SAMPLE_RATE` 可调；DEBUG 模式自动全量。排障期可临时调高 |
| **Alloy 成为 exporter 采集单点** | postgres/redis/blackbox 的指标改由 Alloy remote_write；Alloy 挂掉这三个依赖的指标一起断（此前各 exporter 独立） | 收敛前已确认收益（省 3 容器）大于代价；如需解耦，把对应 job 挪回 Prometheus 即可（§5.3） |
| **remote_write 与 scrape 重复** | 同一指标被采两次会导致告警误判 / 看板数值翻倍 | 交出去的 job 必须从 `prometheus.yml` 删除；测试 `test_prometheus_no_longer_scrapes_folded_exporters` 锁死 |
| **监控服务暴露面** | Prometheus/Alertmanager/Loki/Grafana 若对外：指标含 QPS/错误率/候选人分布，日志含 request_id 与用户操作，Grafana 能看全部看板；且前端无 TLS，密码明文传输 | 四个监控服务一律 `${MONITORING_BIND:-127.0.0.1}`（默认回环）；排障走 SSH 隧道。要对外就单独上 Caddy + HTTPS，**不要**只加 Basic Auth 代替 TLS（详见部署文档 §6.3.1） |

---

## 附录 A：新增/修改文件清单

**新增（不改动现有业务逻辑）**

```
app/routers/health_router.py          # 健康检查
app/tasks/scheduler.py                # ✅ 已落地：按模式算延迟/最大间隔（参数按需取值）
app/tasks/retry.py                    # ✅ 已落地：失败重试（指数退避）
app/tasks/mail_poll_loop.py           # ✅ 已落地：MailPollTimer（已并入 PeriodicTaskManager）
app/core/metrics.py                   # ✅ 已落地：指标定义（阶段一/二）
app/core/tracing.py                   # ✅ 已落地：OpenTelemetry 初始化 + FastAPI 自动埋点
app/tasks/metrics_sampler.py          # ✅ 已落地：日志链路 / 候选人状态采样
deploy/prometheus/prometheus.yml
deploy/prometheus/alerts.yml          # ✅ 已落地：22 条规则 / 6 group
deploy/alertmanager/alertmanager.yml  # ✅ 已落地：路由 + 抑制（无 templates/，见下）
deploy/dingtalk-webhook/server.py     # ✅ 已落地：自建钉钉转发（替代第三方适配器）
deploy/docker/Dockerfile.dingtalk-webhook
deploy/grafana/provisioning/datasources/prometheus.yml
deploy/grafana/provisioning/datasources/loki.yml        # ✅ 已落地
deploy/grafana/provisioning/datasources/tempo.yml       # ✅ 已落地（阶段四）
deploy/grafana/provisioning/dashboards/default.yml
deploy/grafana/dashboards/simplejob-overview.json       # ✅ 已落地：13 面板
deploy/loki/loki-config.yml           # ✅ 已落地：单二进制 + Ruler
deploy/loki/alloy.alloy               # ✅ 已落地：River，替代已 EOL 的 Promtail
deploy/loki/rules/simplejob.yaml      # ✅ 已落地：4 条日志告警
deploy/tempo/tempo-config.yml         # ✅ 已落地（阶段四）
deploy/blackbox/blackbox.yml
deploy/docker-compose.monitoring.yml  # ✅ 已落地：阶段一～四全部启用
docker-compose.monitoring.yml
scripts/ci/synthetics.py              # 阶段五
docs/runbook/*.md                     # ✅ 已落地：P0/P1 Runbook ×10
tests/test_scheduler.py                # ✅ 已落地：调度/重试/计时器
tests/test_email_reply_interrupt.py   # ✅ 已落地：中断节点回归（3 例）
tests/test_health_router.py           # ✅ 已落地（7 例）
tests/test_metrics_endpoint.py        # ✅ 已落地（6 例）
tests/test_dingtalk_webhook.py        # ✅ 已落地（8 例）
tests/test_phase2_metrics.py          # ✅ 已落地（16 例）
tests/test_monitoring_stack.py        # ✅ 已落地（13 例）：部署产物结构校验
```

> `deploy/alertmanager/templates/dingtalk.tmpl` **已删除**：`webhook_configs` 没有
> `message` 字段（写了 Alertmanager 起不来），渲染改在 `dingtalk-webhook` 里做。
> `deploy/otel/otel-collector-config.yml` **未创建**：采集侧统一用 Alloy 的
> OTLP 组件，不再单独起 otel-collector。

**修改（仅插入，不改逻辑）**

```
app/main.py                           # Instrumentator + setup_tracing
app/routers/__init__.py               # 注册 health_router（函数内 import，避免包属性覆盖）
app/core/lifespan.py                  # _started 标记 + MetricsSampler + 链路初始化
app/core/logging_config.py            # _RequestIdFilter 注入 trace_id/span_id
app/core/http_client.py               # 外部调用埋点
app/core/rate_limit.py                # 限流计数
app/routers/user_router.py            # 登录失败计数
app/workflow/error_handler.py         # 节点失败/耗时
app/tasks/timeout_tasks.py            # heartbeat("email-reply-timeout-sweep")
app/tasks/mail_submission_tasks.py    # heartbeat("mail-submission-sweep")
app/tasks/periodic_task.py            # ✅ 已落地：启动宽限钩子 + 重试 + _on_failure/[bg_task_alert] + _log_name()
app/core/config.py                    # ✅ 已落地：PERIODIC_TASK_MODE/MAIL_POLL_MODE computed field、MAIL_POLL_INTERVAL_SECONDS、BACKGROUND_TASK_*
utils/emailbot/mail_manager.py        # MailPollTimer.start/close（心跳在基类埋点）
docker/Dockerfile.backend             # HEALTHCHECK 指向 /healthz
docker-compose.yml                    # app.healthcheck
app/workflow/candidate_nodes/check_availability_node.py  # ✅ 已落地：中断节点不再吞 GraphInterrupt
```

## 附录 B：常用排障 PromQL

```promql
# 实时 QPS（按状态）
sum by (status) (rate(http_requests_total[5m]))

# 错误率
sum(rate(http_requests_total{status=~"5.."}[5m]))
  / sum(rate(http_requests_total[5m]))

# 慢接口 Top10（P95）
topk(10, histogram_quantile(0.95,
  sum(rate(http_request_duration_seconds_bucket[5m])) by (le, route)))

# 后台任务是否在失败（「执行失败」= 重试耗尽）
simplejob_bg_task_consecutive_failures

# 后台任务停摆但未失败（循环停了）
(time() - simplejob_bg_task_last_run_seconds) 
  > simplejob_bg_task_expected_interval_seconds * 3
  and simplejob_bg_task_consecutive_failures == 0

# 日志队列趋势
simplejob_log_queue_size

# 邮件/ OCR 失败率
sum(rate(simplejob_external_request_total{result="error"}[10m])) by (service)
  / sum(rate(simplejob_external_request_total[10m])) by (service)

# 处理异常候选人
simplejob_candidate_status_count{status="处理异常"}

# 合成探测可用性
simplejob_synthetic_probe_success
```

### 日志告警（Loki / LogQL，无需 prometheus-client）

```logql
# 后台任务重试耗尽（固定关键字，见 §2.5.3）
{job="simplejob"} |= "[bg_task_alert]"

# ERROR 突增
sum(count_over_time({job="simplejob"} |~ "ERROR|Exception" [5m]))

# 按 request_id 串联一次请求
{job="simplejob"} |= "a3f9c2d8"
```
