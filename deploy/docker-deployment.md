# Docker 部署方案

> 适用：生产环境容器化部署。编排 `后端 + 前端 + PostgreSQL + Redis`。

---

## 一、架构

```
                    ┌────────────────────────────┐
   HTTPS  ────────▶ │  Nginx (前端静态 + API 反代) │
                    └─────────────┬──────────────┘
                                  │
              ┌───────────────────┼───────────────────┐
              ▼                   ▼                   ▼
      ┌──────────────┐    ┌──────────────┐    ┌──────────────┐
      │  frontend    │    │  backend     │    │  backend     │
      │  (Nginx)     │    │  (FastAPI)   │    │  (worker)    │
      └──────────────┘    └──────┬───────┘    └──────────────┘
                                 │
                    ┌────────────┼────────────┐
                    ▼            ▼            ▼
              ┌──────────┐ ┌──────────┐ ┌──────────┐
              │ Postgres │ │  Redis   │ │ 卷: upload│
              └──────────┘ └──────────┘ └──────────┘
```

| 服务 | 镜像 | 端口 |
|------|------|------|
| frontend | `docker/Dockerfile.frontend` | 80 / 443 |
| backend | `docker/Dockerfile.backend` | 8000（仅内网） |
| postgres | `postgres:16-alpine` | 5432（仅内网） |
| redis | `redis:7-alpine` | 6379（仅内网） |

---

## 二、文件

```
deploy/
├── docker-compose.yml            # 业务编排（PG / Redis / backend / frontend）
├── docker-compose.monitoring.yml # 监控栈（阶段一，合并启动）
├── docker/
│   ├── Dockerfile.backend
│   ├── Dockerfile.frontend
│   └── nginx.conf
├── prometheus/
│   ├── prometheus.yml            # 抓取配置
│   └── alerts.yml                # 告警规则（阶段一 5 条）
├── alertmanager/
│   ├── alertmanager.yml
│   └── templates/dingtalk.tmpl
├── blackbox/blackbox.yml         # 外部拨测模块
├── .env                          # cp .env.example .env 后填真实值（不入库）
├── .env.example                  # 变量模板（业务 + 监控告警）
└── scripts/init-db.sh
```

---

## 三、后端镜像 `docker/Dockerfile.backend`

```dockerfile
FROM python:3.13-slim

WORKDIR /app

# 安装 uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# 先复制依赖清单，利用缓存
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

# 复制源码
COPY app ./app
COPY utils ./utils
COPY alembic ./alembic
COPY alembic.ini gunicorn.conf.py init_data.py scripts/demo_seed.py ./

# 数据卷
VOLUME ["/app/upload", "/app/attachments", "/app/logs"]

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

# 健康检查用 curl（基础镜像不带）
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# 只判 liveness：/healthz 不查依赖，DB 抖动不该让容器被重启
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1

# 走 gunicorn（见 gunicorn.conf.py）：when_ready 会在 fork worker 之前
# bootstrap_logging()，建好共享队列 + 独立日志监听进程。
# ⚠️ GUNICORN_BIND 必须在 .env 里设成 0.0.0.0:8000（conf 默认 127.0.0.1），
#    否则容器外连不上；GUNICORN_WORKERS 保持 1（邮件机器人 IMAP 长连接约束）。
CMD ["uv", "run", "gunicorn", "app.main:app", "-c", "gunicorn.conf.py"]
```

> **为什么不用 `uvicorn ...` 直跑**：那样会退化成「单进程回退模式」，
> 日志监听器变成进程内线程、且没有跨进程共享队列——日志链路指标
> （`log_listener_alive` / `log_queue_size`）只能靠兼容逻辑兜住，
> 多 worker 场景更是完全不可用（`uvicorn --workers N` 用 spawn，
> `multiprocessing.Queue` 传不过去）。

---

## 四、前端镜像 `docker/Dockerfile.frontend`

```dockerfile
# 构建阶段
FROM node:24-alpine AS build
WORKDIR /app
COPY hr-frontend/package.json hr-frontend/package-lock.json* ./
RUN npm install
COPY hr-frontend/ ./
RUN npm run build

# 运行阶段
FROM nginx:1.27-alpine
COPY docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80 443
```

