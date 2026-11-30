# CandidateStuckProcessing

> 级别：**P2** ｜ 通道：钉钉（静默时段）｜ 版本：2026-11-24

## 现象

- 表达式：
  ```promql
  sum(simplejob_candidate_status_count{status=~"待人工确认|面试时间协商中|处理异常"}) > 50
  ```
  持续 30 分钟
- 含义：处于**流程中间态**的候选人超过 50 人

## ⚠️ 状态值的坑

`CandidateStatusEnum` 里**没有**「处理中」这个值——早期版本曾写过
`status="处理中"`，那条表达式永远匹配不到任何序列（等于告警失效）。
真正的中间态是：**待人工确认 / 面试时间协商中 / 处理异常**。

改动状态枚举后，这条规则和看板都要一起复核。

## 快速定位

```promql
# 按状态拆分，看是哪一类在堆积
sum by (status) (simplejob_candidate_status_count)
```

```sql
-- 找出卡住最久的
SELECT id, name, status, updated_at
FROM candidates
WHERE status IN ('待人工确认', '面试时间协商中', '处理异常')
ORDER BY updated_at LIMIT 30;
```

常见原因：

| 状态 | 常见卡因 |
|---|---|
| 待人工确认 | 通知没发出去 / HR 没处理（多为正常业务节奏） |
| 面试时间协商中 | 邮件协商链路异常（看 `MailPollErrorSpike`、外部调用失败率） |
| 处理异常 | 工作流节点报错（看 `WorkflowNodeFailures` 与 `[bg_task_alert]` 日志） |

## 处置

1. 先判断是「业务正常堆积」还是「链路故障」——伴随告警多才是故障
2. 「处理异常」优先：看具体异常栈，修数据或重跑
3. 长期堆积考虑加后台任务批量清理 / 提醒

## 恢复标准

- 中间态人数回落到阈值以下

## 升级

- 伴随 `MailPollErrorSpike` 或 `BgTaskFailing` → 按那些告警的级别处理
