# WorkflowNodeFailures

> 级别：**P2** ｜ 通道：钉钉 ｜ 版本：2026-11-24

## 现象

- 表达式：`sum by (node) (increase(simplejob_workflow_node_fail_total[1h])) > 20`，持续 15 分钟
- 含义：某个 LangGraph 节点近 1 小时失败超过 20 次

## 这个指标是怎么来的

埋点在 `app/workflow/error_handler.py::node_error_wrapper`——所有工作流节点共用
的装饰器。只要节点抛 `BusinessException`，对应 `node` 标签就 +1；
`stage` 维度的统计在 `simplejob_workflow_stage_total{result="error"}`。

所以**改装饰器 = 改所有节点的统计口径**，要谨慎。

## 快速定位

```promql
# 哪个节点、哪个阶段
topk(10, sum by (node, stage) (increase(simplejob_workflow_stage_total{result="error"}[1h])))

# 节点耗时是不是也异常（慢而不倒通常是下游问题）
topk(10, histogram_quantile(0.95,
  sum by (le, node) (rate(simplejob_workflow_node_duration_seconds_bucket[30m]))))
```

日志关键字（`app.workflow.candidate_nodes.*`）：

```bash
grep "[error_wrap]" logs/nodes.log | tail -50
```

按节点分流的常见原因：

| node | 常见失败原因 |
|---|---|
| `check_availability` | 候选人状态校验失败、外部日历服务 |
| `scoring` | AI 评分失败、简历未解析 |
| `email_invite` | 邮件发送失败 / 模板渲染 |
| `confirm` | 事务冲突、状态流转非法 |

## 处置

1. 先看是**集中爆发**还是**长期低频**：
   - 集中 → 多半与某次发布或某个外部依赖相关，先回滚/修依赖
   - 长期低频 → 脏数据触发，找到具体 candidate_id 处理数据
2. 看 `stage` 标签确认卡在哪一步
3. 必要时手动重跑：用 `trigger_manual_retry`（`app/service/candidate_status_ser.py`）

## 恢复标准

- 失败速率回到基线

## 升级

- 伴随「候选人大量卡在中间态」→ 结合 [candidatestuckprocessing.md](./candidatestuckprocessing.md)
- 影响面试安排 → P1
