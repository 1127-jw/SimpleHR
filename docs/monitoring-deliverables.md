# 监控告警体系 · 分阶段交付清单

> 本文按**阶段一 → 五**逐项列出「新增了什么、动了哪些代码」，是
> [monitoring-phases-summary.md](./monitoring-phases-summary.md)（讲「为什么」）的配套清单。
>
> 原始记录：[change2026-11-23.md](./change2026-11-23.md)（阶段一）、
> [change2026-11-24.md](./change2026-11-24.md)（阶段二～五 + 跨阶段加固）。
>
> 标注约定：**新增** = 该阶段首次创建；**修改** = 在已有文件上扩展。

## 现状速查

| 指标 | 数值 |
|---|---|
| Prometheus 告警规则 | **24 条 / 7 个 group** |
| Loki 日志告警 | **4 条** |
| Alertmanager 抑制规则 | 4 条 |
| 监控栈容器 | **10 个**（prometheus / alertmanager / dingtalk-webhook / node-exporter / pushgateway / loki / alloy / grafana / tempo / synthetics） |
| Grafana 看板面板 | **15 个** |
| Runbook | **25 份单册 + README 索引** |
| 监控相关回归测试 | 85 条（全量 403 条通过） |

### 全链路架构图

> ⚠️ 架构图 HTML（`docs/monitoring-pipeline.html`）在更早一轮的目录清理中丢失，
> 需要时可重新生成（源规格为 Archify dataflow，12 节点 / 14 条流）。

图中四条关键结论：

1. **三条数据流的采集策略不同**：指标全量（Prometheus 主动抓 + Alloy remote_write）；
   日志全量（Alloy 读文件）；链路按应用 SDK 抽样（默认 10%）+ `tail_sampling` 保留错误与慢请求。
2. **日志与链路在 Alloy 内部并不关联**——两条独立管道各自转发；
   靠应用写进日志的 `trace_id` / `span_id` 在 **Grafana 层**双向互跳。
3. **告警触达**：Prometheus 求值 → Alertmanager 分组/抑制/静默 → 自建适配器加签 → 钉钉；
   监控自身停摆由死人开关 `MonitoringItselfDown` 兜底。
4. **暴露面**：四个监控端口默认只绑 `127.0.0.1`，排障走 SSH 隧道；
   Alloy 是日志、链路与三个 exporter 的采集单点。

---

# 阶段一：最小可用

## 1.1 交付总表（13 项）

| # | 内容 | 类型 | 涉及文件 |
|---|---|---|---|
| 1 | 健康检查三端点 | 新增 | `app/routers/health_router.py` |
| 2 | 启动完成标记 | 修改 | `app/core/lifespan.py` |
| 3 | 指标定义 + 后台任务心跳 | 新增 | `app/core/metrics.py` |
| 4 | 接入 `/metrics`（HTTP RED） | 修改 | `app/main.py` |
| 5 | 心跳埋点上移到基类 | 修改 | `app/tasks/periodic_task.py` |
| 6 | 注册健康检查路由 | 修改 | `app/routers/__init__.py` |
| 7 | Prometheus 配置 + 最小 5 条告警 | 新增 | `deploy/prometheus/{prometheus.yml,alerts.yml}` |
| 8 | Alertmanager 配置 | 新增 | `deploy/alertmanager/alertmanager.yml` |
| 9 | Blackbox 探针配置 | 新增 | `deploy/blackbox/blackbox.yml` |
| 10 | 监控栈编排 | 新增 | `deploy/docker-compose.monitoring.yml` |
| 11 | 容器探针 + curl | 修改 | `deploy/docker/Dockerfile.backend`、`deploy/docker-compose.yml` |
| 12 | 指标依赖 | 修改 | `pyproject.toml`、`uv.lock` |
| 13 | 回归测试 | 新增 | `tests/test_health_router.py`、`tests/test_metrics_endpoint.py` |

## 1.2 新增的文件

### `app/routers/health_router.py`
三个语义分离的探针端点。核心是 readiness 的「兜住一切异常 + 结果缓存」。

```python
@router.get("/healthz")
async def healthz():
    """只证明进程活着。依赖挂了不应触发容器重启。"""
    return {"status": "ok"}

_READY_CACHE: dict = {"at": 0.0, "body": None, "status": 503}
_READY_TTL_SECONDS = 5.0

@router.get("/readyz")
async def readyz():
    checks = {}
    try:
        async with AsyncSessionFactory() as session:
            await session.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as e:                       # 探针要兜住任何异常
        checks["postgres"] = f"error: {type(e).__name__}"
    ...
```

