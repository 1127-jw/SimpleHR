# SimpleJobDown

> 级别：**P0** ｜ 通道：钉钉 + 电话 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：`up{job="simplejob"} == 0`，持续 1 分钟
- 含义：Prometheus 抓不到应用 `/metrics` —— 进程没了、端口没监听、或网络不通
- 伴随信号：`/healthz` 也不通；`probe_success` 同时告警（被抑制规则压住）

## 快速定位

```bash
# 1. 容器还在吗？健康状态？
docker compose -f deploy/docker-compose.yml ps backend

# 2. 直接访问探针（在宿主机上）
curl -i http://127.0.0.1:8000/healthz

# 3. 看最后的日志（崩溃前的尾巴最重要）
docker compose -f deploy/docker-compose.yml logs --tail=200 backend

# 4. Prometheus 侧确认抓取状态
open http://<server>:9090/targets        # 找 job=simplejob
```

按顺序排除：

| 检查 | 正常 | 异常说明 |
|---|---|---|
| `docker ps` | `Up` | 容器退出 → 看 exit code 与日志 |
| `/healthz` | 200 | 端口/监听问题 |
| `/startupz` | 200 | 503 说明卡在初始化 |
| `/readyz` | 200 | 503 说明依赖问题（不是本告警） |
| OOMKilled | — | `docker inspect` 看 `OOMKilled: true` |

## 处置

| 场景 | 动作 |
|---|---|
| 容器退出 | `docker compose restart backend`；仍失败查日志里的异常栈 |
| 端口未监听 | 看是否还在启动中（IMAP 连接慢）：等 40s 再判 |
| 被 OOM 杀掉 | 加内存 或 降 `GUNICORN_WORKERS` / DB 连接池；查内存曲线 |
| 依赖导致的反复重启 | 先修依赖（PG/Redis），别只重启应用 |
| 发布引入 | `docker compose pull && up -d --build` 回滚到上一镜像 |

## 恢复标准

- `docker compose ps backend` 为 `Up (healthy)`
- `curl /healthz` = 200，`/readyz` = 200
- `/targets` 中 `simplejob` 为 UP

## 升级

- 5 分钟未恢复 → 二级值班
- 15 分钟未恢复 → 服务负责人
- 30 分钟未恢复 → 部门负责人；同步拉起事故群

## 复盘要点

- 是否有发布/配置变更与故障时间点吻合
- 是单点还是多实例同时挂（多实例同挂优先怀疑依赖或网络）
