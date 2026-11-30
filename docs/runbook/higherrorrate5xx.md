# HighErrorRate5xx

> 级别：**P0** ｜ 通道：钉钉 + 电话 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`sum(rate(http_requests_total{status=~"5.."}[5m])) / sum(rate(http_requests_total[5m])) > 0.01`
  持续 5 分钟
- 含义：**超过 1% 的请求返回 5xx**
- 先看是不是「整体不可达」：如果同时有 `SimpleJobDown`，那些告警会被抑制（根因是进程）

## 快速定位

```bash
# 1. 哪个接口在报错？
open http://<server>:9090/graph   # 或用 Grafana Explore
#   sum by (handler, status) (rate(http_requests_total{status=~"5.."}[5m]))

# 2. 有没有对应的依赖告警？
open http://<server>:9093         # Alertmanager 当前告警列表

# 3. 日志（阶段三 Loki 就绪后）
#   {job="simplejob"} |~ "ERROR|Exception"
```

按「谁受影响」分流：

| 特征 | 可能原因 |
|---|---|
| 只有某一条路由 | 该接口的代码/参数问题 |
| 全部路由都涨 | 依赖（PG/Redis）或应用整体 |
| 伴随 `PostgresDown`/`RedisDown` | 根因是依赖（那些告警为主，本条被抑制） |
| 发布后立刻出现 | **回滚** |

## 处置

1. **先确认是否有变更**：最近一次发布/配置修改时间 vs 故障起始时间
2. **有发布** → 优先回滚，不要在线debug
3. **无发布** → 看依赖告警；依赖正常则查具体路由的异常栈
4. **外部服务**：OCR / AI / 钉钉 失败率见 [AiOcrFailureRate](./aiochrfailurerate.md)

## 恢复标准

- 5xx 比例回到 < 1%
- `HighErrorRate5xx` 转为 resolved，钉钉收到恢复通知

## 升级

- 5 分钟未恢复 → 二级值班；15 分钟 → 服务负责人；30 分钟 → 拉事故群