### `app/core/metrics.py`
后台任务三项指标（阶段二继续扩充到 15 项）：

```python
BG_TASK_LAST_RUN = Gauge(..., ["job"], multiprocess_mode="mostrecent")
BG_TASK_EXPECTED_INTERVAL = Gauge(..., ["job"], multiprocess_mode="mostrecent")
BG_TASK_CONSECUTIVE_FAILURES = Gauge(..., ["job"], multiprocess_mode="max")

def heartbeat(job, expected_interval_seconds, ok=True):
    BG_TASK_EXPECTED_INTERVAL.labels(job=job).set(expected_interval_seconds)
    if ok:
        BG_TASK_LAST_RUN.labels(job=job).set(time.time())   # 失败不刷新
```

### `deploy/prometheus/prometheus.yml`（阶段一版本）
抓取应用 + PG/Redis/节点 exporter + Pushgateway + Blackbox 外部拨测。
> **阶段五前的采集分工已调整**：postgres / redis / blackbox 三个 exporter
> 内嵌进 Alloy 并 `remote_write` 回来，见文末「跨阶段加固」。

### `deploy/prometheus/alerts.yml`
阶段一为 **5 条**（`simplejob-availability` group），阶段二扩到 22 条，
阶段五再加 2 条合成告警 → 现 **24 条 / 7 group**。

### `deploy/blackbox/blackbox.yml`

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

### `deploy/alertmanager/alertmanager.yml`
路由 + 分组 + 接收者 + 抑制。**不写 `message:`**（`webhook_configs` 无此字段）。

### `deploy/dingtalk-webhook/server.py`
Alertmanager 不能直发钉钉，自建转发服务：渲染 markdown + 加签 + 校验 errcode。

```python
@app.post("/dingtalk")
async def dingtalk(payload: WebhookPayload):
    ...
    if _extract_errcode(data) != 0:
        return JSONResponse({...}, status_code=502)   # 让 Alertmanager 重试
    return JSONResponse({"code": 0, "message": "ok"})
```

## 1.3 修改的代码

| 文件 | 改动 |
|---|---|
| `app/core/lifespan.py` | 模块级 `_started` + `is_started()`，供 `/startupz`（零 IO、零依赖） |
| `app/main.py` | `Instrumentator(excluded_handlers=[...]).instrument(app).expose(...)` |
| `app/tasks/periodic_task.py` | `_on_success()` / `_on_failure()` 统一写心跳与连续失败计数 |
| `app/routers/__init__.py` | 注册 `health_router`（不带业务前缀） |
| `deploy/docker/Dockerfile.backend` | 装 curl；`HEALTHCHECK` 打 `/healthz` |
| `deploy/docker-compose.yml` | backend 健康检查改打 `/readyz` + `start_period` |
| `pyproject.toml` / `uv.lock` | `prometheus-client`、`prometheus-fastapi-instrumentator` |

---

# 阶段二：指标与告警补全

## 2.1 交付总表（14 项）

| # | 内容 | 类型 | 涉及文件 |
|---|---|---|---|
| 1 | 15 项自定义指标定义 | 修改 | `app/core/metrics.py` |
| 2 | 登录失败 / 限流埋点 | 修改 | `app/routers/user_router.py` |
| 3 | 刷新令牌失败分类 | 修改 | `app/core/auth.py` |
| 4 | 简历下载三态 | 修改 | `app/routers/candidate_router.py` |
| 5 | 简历上传计数 | 修改 | `app/service/candidate_ser.py` |
| 6 | 解析失败 + 耗时 | 修改 | `app/tasks/ocr_tasks.py` |
| 7 | 工作流节点统一埋点 | 修改 | `app/workflow/error_handler.py` |
| 8 | 外部调用透明代理 | 修改 | `app/core/http_client.py` |
| 9 | 指标采样任务 | **新增** | `app/tasks/metrics_sampler.py` |
| 10 | 采样间隔配置 | 修改 | `app/core/config.py`、`app/core/lifespan.py` |
| 11 | 告警规则 5 → 22 条 | 修改 | `deploy/prometheus/alerts.yml` |
| 12 | 抑制规则扩展 | 修改 | `deploy/alertmanager/alertmanager.yml` |
| 13 | Runbook ×12 | **新增** | `docs/runbook/*.md` |
| 14 | 回归测试 | **新增** | `tests/test_phase2_metrics.py` |

## 2.2 新增的文件

### `app/tasks/metrics_sampler.py`
固定间隔采样器，把「没有事件可埋点」的被动状态写进 Prometheus：
日志链路健康（队列 / 监听进程存活）+ 候选人状态分布。
单进程回退模式下**刻意跳过**日志采样（否则写了 0 会永久误报）。