---

## 五、编排 `deploy/docker-compose.yml`

```yaml
services:
  postgres:
    image: postgres:16-alpine
    restart: unless-stopped
    environment:
      POSTGRES_USER: ${DB_USERNAME}
      POSTGRES_PASSWORD: ${DB_PASSWORD}
      POSTGRES_DB: ${DB_NAME}
    volumes:
      - pg_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${DB_USERNAME}"]
      interval: 10s
      timeout: 5s
      retries: 5
    networks: [internal]

  redis:
    image: redis:7-alpine
    restart: unless-stopped
    volumes:
      - redis_data:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 10s
      timeout: 3s
      retries: 5
    networks: [internal]

  backend:
    build:
      context: ..
      dockerfile: deploy/docker/Dockerfile.backend
    restart: unless-stopped
    env_file: .env
    depends_on:
      postgres: { condition: service_healthy }
      redis: { condition: service_healthy }
    volumes:
      - ../upload:/app/upload
      - ../attachments:/app/attachments
      - ../logs:/app/logs
    healthcheck:
      # 用 readyz：依赖不可用时标 unhealthy，但不触发重启（liveness 才重启）
      test: ["CMD-SHELL", "curl -fsS http://127.0.0.1:8000/readyz || exit 1"]
      interval: 15s
      timeout: 3s
      retries: 3
      start_period: 40s      # 邮件机器人 IMAP 连接较慢
    networks: [internal]

  frontend:
    build:
      context: ..
      dockerfile: deploy/docker/Dockerfile.frontend
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
    depends_on:
      - backend
    networks: [internal]

volumes:
  pg_data:
  redis_data:

networks:
  internal:
    driver: bridge
```

---

## 六、监控栈（阶段一：最小可用）

> 详细方案见 [docs/monitoring-alerting-healthcheck.md](../docs/monitoring-alerting-healthcheck.md) §12.2。
>
> 目标：**服务或依赖挂了，1 分钟内通知到人，且容器行为正确。**

### 6.1 组成

编排文件：`deploy/docker-compose.monitoring.yml`（与主编排**合并启动**，共享 `internal` 网络）。

| 服务 | 镜像 | 端口 | 作用 |
|---|---|---|---|
| `prometheus` | `prom/prometheus:v2.54.0` | 9090 | **存储 + 告警规则求值**；同时开启 `--web.remote-write-receiver` 接收 Alloy 推来的指标 |
| `alertmanager` | `prom/alertmanager:v0.27.0` | 9093 | 分组 / 抑制 / 路由 / 通知 |
| `dingtalk-webhook` | 自建（`Dockerfile.dingtalk-webhook`） | 8060（内网） | 把标准 webhook 渲染成钉钉机器人消息并调钉钉 OpenAPI |
| `node-exporter` | `prom/node-exporter:v1.8.2` | 9100 | CPU / 内存 / 磁盘（需宿主机视角，保留独立容器） |
| `pushgateway` | `prom/pushgateway:v1.9.0` | 9091 | 短死任务（阶段五合成监控用） |
| `loki` | `grafana/loki:3.2.0` | 3100 | 日志存储 + Ruler 日志告警 |
| `alloy` | `grafana/alloy:v1.11.0` | 4317/4318（内网） | **日志 → Loki；OTLP 链路 → Tempo；内嵌 postgres/redis/blackbox exporter → remote_write 回 Prometheus** |
| `grafana` | `grafana/grafana:11.2.0` | 3000 | 看板 + 日志检索 |
| `tempo` | `grafana/tempo:2.6.0` | 3200 | 链路存储 |
| `synthetics` | 复用 `simplejob-app:latest` | —（只推 Pushgateway） | 阶段五：每 5 分钟从外部视角拨测核心链路，结果推 Pushgateway |

阶段三/四的服务**已在编排里启用**（不再是注释预留）。

