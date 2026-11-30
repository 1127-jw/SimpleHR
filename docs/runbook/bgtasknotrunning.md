# BgTaskNotRunning

> 级别：**P1** ｜ 通道：钉钉 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`(time() - simplejob_bg_task_last_run_seconds) > simplejob_bg_task_expected_interval_seconds * 3`
  持续 10 分钟
- 含义：某个后台任务**超过 3 个周期没有成功执行**
- 关键：阈值跟调度配置联动，**不是固定值**（生产巡检的期望间隔是 8 小时）

## 涉及的任务

| job 标签 | 周期 |
|---|---|
| `TimeoutSweepManager:邮件回复超时巡检` | 生产按每日时刻，最大间隔 8h |
| `MailSubmissionSweepManager:待确认投递巡检` | 同上 |
| `MailPollTimer:邮件轮询` | 15 秒 |
| `MetricsSampler:指标采样` | 60 秒 |

## 快速定位

```bash
# 1. 进程还活着吗？
docker compose ps backend

# 2. 应用日志里这个任务的最后痕迹
docker compose logs --tail=500 backend | grep "邮件回复超时巡检"

# 3. 是不是整个应用挂了？（那样会先触发 SimpleJobDown）
curl -s http://127.0.0.1:8000/healthz

# 4. 连续失败次数（心跳指标）
curl -s http://127.0.0.1:8000/metrics | grep simplejob_bg_task_consecutive_failures
```

## 常见原因与处置

| 原因 | 判断 | 动作 |
|---|---|---|
| 循环卡死（await 无超时） | 进程在、指标停 | 重启 backend；给该处加超时 |
| 事件循环被阻塞 | 其他请求也变慢 | 查 CPU/同步阻塞调用 |
| 机器时间跳变 | `time()` 与实际不符 | 校时（NTP） |
| 周期配置被改大 | `expected_interval` 变大了 | 确认是否符合预期 |
| 任务从未启动（`MAIL_BOT_ENABLED=false`） | 初始化日志有「跳过」 | 打开开关 |

## 与 BgTaskFailing 的区别

- `BgTaskNotRunning`：**没跑成**（循环停了 / 卡死了）
- `BgTaskFailing`：**跑了但失败**（重试耗尽）

两个都可能有，先看哪个先触发。

## 恢复标准

- 指标 `simplejob_bg_task_last_run_seconds` 在 1 个周期内更新
- 告警 resolved

## 升级

- 30 分钟未恢复 → 服务负责人
