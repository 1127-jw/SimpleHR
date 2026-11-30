# SimpleJob 告警 Runbook 索引

> 版本：2026-11-24 ｜ 每条告警一份，**改动告警时必须同步这里**

## 一、告警 → Runbook 对照表

### Prometheus 指标告警（`deploy/prometheus/alerts.yml`）

| 告警 | 级别 | Runbook |
|---|---|---|
| `SimpleJobDown` | P0 | [simplejobdown.md](./simplejobdown.md) |
| `SyntheticProbeFailing` | P0 | [syntheticprobefailing.md](./syntheticprobefailing.md) |
| `MonitoringItselfDown` | P0 | [monitoringitselfdown.md](./monitoringitselfdown.md) |
| `SimpleJobReadyFailing` | P0 | [simplejobreadyfailing.md](./simplejobreadyfailing.md) |
| `PostgresDown` | P0 | [postgresdown.md](./postgresdown.md) |
| `RedisDown` | P0 | [redisdown.md](./redisdown.md) |
| `HighErrorRate5xx` | P0 | [higherrorrate5xx.md](./higherrorrate5xx.md) |
| `P95LatencyHigh` | P1 | [p95latencyhigh.md](./p95latencyhigh.md) |
| `HighErrorRate4xx` | P1 | [higherrorrate4xx.md](./higherrorrate4xx.md) |
| `PostgresConnSaturation` | P1 | [postgresconnsaturation.md](./postgresconnsaturation.md) |
| `LoginBruteForce` | P1 | [loginbruteforce.md](./loginbruteforce.md) |
| `TokenRefreshFailureSpike` | P1 | [tokenrefreshfailurespike.md](./tokenrefreshfailurespike.md) |
| `AiOcrFailureRate` | P1 | [aiochrfailurerate.md](./aiochrfailurerate.md) |
| `BgTaskNotRunning` | P1 | [bgtasknotrunning.md](./bgtasknotrunning.md) |
| `BgTaskFailing` | P1 | [bgtaskfailing.md](./bgtaskfailing.md) |
| `LogListenerDead` | P1 | [loglistenerdead.md](./loglistenerdead.md) |
| `LogQueueBacklog` | P1 | [logqueuebacklog.md](./logqueuebacklog.md) |
| `DebugModeInProduction` | P1 | [debugmodeinproduction.md](./debugmodeinproduction.md) |
| `ResumeDownloadAnomaly` | P2 | [resumedownloadanomaly.md](./resumedownloadanomaly.md) |
| `DingTalkApiFailureRate` | P2 | [dingtalkapifailurerate.md](./dingtalkapifailurerate.md) |
| `DiskUsageHigh` | P2 | [diskusagehigh.md](./diskusagehigh.md) |
| `CertExpiringSoon` | P2 | [certexpiringsoon.md](./certexpiringsoon.md)（⚠️ 需先启用 HTTPS 拨测） |
| `CandidateStuckProcessing` | P2 | [candidatestuckprocessing.md](./candidatestuckprocessing.md) |
| `WorkflowNodeFailures` | P2 | [workflownodefailures.md](./workflownodefailures.md) |

### Loki 日志告警（`deploy/loki/rules/simplejob.yaml`）

| 告警 | 级别 | 说明位置 |
|---|---|---|
| `LogErrorSpike` | P1 | [log-alerts.md](./log-alerts.md) |
| `AuditLoginFailedSpike` | P1 | [log-alerts.md](./log-alerts.md)、[loginbruteforce.md](./loginbruteforce.md) |
| `MailPollErrorSpike` | P1 | [log-alerts.md](./log-alerts.md) |
| `ResumeFileMissingSpike` | P2 | [log-alerts.md](./log-alerts.md) |

---

## 二、值班表（模板）

> 按周轮换。姓名与联系方式由团队自行填写，**不要写进仓库**（可用内部文档链接替代）。

| 周次 | 主值班 | 备份 | 联系方式 |
|---|---|---|---|
| 第 1 周 | <姓名> | <姓名> | <内部 IM / 电话> |
| 第 2 周 | <姓名> | <姓名> | |
| 第 3 周 | <姓名> | <姓名> | |
| 第 4 周 | <姓名> | <姓名> | |

**升级链**：主值班 → 备份 → 服务负责人 → 部门负责人

| 级别 | 首次响应 | 未确认升级 |
|---|---|---|
| P0 | 5 分钟 | 15 分钟升级二级 |
| P1 | 30 分钟 | 2 小时升级负责人 |
| P2 | 工作日内 | 次日仍未处理升级 |
| P3 | 无需即时 | — |

---

## 三、月度演练清单

> 目的：证明「告警系统本身是好的」。**不做演练的监控等于没有监控。**
> 建议每月第一个工作日执行，记录到内部文档。

### 3.1 必做项

- [ ] **停 Redis**（`docker compose stop redis`）
      → 期望：`RedisDown` + `SimpleJobReadyFailing` 到达；**容器不重启**
- [ ] **停 PostgreSQL**
      → 期望：`PostgresDown` 到达，且 5xx/P95 被抑制（不会 N 条齐响）
- [ ] **杀日志监听进程**（`docker compose exec backend kill <logger pid>`）
      → 期望：`LogListenerDead` 到达
- [ ] **停掉合成监控**（`docker compose stop synthetics`，等 10 分钟）
      → 期望：`MonitoringItselfDown` 到达 —— **这是最重要的一项**
      （验证死人开关真的活着）
- [ ] **恢复上述所有操作**，确认告警转为 resolved 并收到恢复通知

### 3.2 选做项

- [ ] 断开外网 → `SyntheticProbeFailing`
- [ ] 改错 `.env` 里的 `DEBUG=true` → `DebugModeInProduction`
- [ ] 手动制造一次 AI/OCR 失败 → `AiOcrFailureRate`

### 3.3 演练记录模板

```markdown
日期：YYYY-MM-DD   执行人：
- 停 Redis：到达耗时 ___ 秒，内容是否准确：是/否
- 停 PG：到达耗时 ___ 秒，抑制是否生效：是/否
- 杀 logger：到达耗时 ___ 秒
- 停 synthetics：MonitoringItselfDown 到达耗时 ___ 秒
- 发现的问题：
- 改进项：
```

---

## 四、维护约定

1. **新增告警必须同时加 Runbook**，并在本文件登记。
2. Runbook 里写的命令必须是**可直接复制执行**的。
3. 每次真实故障复盘后，回看对应 Runbook 是否帮上了忙；没帮上就改。
4. 阈值调整要记原因——否则半年后没人知道为什么是 50 而不是 20。