> ⚠️ **采集器用 Alloy，不要用 Promtail**——Promtail 已于 **2026-03-02 EOL**。
> 配置是 River 语法（`deploy/loki/alloy.alloy`），不是 YAML。详见 §6.4.1 之后的说明与
> [监控方案 §3](../docs/monitoring-alerting-healthcheck.md)。

### 6.2 启动

```bash
cd deploy

# 0) 生成 PG 连接串给 Alloy 用（含口令，文件已在 .gitignore 里）
mkdir -p loki/secrets
printf '%s' "postgresql://${DB_USERNAME}:${DB_PASSWORD}@postgres:5432/${DB_NAME}?sslmode=disable" \
  > loki/secrets/postgres-dsn.txt

# 1) 启动业务 + 监控栈
docker compose -f docker-compose.yml -f docker-compose.monitoring.yml up -d

# 2) 确认抓取目标全部 UP（默认只能本机访问，见 6.3 的端口策略）
curl http://127.0.0.1:9090/targets
```

> `loki/secrets/postgres-dsn.txt` **不入库**（`.gitignore` 已包含）。
> 它由 `local.file` 组件读进 Alloy，`prometheus.exporter.postgres` 用它连库——
> 这样配置仓库里不会出现明文口令。
>
> 若 `DB_PASSWORD` 含 `@ : /` 等特殊字符，需要先做 URL 编码
> （参考 Alloy 文档 `encoding.url_encode`），否则 DSN 会被截断。

### 6.3 端口暴露策略（重要）

**Prometheus / Alertmanager 默认只绑定回环地址，不对公网开放。**

| 服务 | 默认绑定 | 说明 |
|------|----------|------|
| Prometheus | `127.0.0.1:9090` | 指标含 QPS / 错误率 / DB 连接数 / 候选人分布，不应公网可读 |
| Alertmanager | `127.0.0.1:9093` | `/api/v2/silences` 可创建静默规则**压制全部告警**，裸暴露等于把关停告警的按钮挂公网 |
| Loki | `127.0.0.1:3100` | `auth_enabled: false`，无鉴权；排障走 SSH 隧道，Grafana 走内网访问 |
| **Grafana** | **`127.0.0.1:3000`** | 能看全部看板 + Loki 日志面板（含 request_id、用户操作、业务内容）；且前端**全站没配 TLS**，对外暴露等于明文传密码。默认只绑回环 |
| 应用 / 前端 | `0.0.0.0:80/443` | 唯一对外提供服务的容器 |

> 通过 `${MONITORING_BIND:-127.0.0.1}` 统一控制 Prometheus / Alertmanager / Loki / Grafana
> 的绑定地址：设成 `0.0.0.0` 才会对外，且**必须**先做认证（Prometheus/Alertmanager 用
> `web-config.yml` 的 Basic Auth；Grafana 靠账号体系）。

### 6.3.1 为什么不给监控套 Nginx / Basic Auth

`deploy/docker/nginx.conf` 只发 SPA 和 `/api/` 反代，**不代理任何监控服务**。
刻意如此：那个容器是**唯一对外**的，把监控流量也引进去只会扩大它的攻击面。

如果将来确实需要「外网安全访问监控」，正确做法是**单独加一个 Caddy 容器**
（自动 HTTPS）反代 Grafana，并：

1. 上 HTTPS（否则 Basic Auth 只是 base64，等于明文）；
2. 加 `auth_basic` 或接入 OAuth / LDAP；
3. 只反代 Grafana，**不要**反代 Prometheus / Alertmanager / Loki。

> ⚠️ 不要图省事在前端 nginx 上加个 Basic Auth 就对外开放——那仍是明文 HTTP，
> 而且把监控入口和面向公网的前端绑在了一起。

需要从外部访问时，**二选一**：

**方式 A：SSH 隧道（推荐）**

```bash
ssh -L 9090:127.0.0.1:9090 -L 9093:127.0.0.1:9093 user@server
# 然后本地浏览器打开 http://127.0.0.1:9090/targets
```

**方式 B：对外暴露 + Basic Auth**

