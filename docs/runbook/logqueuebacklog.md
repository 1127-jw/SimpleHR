# LogQueueBacklog

> 级别：**P1** ｜ 通道：钉钉 ｜ 版本：2026-11-24

## 现象

- 表达式：`simplejob_log_queue_size > 10000`，持续 5 分钟
- 含义：日志队列积压超过 1 万条

## 风险

队列是**有界**的（`multiprocessing.Queue`）。持续积压会：

1. 拖慢打日志的线程（生产者是 worker）→ **接口变慢**
2. 极端情况下内存上涨
3. 排障时看到大量重复/延迟日志

常见根因：监听进程死了（先看 `LogListenerDead`）、落盘慢（磁盘 IO）、
日志量瞬时暴涨（错误刷屏）。

## 快速定位

```bash
# 1. 监听进程还活着吗？
docker compose exec backend ps -ef | grep logger

# 2. 队列现在多大？
curl -s http://127.0.0.1:8000/metrics | grep simplejob_log_queue_size

# 3. 磁盘 IO / 空间
df -h && iostat -x 1 3

# 4. 是不是在刷屏
tail -50 logs/workflow.log
```

## 处置

| 情况 | 动作 |
|---|---|
| 监听进程没了 | `docker compose restart backend`（会重建队列与监听进程） |
| 磁盘满 | 清盘（见 [diskusagehigh.md](./diskusagehigh.md)） |
| 磁盘慢 | 换盘 / 减少日志级别；别直接关日志 |
| 错误刷屏 | 先止住刷屏源（降级 / 关掉故障模块），再看积压 |

## 恢复标准

- 队列长度回落并稳定在低位；日志时间戳与当前时间接近

## 升级

- 15 分钟未恢复 → 服务负责人（会影响所有请求的延迟）
