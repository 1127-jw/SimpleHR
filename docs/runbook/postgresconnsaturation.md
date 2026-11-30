# PostgresConnSaturation

> 级别：**P1** ｜ 通道：钉钉 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`sum(pg_stat_activity_count) / sum(pg_settings_max_connections) > 0.8`，持续 10 分钟
- 含义：PostgreSQL 连接数超过上限的 80%

## 风险

打满后新连接被拒 → 应用 500。本项目应用侧连接池上限是
`pool_size=10 + max_overflow=20 = 30`（见 `app/core/db.py`），
再叠加 exporter / 巡检脚本，所以这个水位需要盯住。

## 快速定位

```sql
-- 谁占着连接？
SELECT datname, usename, state, count(*)
FROM pg_stat_activity GROUP BY 1,2,3 ORDER BY 4 DESC;

-- 谁在等锁？
SELECT pid, wait_event_type, wait_event, query
FROM pg_stat_activity WHERE wait_event IS NOT NULL;
```

常见原因：

| 原因 | 判断 |
|---|---|
| 慢查询占着连接不放 | `pg_stat_activity` 里大量 `active` 且 `query_start` 很老 |
| 连接泄漏（没关 session） | 连接数随时间单调上涨 |
| 突发流量 | 有明确的业务高峰 |
| 连接池配置过大 | 应用侧 `max_overflow` 调小即可 |

## 处置

1. 终止长事务（谨慎）：`SELECT pg_terminate_backend(<pid>)`
2. 应用侧：降低 `max_overflow` 或加连接获取超时
3. 有慢查询 → 优化索引，而不是单纯加连接数
4. **不要直接重启 PG**：可能让正在提交的事务中断

## 恢复标准

- 使用率回到 80% 以下
- `/readyz` 保持 200

## 升级

- 达到 95% → 按 P0 处理（随时会雪崩）
