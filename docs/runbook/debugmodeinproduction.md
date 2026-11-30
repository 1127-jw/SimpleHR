# DebugModeInProduction

> 级别：**P1** ｜ 通道：钉钉 ｜ 版本：2026-11-24

## 现象

- 表达式：`simplejob_debug_mode_in_production == 1`
- 含义：生产环境 `DEBUG=True`

## 影响（为什么是 P1 而不是 P3）

调度模式由 `Settings.PERIODIC_TASK_MODE` **按 `DEBUG` 推导**：

```text
DEBUG=False → daily_times（08:00/12:00/17:00/24:00）
DEBUG=True  → dev_interval（每 15 秒一轮）
```

误开 `DEBUG=True` 会让邮件回复超时巡检从「一天几次」变成「一天几千次」，
数据库与日志压力放大两个数量级。

此外 DEBUG 通常还伴随：详细错误栈外泄、更啰嗦的日志、可能的调试端点。

## 快速定位

```bash
# 确认当前配置
docker compose -f deploy/docker-compose.yml exec backend env | grep -i '^DEBUG='
grep -n '^DEBUG=' deploy/.env
```

## 处置

```bash
# 1. 改回 .env
#    DEBUG=false
# 2. 重新创建容器（env_file 不会热更新）
cd deploy && docker compose -f docker-compose.yml up -d --force-recreate backend
```

> **不要**只改环境变量不重建——`Settings` 是启动时构建的，跑着的进程还是旧值。

## 恢复标准

- `simplejob_debug_mode_in_production` 回到 0
- 日志里 `[tracing]` / 巡检频率恢复正常

## 预防

上线检查清单里固定核对 `DEBUG=false`；可用 CI 在部署前 grep `.env`。
