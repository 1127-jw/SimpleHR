# RedisDown

> 级别：**P0** ｜ 通道：钉钉 + 电话 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`redis_up == 0`，持续 1 分钟
- 影响面：登录限流、Token 刷新会话、简历解析任务状态、后台巡检锁、结果缓存
- 注意：**应用不会自动重启**（readiness 只摘流量），但用户侧会立刻报错

## 快速定位

```bash
cd deploy
docker compose ps redis
docker compose exec -T redis redis-cli ping
docker stats redis --no-stream
docker compose logs --tail=100 redis
df -h                      # Redis 持久化/AOF 也会被磁盘卡死
```

## 常见原因与处置

| 原因 | 判断依据 | 动作 |
|---|---|---|
| OOM 被杀 | `OOMKilled: true`；日志无异常 | 加内存或设 `maxmemory` + `allkeys-lru` |
| 内存打满触发拒绝 | `maxmemory` 到达上限 | 调大 maxmemory 或清理大 key |
| AOF/RDB 写失败 | 日志 `Can't save in background` | 查磁盘空间与权限 |
| 配置错误 | 最近改过 `redis.conf`/命令行参数 | 回滚配置 |
| 网络 | 其他容器连不上 | 查 `internal` 网络与安全组 |

## 影响与取舍

Redis 挂掉期间：

- **限流失效** → 爆破风险上升（`LoginBruteForce` 告警被抑制，属预期）
- 简历解析任务状态丢失在 Redis 的部分 → 重启后需要重跑
- LangGraph checkpoint 在 **PostgreSQL**，不受影响

> **不要为了「恢复功能」而跳过持久化**：`appendonly no` 会丢数据。

## 恢复标准

- `redis-cli ping` = PONG
- `redis_up` = 1
- `curl /readyz` = 200

## 升级

- 5 分钟未恢复 → 二级值班；15 分钟 → 服务负责人
