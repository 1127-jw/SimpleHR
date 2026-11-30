# SimpleJobReadyFailing

> 级别：**P0** ｜ 通道：钉钉 + 电话 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`probe_success{job="blackbox", module="http_2xx", instance=~".*readyz.*"} == 0`，持续 2 分钟
- 含义：**外部拨测 `/readyz` 失败** —— 进程可能活着，但 PG/Redis 不可用
- 这是「外部视角」，比 `up` 更早发现依赖问题

## 快速定位

```bash
# 1. 直接看 readyz 的详细判定（关键：checks 字段会说是哪个依赖）
curl -s http://127.0.0.1:8000/readyz | python -m json.tool

# 2. 对比 liveness —— 如果 healthz 也是 503，那更严重
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/healthz

# 3. 依赖可用性
docker compose -f deploy/docker-compose.yml exec postgres pg_isready
docker compose -f deploy/docker-compose.yml exec redis redis-cli ping

# 4. 谁先出问题的：看 Alertmanager 有没有 PostgresDown / RedisDown
open http://<server>:9093
```

`readyz` 响应体直接给出答案：

```json
{"status": "degraded", "checks": {"postgres": "ok", "redis": "error: ConnectionError"}}
```

## 处置

| `checks` 内容 | 动作 |
|---|---|
| `redis: error` | 见 [redisdown.md](./redisdown.md) |
| `postgres: error` | 见 [postgresdown.md](./postgresdown.md) |
| 两个都 error | 先看基础设施（网络/磁盘/宿主资源），再看 PG/Redis |
| 全 ok 但 probe 仍 0 | 查 blackbox-exporter 与应用之间的网络/防火墙 |

## 关键认知

- **`readyz` 失败不应导致容器重启**。如果容器在反复重启，说明探针配错了
  （把 `/readyz` 当成了 liveness）—— 检查 Dockerfile 的 `HEALTHCHECK` 是否指向 `/healthz`。
- 结果有 **5 秒缓存**，所以恢复后最多 5s 才变 200，不要误判。

## 恢复标准

- `curl /readyz` 返回 200 且 `checks` 全为 `ok`
- `probe_success` = 1

## 升级

- 与 [simplejobdown.md](./simplejobdown.md) 相同
