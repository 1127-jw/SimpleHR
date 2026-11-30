# DingTalkApiFailureRate

> 级别：**P2** ｜ 通道：钉钉（自监控 irony 提示）｜ 版本：2026-11-24

## 现象

- 表达式：`sum(rate(simplejob_external_request_total{service=~"dingtalk", result="error"}[10m])) / sum(rate(...)) > 0.05`，持续 10 分钟
- 含义：钉钉 API（日程 / 授权）失败率 > 5%

## 影响的业务

- 日程同步失败 → HR 看不到候选人的面试安排
- 钉钉授权失败 → 无法绑定钉钉账号

## 快速定位

```bash
# 失败的具体服务与错误
curl -s http://127.0.0.1:8000/metrics | grep simplejob_external_request_total

# 应用日志
grep -i "dingtalk" logs/workflow.log | tail -50
```

常见原因：

| 原因 | 特征 |
|---|---|
| 企微/钉钉应用凭证过期或被重置 | 全部请求 401/403 |
| 服务商限流 | 429 + `retry after` |
| 网络出网问题 | 连接超时为主 |
| 个别脏数据 | 只有部分请求失败，错误信息指向具体参数 |

## 处置

1. 用 `service` 标签确认是哪一个下游（日程 vs 授权）
2. 全部失败 → 查应用凭证与出网
3. 部分失败 → 看具体异常栈，修数据或加参数校验

## 恢复标准

- 失败率回落到 5% 以下并稳定

> ⚠️ **讽刺提示**：这条告警本身也走钉钉发送。如果钉钉 API 挂了，
> 这条告警大概率发不出去——所以它更多是「事后补看」的记录，
> 真正兜底的是 `MonitoringItselfDown`（走 Alertmanager → 钉钉适配器，
> 依赖同一条通路）与电话通道。