1. 生成 bcrypt 哈希（任选其一）：

   ```bash
   # apache2-utils
   htpasswd -bnBC 10 "" '你的密码' | tr -d ':\n'
   # 或用容器，无需装工具
   docker run --rm httpd:2-alpine htpasswd -nbB admin '你的密码'
   ```

2. 复制模板并填入哈希：

   ```bash
   cp prometheus/web-config.yml.example prometheus/web-config.yml
   cp alertmanager/web-config.yml.example alertmanager/web-config.yml
   vim prometheus/web-config.yml alertmanager/web-config.yml
   ```

3. 在 `docker-compose.monitoring.yml` 中开启认证（把对应行注释去掉）：

   ```yaml
   # prometheus.command 追加：
     - --web.config.file=/etc/prometheus/web-config.yml
   # prometheus.volumes 追加：
     - ./prometheus/web-config.yml:/etc/prometheus/web-config.yml:ro
   # alertmanager 同理
   ```

4. `.env` 里设置 `MONITORING_BIND=0.0.0.0`

> ⚠️ **不要在没有 Basic Auth 的情况下设置 `MONITORING_BIND=0.0.0.0`。**
>
> 补充：`--web.enable-lifecycle` 允许未认证的 `POST /-/reload`；
> 绑定回环后仅本机可调用，若将来对外暴露请一并评估是否需要移除该开关
> （或改用 `docker compose exec prometheus kill -HUP 1`）。

### 6.4 需要新增的环境变量（`deploy/.env`）

```dotenv
# 钉钉机器人（自建转发服务 deploy/dingtalk-webhook/server.py 使用）
DINGTALK_TOKEN=xxxxxxxx
# 机器人安全设置选「加签」时才需要；选「自定义关键词」留空即可
DINGTALK_SECRET=

# 邮件通道（P1/P2 用；P0 走钉钉）
SMTP_HOST=smtp.example.com
SMTP_PORT=465
SMTP_FROM=alert@example.com
SMTP_USER=alert@example.com
SMTP_PASSWORD=xxxx
ALERT_EMAIL=ops@example.com

# 监控端口绑定：默认 127.0.0.1（只绑回环，不对公网开放）
# 仅在配置了 Basic Auth（见 §6.3 方式 B）后才改成 0.0.0.0
MONITORING_BIND=127.0.0.1

# Grafana（阶段三）：必须设置，否则 Grafana 拒绝启动
GF_SECURITY_ADMIN_PASSWORD=please-change-me
GF_USERS_ALLOW_SIGN_UP=false

# 链路追踪（阶段四）：应用把 span 发给 Alloy 的 OTLP/HTTP 端口
TRACE_ENABLED=true
OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4318
# 无上游时的采样率；DEBUG=True 时自动全量
TRACE_SAMPLE_RATE=0.1

# 合成监控（阶段五）
SYNTHETICS_BASE_URL=http://backend:8000   # 被拨测的入口
SMOKE_SEED_EMAIL=boss@qq.com             # 登录用账号（同 smoke.py）
SMOKE_SEED_PASSWORD=111111
SYNTHETICS_INTERVAL_SECONDS=300
```

> **Alertmanager 侧不要再写 `message:`** —— `webhook_configs` 没有这个字段，
> 写了会让 Alertmanager 启动失败（`field message not found`）。
> 消息渲染在转发服务里完成。
>
> SMTP 相关变量在 Alertmanager 配置里写成 `${SMTP_HOST}` 形式，要求
> **Alertmanager ≥ 0.24**（当前 v0.27，支持配置内环境变量展开）。

### 6.5 阶段一最小告警集（5 条）

| 告警 | 表达式 | 级别 |
|---|---|---|
| `SimpleJobDown` | `up{job="simplejob"} == 0` | P0 |
| `SimpleJobReadyFailing` | `probe_success{...instance=~".*readyz.*"} == 0` | P0 |
| `PostgresDown` | `pg_up == 0` | P0 |
| `RedisDown` | `redis_up == 0` | P0 |
| `HighErrorRate5xx` | 5xx 比例 > 1%，持续 5m | P0 |

