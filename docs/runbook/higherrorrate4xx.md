# HighErrorRate4xx

> 级别：**P1** ｜ 通道：钉钉 ｜ 版本：2026-11-24

## 现象

- 表达式：`sum(rate(http_requests_total{status=~"4.."}[5m])) / sum(rate(http_requests_total[5m])) > 0.05`，持续 10 分钟
- 含义：**超过 5% 的请求返回 4xx**

## 快速定位

```promql
# 哪个路由、哪个状态码在涨？
topk(10, sum by (route, status) (rate(http_requests_total{status=~"4.."}[5m])))
```

常见原因：

| 特征 | 原因 |
|---|---|
| 404 集中某几个路径 | **前端发布引入的路径错误**（改了 baseURL / 漏了 `/api` 前缀） |
| 401/403 突增 | 登录态失效、密钥变更、权限配置改动 |
| 429 突增 | 触发限流（看 `simplejob_login_rate_limited_total`） |
| 某个接口全量 400 | 请求参数结构变更，前后端不匹配 |

## 处置

1. **先看是不是刚发布** —— 是则回滚，别在线 debug
2. 对比前端与后端的发布记录时间点
3. 用 Grafana Explore 按 `route` 拆分，定位到具体接口再看代码

## 恢复标准

- 4xx 比例回到 5% 以下并稳定 10 分钟

## 升级

- 30 分钟未恢复 → 服务负责人
