# TokenRefreshFailureSpike

> 级别：**P1** ｜ 通道：钉钉 ｜ 版本：2026-11-24

## 现象

- 表达式：`sum(rate(simplejob_token_refresh_failed_total[5m])) > 5`，持续 5 分钟
- 含义：刷新令牌失败速率升高

## 四类原因（标签区分）

| reason | 含义 | 判断 |
|---|---|---|
| `expired` | refresh token 到期 | 正常现象（默认 7 天），量突然变大才异常 |
| `invalid` | 签名不对 | **密钥变更**会让全部 token 失效 → 用户被集体下线 |
| `wrong_type` | 拿 access token 当 refresh 用 | 调用方 bug / 前端存错字段 |
| `revoked` | 会话已撤销或 jti 被消费 | 重复使用同一 refresh token（前端重复提交） |

## 快速定位

```bash
# 拆分原因
curl -s http://127.0.0.1:8000/metrics | grep simplejob_token_refresh_failed_total

# 最近是否动过密钥
git log -p -- .env deploy/.env 2>/dev/null | head -40
```

## 处置

| 情况 | 动作 |
|---|---|
| `invalid` 突增 | 检查 `REFRESH_SECRET` 是否在发布/迁移中变化；若变化了，只能让用户重新登录 |
| `revoked` 突增 | 检查前端是否在并发请求里复用了同一个 refresh token |
| `expired` 突增 | 正常轮转；若伴随用户投诉「老掉登录」，考虑延长 `REFRESH_EXPIRE_DAYS` |
| `wrong_type` | 检查前端 token 存储 |

> **不要在告警里直接回滚密钥**：`ACCESS_SECRET` / `REFRESH_SECRET` 一旦变更，
> 所有已签发 token 立即失效，影响面比「刷新失败」大得多。

## 恢复标准

- 失败速率回到基线；如涉及密钥变更，确认所有用户已重新登录
