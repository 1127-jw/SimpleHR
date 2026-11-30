# DiskUsageHigh

> 级别：**P2** ｜ 通道：钉钉（静默时段）｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`(1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}) > 0.85`
  持续 10 分钟
- 含义：根分区使用率超过 85%

## 风险

磁盘写满会导致**连锁故障**，而且往往很难定位：

- PostgreSQL 写 WAL 失败 → 数据库不可用
- Redis 持久化失败
- 日志写入失败 / 邮件附件保存失败
- 应用临时文件写入失败 → 500

## 快速定位

```bash
df -h
du -sh /var/lib/postgresql/data /var/lib/docker /tmp 2>/dev/null | sort -h
du -sh deploy/../logs/* | sort -h | tail -20      # 本项目日志目录
docker system df                                    # Docker 镜像/卷占用
```

常见大户：

| 来源 | 处理 |
|---|---|
| PostgreSQL WAL / 数据 | 归档策略、扩容，不要直接删 |
| `logs/*.log.*` 轮转残留 | 清理过期轮转文件（保留策略见 logging_system.md） |
| Docker 镜像/构建缓存 | `docker image prune` / `builder prune` |
| 上传的简历 `upload/`、`attachments/` | 归档到对象存储 |
| core dump / `/tmp` | 按需清理 |

## 处置顺序

1. **先清确定的垃圾**（Docker 悬空镜像、过期日志轮转）
2. 再看是否为业务数据自然增长 → 扩容
3. **不要**为了腾空间去删 PG 数据文件或 Redis RDB/AOF

## 预防

- 加一条更早的告警（如 75%，P3），给自己留出处置时间
- 日志轮转 + 定期清理脚本（`scripts/backup.sh` 同类思路）

## 恢复标准

- 使用率降到 85% 以下并稳定

## 升级

- 达到 95% 仍未下降 → P1 处理（随时可能雪崩）