已含**抑制规则**：`SimpleJobDown` / `PostgresDown` 会压掉同一实例的
`SimpleJobReadyFailing` / `HighErrorRate5xx`，避免一次故障 5 条齐响。

### 6.5.1 阶段二：告警补全到 22 条（6 个 group）

| group | 条数 | 内容 |
|---|---|---|
| `simplejob-availability` | 5 ⭐ | SimpleJobDown、ReadyFailing、PostgresDown、RedisDown、HighErrorRate5xx |
| `simplejob-performance` | 3 | P95LatencyHigh、HighErrorRate4xx、PostgresConnSaturation |
| `simplejob-security` | 3 | LoginBruteForce、ResumeDownloadAnomaly、TokenRefreshFailureSpike |
| `simplejob-external` | 2 | AiOcrFailureRate、DingTalkApiFailureRate |
| `simplejob-background` | 4 | BgTaskNotRunning、BgTaskFailing、LogListenerDead、LogQueueBacklog |
| `simplejob-resources` | 5 | DiskUsageHigh、CertExpiringSoon、DebugModeInProduction、CandidateStuckProcessing、WorkflowNodeFailures |

抑制规则同步扩展（`PostgresDown` 也压 `PostgresConnSaturation`；`RedisDown` 压 `LoginBruteForce`）。

每条 P0/P1 告警在 `annotations.runbook` 指向了 `docs/runbook/*.md`
（现象 / 定位命令 / 处置表 / 恢复标准 / 升级路径）。

### 6.6 验收

- [ ] `curl http://127.0.0.1:9090/targets` 中 `simplejob` / `postgres` / `redis` / `node` / `blackbox` 全部 **UP**
- [ ] 从**外网/另一台机器**访问 `http://<IP>:9090` / `:9093` / `:3100` / `:3000` **全都不通**
      （四个监控服务默认都绑回环；这是刻意的，别当成故障）
- [ ] SSH 隧道（`-L 3000:127.0.0.1:3000`）能打开 Grafana 并登录
- [ ] 停 Redis：`curl http://127.0.0.1:8000/readyz` 返回 503，且 `docker compose ps` 中 backend **没有重启**
- [ ] 停 PG：1 分钟内钉钉收到 `PostgresDown`
- [ ] `curl http://127.0.0.1:8000/metrics` 能看到 `http_requests_total` 与 `simplejob_bg_task_last_run_seconds`
- [ ] `curl -s http://127.0.0.1:8000/metrics | grep simplejob_` 至少包含登录、简历下载、外部调用、日志链路指标（未触发过的指标是懒创建的，先制造一次事件）
- [ ] `curl http://127.0.0.1:9090/api/v1/rules` 能列出 22 条规则，且 `state` 正常

**阶段三 / 四追加**

- [ ] `docker compose ps` 里 `loki` / `alloy` / `grafana` / `tempo` 均 `Up`
- [ ] `curl 'http://127.0.0.1:3100/ready'` 返回 `ready`（Loki）
- [ ] Grafana 能打开，左侧数据源有 Prometheus / Loki / Tempo 三个
- [ ] SimpleJob 总览看板自动出现（ provisioning 目录生效）
- [ ] 发几个请求后，在 Grafana Explore 用 `{job="simplejob"}` 查到日志；
      且日志里带 `req=... trace=... span=...`
- [ ] 按某个 `request_id` 过滤能串起同一次请求的全部日志
- [ ] 点日志里的 TraceID 链接能跳到 Tempo（说明 `derivedFields` 配对了）
- [ ] Tempo 里能看到刚才那次请求的 FastAPI span

**阶段五（合成监控）**

- [ ] `docker compose ps` 里 `synthetics` 为 `Up`，日志出现「✅ 合成探测全部通过」
- [ ] `curl -s http://127.0.0.1:9090/api/v1/query?query=simplejob_synthetic_probe_success`
      返回 5 个 check（healthz / readyz / login / candidate_list / candidate_distribution），值都是 1