### `docs/runbook/`（阶段二 12 份，现共 25 份单册 + README）

### `tests/test_phase2_metrics.py`
埋点回归（标签白名单、multiprocess_mode、try/else 坑的双向锁死等）。

## 2.3 修改的代码（逐文件）

| 文件 | 具体改动 |
|---|---|
| **`app/core/metrics.py`** | 3 → 15 项；所有 Gauge 显式指定 `multiprocess_mode` |
| **`app/routers/user_router.py`** | 认证失败按 detail 分类；两个维度限流分别计数 |
| **`app/core/auth.py`** | `refresh_access_token` 4 类失败各记一次 |
| **`app/routers/candidate_router.py`** | 下载成功 / 被拒 / 无简历三态 |
| **`app/service/candidate_ser.py`** | 上传成功计数 |
| **`app/tasks/ocr_tasks.py`** | 解析失败计数 + 耗时（`finally` 里 observe） |
| **`app/workflow/error_handler.py`** | `node_error_wrapper` 统一记节点耗时 / 失败 / 阶段 |
| **`app/core/http_client.py`** | `InstrumentedClient` 透明代理 + `_service_from_url()` |
| **`app/core/config.py`** | `METRICS_SAMPLE_INTERVAL_SECONDS` |
| **`app/core/lifespan.py`** | `MetricsSampler.init()/close()` |
| **`deploy/prometheus/alerts.yml`** | 5 → 22 条 / 6 group |
| **`deploy/alertmanager/alertmanager.yml`** | 抑制规则 2 → 4 条 |

---

# 阶段三：日志与看板

## 3.1 交付总表

| # | 内容 | 类型 | 涉及文件 |
|---|---|---|---|
| 1 | Loki 单二进制 + Ruler | **新增** | `deploy/loki/loki-config.yml` |
| 2 | Alloy 采集配置（River） | **新增** | `deploy/loki/alloy.alloy` |
| 3 | 日志告警 4 条 | **新增** | `deploy/loki/rules/simplejob.yaml` |
| 4 | Grafana 数据源 ×3 | **新增** | `deploy/grafana/provisioning/datasources/{prometheus,loki,tempo}.yml` |
| 5 | 看板装载 provider | **新增** | `deploy/grafana/provisioning/dashboards/default.yml` |
| 6 | 总览看板（13 面板，阶段五加到 15） | **新增** | `deploy/grafana/dashboards/simplejob-overview.json` |
| 7 | 编排启用 loki / alloy / grafana | 修改 | `deploy/docker-compose.monitoring.yml` |

## 3.2 关键内容

### 采集器是 Alloy，不是 Promtail

Promtail 已于 **2026-03-02 EOL**（官方要求迁移到 Alloy）。三条流水线：

```
*.log      → local.file_match → loki.source.file → loki.process → loki.write → Loki
audit.log  → 同上，用 stage.json 解 JSON Lines
OTLP       → otelcol.receiver.otlp(4317/4318) → otelcol.exporter.otlphttp → Tempo
```

正则抽取：`ts / level / logger / func / line / thread / request_id / trace_id / span_id / msg`。

> ⚠️ 日志格式一旦变动，Alloy 正则必须同步——由
> `test_alloy_regex_matches_real_log_lines` **从配置文件提取正则**去匹配真实日志样本，双向锁死。

### Loki 配置要点

```yaml
schema_config:
  configs:
    - { from: 2024-04-01, store: tsdb, schema: v13 }
limits_config:
  retention_period: 168h
  allow_structured_metadata: true   # Alloy 送结构化元数据必须开
ruler:
  storage: { type: local, local: { directory: /loki/rules } }
  alertmanager_url: http://alertmanager:9093
```

### 4 条日志告警

| 告警 | 级别 |
|---|---|
| `LogErrorSpike` | P1 |
| `ResumeFileMissingSpike` | P2 |
| `AuditLoginFailedSpike` | P1 |
| `MailPollErrorSpike` | P1 |

### 数据源
三个数据源**拆三个文件**（Grafana 按文件增删改）。Loki 配 `derivedFields`
把日志里的 `trace=...` 抽成跳 Tempo 的链接。

---

# 阶段四：链路追踪

## 4.1 交付总表

