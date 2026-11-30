# P95LatencyHigh

> 级别：**P1** ｜ 通道：钉钉 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`histogram_quantile(0.95, sum by (le, handler, method) (rate(http_request_duration_seconds_bucket[5m]))) > 2`
  持续 5 分钟
- 含义：**某个接口（handler）的 P95 延迟超过 2 秒**
- 标签说明：`handler` 是路由模板路径（如 `/candidate/{candidate_id}/resume`），
  `method` 是 HTTP 方法。instrumentator **不产生 `route` 标签**，不要按它分组。

## 快速定位

```promql
# 最慢的接口 Top 10
topk(10, histogram_quantile(0.95,
  sum by (le, handler, method) (rate(http_request_duration_seconds_bucket[5m]))))

# 延迟是不是全服务都在涨？
histogram_quantile(0.95,
  sum by (le) (rate(http_request_duration_seconds_bucket[5m])))
```

判断方向：

| 现象 | 方向 |
|---|---|
| 只有一个接口慢 | 该接口的查询/外部调用 |
| 全部接口都慢 | 数据库、连接池、机器负载 |
| 延迟涨但错误率没涨 | 慢查询 / 下游变慢（不是崩溃） |

常见原因：

1. **慢 SQL** —— 缺索引、全表扫描、大事务
2. **外部调用变慢** —— OCR / LLM 排队（看 `simplejob_external_request_duration_seconds`）
3. **连接池耗尽** —— 并发上来后大家都在等连接
4. **机器资源** —— CPU/内存/磁盘 IO（node-exporter）

## 处置

- 先确认是「持续」还是「瞬时尖峰」（尖峰可能是 GC / 冷启动）
- 有慢查询 → `pg_stat_activity` 抓长查询，评估加索引
- 外部服务慢 → 联系服务商或降级（关掉 AI 评分等）
- 别急着重启：延迟高但进程健康时，重启往往没用

## 恢复标准

- 该路由 P95 回落到 2s 以下并稳定 10 分钟

## 升级

- 30 分钟未恢复 → 服务负责人