- [ ] `simplejob_synthetic_last_run_unixtime` 随时间增长
- [ ] **人工演练**：`docker compose stop synthetics` 等 10 分钟 → 钉钉收到 `MonitoringItselfDown`
- [ ] 故意打一条含「ERROR」的日志，观察 `LogErrorSpike` 的触发条件（阈值 50 条/10 分钟）

> 需要从别的机器看监控时用 SSH 隧道：
> `ssh -L 9090:127.0.0.1:9090 -L 9093:127.0.0.1:9093 -L 3000:127.0.0.1:3000 user@server`

### 6.7 注意事项

1. **探针与 metrics 不计入业务指标**：`Instrumentator(excluded_handlers=[...])` 已排除
   `/metrics` `/healthz` `/readyz` `/startupz`，否则探针流量会稀释真实 QPS。
2. **端口暴露**：Prometheus / Alertmanager **默认只绑回环**（`127.0.0.1`），
   不对公网开放。确需对外时**必须**同时配置 Basic Auth
   （见 §6.3 方式 B），否则监控指标泄露 + 告警可被一键静默。
3. **生产务必 `DEBUG=False`**：调度模式按 `DEBUG` 推导，误开会让巡检变成
   每 15 秒一轮（有 `DebugModeInProduction` 指标兜底）。
4. **钉钉适配器**：Alertmanager 不能直接发钉钉，必须经过一层适配器；
   若要 P0/P1 分群到不同群，起两个适配器实例各配一个 token。

---

## 七、部署步骤

```bash
# 1. 准备环境变量（模板已含业务 + 监控全部变量）
cd deploy
cp .env.example .env
# 编辑 deploy/.env，填写：
#   进程：GUNICORN_BIND=0.0.0.0:8000（容器内必须 0.0.0.0！）
#         GUNICORN_WORKERS=1（保持 1，邮件机器人 IMAP 长连接约束）
#   业务：DB_* / REDIS_* / ACCESS_SECRET / REFRESH_SECRET / MAIL_* /
#         DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET / DASHSCOPE_API_KEY /
#         PADDLE_OCR_ACCESS_TOKEN / BACKEND_BASE_URL / FRONTEND_BASE_URL
#   监控（启用监控栈时）：DINGTALK_TOKEN / SMTP_* / ALERT_EMAIL（见 §六.3）

# 2. 构建并启动（backend 走 gunicorn，见 Dockerfile.backend）
docker compose up -d --build

# 3. 初始化数据库（首次）
docker compose exec backend uv run alembic upgrade head
docker compose exec backend uv run python init_data.py
docker compose exec backend uv run python -m scripts.demo_seed   # 可选演示数据

# 4. 查看状态
docker compose ps
docker compose logs -f backend

# 5. 验证 API 反代（关键：不能返回 index.html）
curl -s -o /dev/null -w '%{http_code} %{content_type}\n' http://<服务器IP>/api/user/me
# 期望：401 + application/json，而不是 200 text/html
# 探针端点应只在内网可达：
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/readyz   # 本机执行

# 6. 启用监控栈（阶段一，见 §六）
docker compose -f docker-compose.yml -f docker-compose.monitoring.yml up -d
docker compose -f docker-compose.yml -f docker-compose.monitoring.yml ps
# 浏览器打开 http://127.0.0.1:9090/targets 确认抓取目标全部 UP
# （监控端口默认绑回环；从别的机器看用 SSH 隧道，见 §6.3）
```

---

## 七点五、API 反代说明

### request_id 由 Nginx 生成（A1 方案）

`X-Request-ID` 由 **Nginx** 用内置变量 `$request_id` 生成并注入，后端只透传：

```nginx
# deploy/docker/nginx.conf
log_format with_rid
    '$remote_addr - [$time_local] "$request" '
    'status=$status bytes=$body_bytes_sent '
    'rt=$request_time urt="$upstream_response_time" '
    'rid=$request_id';

server {
    access_log /dev/stdout with_rid;

    location /api/ {
        proxy_pass http://backend:8000;
        ...
        proxy_set_header X-Request-ID $request_id;   # 强制用 Nginx 的 ID
    }
}
```

**为什么放在 Nginx**