| # | 内容 | 类型 | 涉及文件 |
|---|---|---|---|
| 1 | Tempo 单二进制 | **新增** | `deploy/tempo/tempo-config.yml` |
| 2 | OTel 初始化 | **新增** | `app/core/tracing.py` |
| 3 | 采样/开关配置 | 修改 | `app/core/config.py` |
| 4 | lifespan 接入 | 修改 | `app/core/lifespan.py` |
| 5 | 日志注入 trace_id/span_id | 修改 | `app/core/logging_config.py` |
| 6 | OTel 依赖 | 修改 | `pyproject.toml` / `uv.lock` |
| 7 | 应用侧导出地址 | 修改 | `deploy/docker-compose.yml` |
| 8 | **LangGraph 节点级 span**（每节点一个，含错误事件） | 修改 | `app/workflow/error_handler.py` |
| 9 | **Alloy 尾部采样**（出错 / 慢请求保底） | 修改 | `deploy/loki/alloy.alloy` |
| 10 | 部署产物结构校验 | **新增** | `tests/test_monitoring_stack.py` |
| 11 | 节点链路回归测试 | **新增** | `tests/test_workflow_tracing.py`（5 条） |

## 4.2 关键内容

```python
def init_tracing(app, settings) -> bool:
    """只有 TRACE_ENABLED 且配了 endpoint 才真正导出；否则装 ALWAYS_OFF。"""
    sampler = ALWAYS_ON if settings.debug else ParentBased(TraceIdRatioBased(TRACE_SAMPLE_RATE))
    _provider.add_span_processor(BatchSpanProcessor(
        OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces")))
    FastAPIInstrumentor.instrument_app(app, tracer_provider=_provider)
```

> ⚠️ OTel Python SDK 的常量名是 `ALWAYS_ON` / `TraceIdRatioBased`，
> 不是其他语言 SDK 的 `AlwaysOnSampler` / `TraceIDRatioBased`。

### 日志格式变化

```text
改前： ... | req=%(request_id)s | %(message)s
改后： ... | req=%(request_id)s | trace=%(trace_id)s span=%(span_id)s | %(message)s
```

实现方式是**扩展既有的 `_RequestIdFilter`**（它本来就挂在所有写文件的 handler 上），
避免漏挂。

### 采集侧不单独起 otel-collector
Alloy 已内置 `otelcol.receiver.otlp` / `otelcol.exporter.otlphttp`，
一套组件同时管日志与链路。因此 `deploy/otel/*` **未创建**。

---

# 阶段五：合成监控与运营闭环

## 5.1 交付总表

| # | 内容 | 类型 | 涉及文件 |
|---|---|---|---|
| 1 | 合成探测脚本（外部视角拨测登录链路） | **新增** | `scripts/ci/synthetics.py` |
| 2 | 周期执行脚本 | **新增** | `deploy/scripts/synthetics-loop.sh` |
| 3 | compose `synthetics` 服务 | 修改 | `deploy/docker-compose.monitoring.yml` |
| 4 | 两条 P0 告警（含死人开关） | 修改 | `deploy/prometheus/alerts.yml` |
| 5 | Runbook 补全到 25 份 + README 索引 | 修改 | `docs/runbook/*.md` |
| 6 | 看板新增 2 个合成面板（13 → 15） | 修改 | `deploy/grafana/dashboards/simplejob-overview.json` |
| 7 | 回归测试 | **新增** | `tests/test_synthetics.py`（11 条） |

## 5.2 合成探测：三个指标

```text
simplejob_synthetic_probe_success{check}              # 1/0
simplejob_synthetic_probe_duration_seconds{check}
simplejob_synthetic_last_run_unixtime                 # 死开关心跳
```

5 个 check：`healthz` / `readyz` / `login` / `candidate_list` / `candidate_distribution`。

**取舍**：`4xx` 算「链路通」（业务正常拒绝），只有 5xx / 网络异常才算失败；
单个探测失败**不中断**后续检查项。

## 5.3 两条告警

| 告警 | 表达式 | 级别 |
|---|---|---|
| `SyntheticProbeFailing` | `simplejob_synthetic_probe_success == 0` for 5m | P0 |
| `MonitoringItselfDown` | `(time() - simplejob_synthetic_last_run_unixtime) > 600` for 10m | P0 |

死人开关原理：Pushgateway 保留最后一组值，循环死后时间戳「冻结」，
差值持续增长触发告警——**其他告警都依赖监控链路是通的，这条不依赖**。

## 5.4 Runbook 运营闭环

`docs/runbook/README.md` 新增：告警→Runbook 对照表、值班表模板、
分级响应时效、**月度演练清单**（含「故意停 synthetics 验证死人开关」必做项）、
演练记录模板。

## 5.5 ⬜ 未做

- **前端 Sentry**：需账号与 DSN，属独立决策。

---

