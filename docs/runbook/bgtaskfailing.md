# BgTaskFailing

> 级别：**P1** ｜ 通道：钉钉 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`simplejob_bg_task_consecutive_failures >= 3`，持续 15 分钟
- 含义：某个后台任务**连续 3 次「执行失败」**（每次都已用尽重试）
- 同时会打一条 `[bg_task_alert]...` 的 ERROR 日志

## 一次「执行失败」的定义

```text
一次调度执行 = 首次尝试 + 最多 3 次重试（BACKGROUND_TASK_RETRY_TIMES）
  ├─ 任一次成功 → 本次执行成功
  └─ 全部失败   → 记为一次「执行失败」，计数 +1
                    └─ 连续 3 次执行失败（容忍 2 次）→ 告警
```

## 快速定位

```bash
# 1. 日志里的告警关键字（阶段三 Loki 就绪后也可检索）
docker compose logs --tail=1000 backend | grep "[bg_task_alert]"

# 2. 重试过程的上下文（同一任务名）
docker compose logs --tail=1000 backend | grep -A3 "第 .* 次执行失败"
```

典型根因：

| 任务 | 常见失败原因 |
|---|---|
| 邮件回复超时巡检 | DB 连接失败、LangGraph resume 报错、Redis 锁异常 |
| 待确认投递巡检 | DB 连接失败 |
| 邮件轮询 | IMAP 掉线（会自动重连）、网络抖动 |
| 指标采样 | DB 查询失败（候选人状态分布） |

## 处置

1. **先看是不是依赖问题**（PG/Redis 是否同时在告警）——如果是，修依赖即可
2. 单任务自身失败 → 看具体异常栈
3. 连续失败但应用对外正常 → 可以观察，但**必须有人跟进**，别静默

## 恢复标准

- `simplejob_bg_task_consecutive_failures` 归零
- 告警 resolved

## 升级

- 30 分钟未恢复 → 服务负责人；若涉及面试邮件处理延迟，立即升级
