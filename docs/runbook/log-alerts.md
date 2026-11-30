# 日志告警（Loki Ruler）

> 版本：2026-11-24 ｜ 来源：`deploy/loki/rules/simplejob.yaml`

这四条走 **Loki Ruler → Alertmanager**，与 Prometheus 指标告警共用同一条钉钉链路。
它们的价值在于**从日志里直接发现业务异常**，而不必先定义指标。

---

## LogErrorSpike（P1）

```logql
sum(count_over_time({job="simplejob"} |= "ERROR" [10m])) > 50      # 持续 10m
```

**含义**：ERROR 日志 10 分钟内超过 50 条。

**定位**：
1. Grafana Explore 选 Loki 数据源，查询 `{job="simplejob"} |= "ERROR" | line_format "{{.msg}}"`；
2. 按 `request_id` 聚合，看是分散还是集中；
3. 对照 `[bg_task_alert]` / `node_error` 等关键字。

**常见原因**：依赖抖动、外部服务失败、脏数据触发异常分支。

---

## ResumeFileMissingSpike（P2）

```logql
sum(count_over_time({job="simplejob"} |= "简历文件不存在" [10m])) > 20
```

**含义**：「简历文件不存在」10 分钟内超过 20 次。

**定位**：结合 `resume.download{result="missing"}` 指标一起看——
如果两个都涨，说明存储/上传链路有问题；只有日志涨则多是用户操作噪声。

**处置**：检查 `upload/` 目录权限与磁盘；必要时重新上传。

---

## AuditLoginFailedSpike（P1）

```logql
sum(count_over_time({job="simplejob-audit"} | json | action="login.failed" [10m])) > 50
```

**含义**：审计日志里登录失败 10 分钟内超过 50 次。

**处置**：见 [loginbruteforce.md](./loginbruteforce.md)（指标版与这条等价，
一个看趋势一个看明细）。

---

## MailPollErrorSpike（P1）

```logql
sum(count_over_time({job="simplejob"} |= "邮件轮询" |= "ERROR" [15m])) > 10
```

**含义**：邮件轮询错误 15 分钟内超过 10 次。

**影响**：候选人回复处理延迟 → 协商流程卡住，可能进一步触发
[CandidateStuckProcessing](./candidatestuckprocessing.md)。

**定位**：
1. `grep -i imap logs/workflow.log | tail -50`
2. 确认出站 993 端口与安全组
3. 检查邮箱授权码是否过期 / IMAP 是否被服务商限流

---

## 通用：在 Grafana 里验证 LogQL

Explore → 数据源选 **Loki** → 粘贴表达式 → Run query。
新加规则后务必先在 Explore 跑一遍，再写进 `simplejob.yaml`。
