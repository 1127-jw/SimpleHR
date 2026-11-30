# LoginBruteForce

> 级别：**P1** ｜ 通道：钉钉 ｜ 版本：2026-11-24

## 现象

- 表达式：`sum(increase(simplejob_login_failed_total[5m])) > 50`，**无 for（立即触发）**
- 含义：5 分钟内登录失败超过 50 次

## 快速定位

```bash
# 来源 IP 分布（审计日志里 login.failed 带 ip）
grep "login.failed" logs/audit.log | tail -200

# 限流是否也在响
curl -s http://127.0.0.1:8000/metrics | grep simplejob_login_rate_limited_total
```

```sql
-- 是否集中在少数账号
SELECT email, count(*) FROM ... GROUP BY email ORDER BY 2 DESC;
-- 用 audit.log 更直接，DB 里通常不留登录失败记录
```

## 处置

| 情况 | 动作 |
|---|---|
| 单 IP 高频 | 在 Nginx / 安全组层封禁该 IP |
| 单账号高频 | 联系本人确认；必要时临时禁用账号 |
| 分布式（IP 很多、每号几次） | 撞库特征 → 上报安全，检查是否需要验证码 / MFA |
| 伴随 429 激增 | 限流已在生效，属预期，不必额外处理 |

> **注意**：认证失败响应刻意不区分「用户不存在」与「密码错误」，
> 不要为了「看清攻击」去改这个行为（会变成账号枚举入口）。

## 恢复标准

- 失败速率回落；如做了封禁，记录到安全台账

## 升级

- 确认是攻击且有成功登录 → 立即 P0，通知安全负责人
