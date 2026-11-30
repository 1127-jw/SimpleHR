# PostgresDown

> 级别：**P0** ｜ 通道：钉钉 + 电话 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`pg_up == 0`，持续 1 分钟
- 含义：exporter 连不上 PostgreSQL（进程挂了 / 端口不通 / 认证失败）
- 伴随信号：`SimpleJobReadyFailing`、`HighErrorRate5xx`（被抑制规则压住）

## 快速定位

```bash
cd deploy

# 1. 容器状态
docker compose ps postgres

# 2. 能否连通
docker compose exec -T postgres pg_isready -U "${DB_USERNAME}"

# 3. 资源与日志
docker stats postgres --no-stream
docker compose logs --tail=100 postgres

# 4. 磁盘（PG 常见的真正死因）
df -h
```

## 常见原因与处置

| 原因 | 判断依据 | 动作 |
|---|---|---|
| **磁盘写满** | `df -h` 100%；日志出现 `No space left on device` | 清盘/扩容；`docker compose restart postgres` |
| OOM 被杀 | `docker inspect` → `OOMKilled: true`；`dmesg` 有 kill 记录 | 加内存或调小 `shared_buffers` |
| 连接数打满 | `pg_stat_activity_count` 接近 max | 先看 [PostgresConnSaturation](./postgresconnsaturation.md) |
| WAL/归档堆积 | 数据目录暴涨 | 检查归档目标、`wal_keep_size` |
| 数据目录权限/损坏 | 日志里 `could not open file` / `PANIC` | **不要直接重启**，先评估备份恢复 |
| 正常重启中 | 发布窗口 | 等 30s 再判 |

## ⚠️ 不要做的事

- **不要一上来就 `restart`**：如果是磁盘满或数据损坏，重启只会让情况更糟。
- **不要删数据目录**。
- 有主从/流复制时，先确认是否需要 failover，别盲目重启主库。

## 恢复标准

- `pg_isready` 返回 `accepting connections`
- `pg_up` = 1
- `curl /readyz` = 200

## 数据恢复

仅当确认是**数据损坏**而非服务问题时使用：`scripts/backup.sh` 产出的备份。
恢复前务必留一份现场快照（`pg_dumpall` 或文件系统快照）。

## 升级

- 5 分钟未恢复 → 二级值班；15 分钟 → DBA/服务负责人；30 分钟 → 拉事故群
