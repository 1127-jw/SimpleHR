# LogListenerDead

> 级别：**P1** ｜ 通道：钉钉 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`simplejob_log_listener_alive == 0`，持续 2 分钟
- 含义：**日志监听器死了**（gunicorn 下是独立进程；uvicorn / 单进程回退下是进程内线程）

## 为什么这条告警很重要

这是最隐蔽的故障：应用照常打日志、请求正常返回，**但日志文件不再增长**。
排障时还会误以为「这段时间没有请求」。

```text
worker → QueueHandler → 队列 → [监听进程] → 落盘
                                     ↑
                                  这里死了
```

## 快速定位

```bash
# 1. 进程还在吗？
ps -ef | grep simplejob-logger

# 2. 文件还在长吗？（间隔 30s 看两次）
ls -l logs/workflow.log
sleep 30 && ls -l logs/workflow.log

# 3. 队列积压多少？
curl -s http://127.0.0.1:8000/metrics | grep simplejob_log_queue_size

# 4. 容器内看（Docker）
docker compose exec backend ps -ef | grep logger
```

## 处置

| 情况 | 动作 |
|---|---|
| 进程不存在 | `docker compose restart backend`；本地起 gunicorn 会重新 `bootstrap_logging()` |
| 进程在但不写盘 | 大概率是磁盘满/权限 → `df -h`、检查 `logs/` 权限 |
| 队列持续增长 | 立即处理，否则队列占满内存 |

> **两种部署模式都受监控**：判断逻辑在
> `app/core/logging_config.py::log_listener_is_alive()`，分别识别
> 「独立监听进程」与「`QueueListener` 线程」。
> 早期版本只看 `_SHARED_QUEUE`，uvicorn 形态下这两条告警永不触发——已修复。
>
> 排查时先确认当前是哪种模式：
> `docker compose logs backend | head` 看是否有 gunicorn 的 boot 日志；
> 或直接 `curl -s http://127.0.0.1:8000/metrics | grep simplejob_log_queue_size`
> （有值即说明采样在工作）。

## 恢复标准

- `ps` 能看到监听进程
- `simplejob_log_listener_alive` = 1
- 日志文件大小恢复增长

## 升级

- 15 分钟未恢复 → 服务负责人（日志缺失会影响后续所有排障）