# 跨阶段加固

> 不属于任一阶段，但直接影响「监控是否真的有效」。完整记录见
> [change2026-11-24.md](./change2026-11-24.md) 各「追加」章节。

## 6.1 采集收敛：三个 exporter 内嵌 Alloy

| 组件 | 处置 | 理由 |
|---|---|---|
| postgres / redis / blackbox exporter | **收进 Alloy**（`prometheus.exporter.*` + `prometheus.remote_write`） | 无状态抓取，省 3 个容器 |
| 应用 `/metrics` | 留在 Prometheus 抓 | 22 条告警直接吃它，挪走只多一跳 |
| `node-exporter` / `pushgateway` | 保留独立 | 前者需宿主机视角，后者语义特殊 |

代价：Alloy 成为这三个指标的采集单点（已登记风险表）；
Prometheus 需 `--web.remote-write-receiver`；交出去的 job 必须从 `scrape_configs` 删除。

PG 连接串放 `deploy/loki/secrets/postgres-dsn.txt`（`.gitignore`），
由 `local.file` 注入，不入库。

## 6.2 监控服务全部绑回环

Prometheus / Alertmanager / Loki 原本已是回环；**Grafana 原本在 `0.0.0.0`**，
而全站没有 TLS → 密码明文传输。现统一为 `${MONITORING_BIND:-127.0.0.1}`。

- 不在前端 nginx 上加 Basic Auth 代替（那个容器是唯一对外的，扩大攻击面）
- 真要外网访问 → 单独 Caddy + HTTPS，只反代 Grafana
- 回归测试断言四个端口都绑回环

## 6.3 其它影响监控有效性的修复

| 问题 | 涉及文件 |
|---|---|
| `P95LatencyHigh` 用不存在的 `route` 标签；桶上限 1s 导致阈值不可能触发 | `deploy/prometheus/alerts.yml`、`app/main.py` |
| 外部调用标签与规则不匹配；LLM 未埋点；4xx/5xx 记为成功 | `utils/ocr_service.py`、`app/service/dingtalk_ser.py`、`app/agents/llms.py`、`app/core/http_client.py` |
| `CandidateStuckProcessing` 匹配枚举中不存在的值 | `deploy/prometheus/alerts.yml` |
| 状态 Gauge 归零后残留旧值 | `app/core/metrics.py` |
| 抑制规则 `equal: [instance]` 跨 job 对不上 | `deploy/alertmanager/alertmanager.yml` |
| readiness 缓存时间点错、无单飞 | `app/routers/health_router.py` |
| 钉钉转发阻塞事件循环 / 吞掉业务错误码 | `deploy/dingtalk-webhook/server.py` |
| Alertmanager 无持久卷；多 worker 幽灵指标文件 | `deploy/docker-compose.monitoring.yml`、`gunicorn.conf.py` |
| 日志链路采样漏掉 uvicorn 单进程模式 | `app/core/logging_config.py`、`app/tasks/metrics_sampler.py` |
| 生产启动命令与文档设计不一致（uvicorn vs gunicorn） | `deploy/docker/Dockerfile.backend`、`deploy/.env*` |
| `alerts.yml` 头部引号导致整个文件 YAML 解析失败 | `deploy/prometheus/alerts.yml` |
| 子路由模块被 `import ... as` 别名覆盖，`sys.modules` 绕过写法污染 4 个测试 | `app/routers/__init__.py`（改为函数内 import） |
| 多 worker 下 Gauge 被互相覆盖 | 所有 Gauge 显式 `multiprocess_mode`（`app/core/metrics.py`） |

---

# 配套：脱离本项目的最小实验

**[mini-monitoring-lab/](../../mini-monitoring-lab/README.md)** —— 独立目录（与本仓库平级），可整体拷走单独运行，
用来把「指标 / 日志 / 链路 / 告警」串成一条线：

- `app/`：能产生指标、日志、链路的最小 FastAPI 应用（含 `/healthz` `/readyz` `/slow` `/boom` `/hooks/alerts`）；
- compose 用 **profiles** 分三阶段启用：默认（指标+告警）→ `--profile logs`（+Loki/Alloy）
  → `--profile logs --profile traces`（+Tempo）；
- 每一步都有可直接复制的命令与查询（PromQL / LogQL），最后做一次四条线联动的故障演练；
- 文末附「实验组件 ↔ SimpleJob 落点」对照表。

> 本项目自身的代码不要从实验里抄配置——版本与取舍不同（例如实验用 `TRACE_SAMPLE_RATE=1.0`
> 方便观察，生产默认走抽样 + 尾部采样）。
