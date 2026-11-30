# SyntheticProbeFailing

> 级别：**P0** ｜ 通道：钉钉 + 电话 ｜ 版本：2026-11-24

## 现象

- 表达式：`simplejob_synthetic_probe_success == 0`，持续 5 分钟
- 含义：**外部视角**的某个探测项连续失败
- 探测项 `check`：`healthz` / `readyz` / `login` / `candidate_list` / `candidate_distribution`

## 这条告警和 `SimpleJobDown` 的区别

| | SimpleJobDown | SyntheticProbeFailing |
|---|---|---|
| 视角 | Prometheus 抓得到吗（内网） | 模拟真实用户链路（含登录态） |
| 抓到什么 | 进程/端口死了 | **业务接口不可用**（登录失败、列表 5xx、依赖挂了导致 readyz 挂） |
| 盲区 | 端口活着但路由全崩 | 从监控栈一侧出网，外网 DNS/CDN 问题看不到 |

两者互补，所以都保留。

## 快速定位

```bash
# 1. 哪个 check 挂了？
curl -s 'http://127.0.0.1:9090/api/v1/query' \
  --data-urlencode 'query=simplejob_synthetic_probe_success'

# 2. 手动重跑一次看细节（最直接的复现方式）
cd deploy && docker compose run --rm synthetics \
  sh -c "uv run python scripts/ci/synthetics.py"
```

按 check 分流：

| check 失败 | 先查 |
|---|---|
| `healthz` | 进程存活 → `docker compose ps backend`、[simplejobdown.md](./simplejobdown.md) |
| `readyz` | 依赖可用性 → [simplejobreadyfailing.md](./simplejobreadyfailing.md) |
| `login` | 账号被锁 / 密码变更 / 认证异常 |
| `candidate_list` | 5xx 或超时 → [higherrorrate5xx.md](./higherrorrate5xx.md)、[p95latencyhigh.md](./p95latencyhigh.md) |
| `candidate_distribution` | 聚合查询慢 / DB 问题 |

## 处置

1. **先手动重跑**确认可复现（顺便看到具体 HTTP 状态码）
2. 对照上表查对应根因
3. 若只有合成探测失败而 `/metrics` 正常 → 多半是**反向代理 / 前端路由 / 登录链路**问题，不是应用进程问题

## 恢复标准

- `simplejob_synthetic_probe_success` 全部回到 1

## 升级

- 5 分钟未恢复 → 二级值班；15 分钟 → 服务负责人