| 收益 | 说明 |
|---|---|
| 边缘就确定 ID | 后端只读不生成，少一层逻辑 |
| **两层日志可关联** | `rid=$request_id` 进 Nginx access log；同一 ID 出现在后端 `logs/*.log` 的 `req=` 字段里。Nginx 返回 502/504 时能直接定位到后端的对应请求 |
| 防伪造 | 客户端传入的 `X-Request-ID` 被无条件覆盖 |

**后端仍保留中间件作为兜底**——直连后端（本地开发、容器内探针、其它网关）时
由 `request_id_middleware.py` 自己生成，两条路径都成立。

> 如果将来需要「上游服务透传的 ID 优先」，改用 `map`：
>
> ```nginx
> map $http_x_request_id $request_id_out {
>     ""      $request_id;
>     default $http_x_request_id;
> }
> ```

### 约定：业务路由统一 `/api` 前缀

后端**所有业务路由都挂在 `/api` 下**，前缀在唯一一处定义：

```python
# app/routers/__init__.py
API_PREFIX = "/api"
...
app.include_router(business_router, prefix=API_PREFIX)
```

因此 Nginx 只需一条规则：

```nginx
location /api/ {
    proxy_pass http://backend:8000;   # 原样透传 /api/...
    proxy_set_header Host $host;
    ...
}
```

前端：`VITE_API_BASE_URL=/api`（生产）/ `http://127.0.0.1:8000/api`（开发）。

### 例外：探针与指标**刻意不带前缀**

| 端点 | 路径 | 访问方式 |
|---|---|---|
| liveness | `/healthz` | 容器 healthcheck 直连 backend |
| startup | `/startupz` | kubelet / 编排探针 |
| readiness | `/readyz` | blackbox-exporter 内网抓取 |
| 指标 | `/metrics` | Prometheus 内网抓取 |

它们走内网直连 `backend:8000`，**不经过 Nginx，也不对外暴露**。
所以 Nginx 里没有、也不需要 `/healthz` 之类的 location。

### 新增后端路由时

什么都不用做——只要在 `setup_routers()` 里注册，`/api` 前缀自动生效，
Nginx 也不用改。这也是本次重构的最大收益。

自查命令：

```bash
curl -s -o /dev/null -w '%{http_code} %{content_type}\n' http://<服务器IP>/api/user/me
# 期望 401 + application/json；若是 200 + text/html 说明被 SPA 兜住了
```

### ⚠️ 迁移注意：钉钉 OAuth 回调地址

业务路由加前缀后，回调地址从 `/user/dingtalk/callback` 变成
`/api/user/dingtalk/callback`（`user_router.py` 里已同步）。
**必须在钉钉开放平台的应用配置里同步更新「授权回调 URL」**，否则扫码授权后 404。

---

## 八、HTTPS（Caddy 自动证书）

可选：把 `frontend` 换成 Caddy 自动申请证书。

```yaml
  frontend:
    image: caddy:2-alpine
    ports: ["80:80", "443:443"]
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile
      - caddy_data:/data
```

`Caddyfile`：
```
your-domain.com {
    reverse_proxy backend:8000
    root * /usr/share/nginx/html
    file_server
}
```

---

## 九、数据持久化

| 卷 | 内容 |
|----|------|
| `pg_data` | PostgreSQL 数据 |
| `redis_data` | Redis 数据 |
| `../upload` | 简历文件 |
| `../attachments` | 邮件附件 |
| `../logs` | 日志 |

---

## 十、升级流程

```bash
cd deploy
docker compose pull
docker compose up -d --build
docker compose exec backend uv run alembic upgrade head
docker compose exec backend uv run python init_data.py
```

---

## 十一、注意事项

1. **邮件机器人约束**：`MailManager` 在 lifespan 启动，**backend 不要多副本**（单 worker）。
2. **外部服务**：LLM / OCR / 钉钉 / 邮箱 需提前就绪。
3. **域名**：钉钉 OAuth 回调需公网 HTTPS。
4. **资源**：建议 ≥ 2C4G，Postgres 独立磁盘。
