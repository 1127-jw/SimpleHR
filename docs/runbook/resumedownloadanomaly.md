# ResumeDownloadAnomaly

> 级别：**P2** ｜ 通道：钉钉（静默时段）｜ 版本：2026-11-24

## 现象

- 表达式：`sum(increase(simplejob_resume_download_total{result!="ok"}[1h])) > 20`，持续 15 分钟
- 含义：简历下载被拒 / 无简历的次数异常增多

## 三种 result 的含义

| result | 触发位置 | 常见原因 |
|---|---|---|
| `denied` | `CandidateRepo.get_for_user` 返回 None | **越权探测**（猜 candidate_id）、用户权限变更、缓存脏数据 |
| `missing` | `candidate.resume is None` | 候选人没上传简历却点下载（正常业务噪声） |
| `ok` | 成功 | — |

## 快速定位

```bash
# 审计日志里有每次下载的用户与对象
grep "resume.download" logs/audit.log | tail -100
```

判断方向：

- **集中在少数 user** → 该用户的可见范围可能被改错（部门/负责人变更）
- **分散且 candidate_id 连号** → 疑似枚举探测，上报安全
- **`missing` 占绝大多数** → 多为正常业务，可考虑调高阈值

> 「不存在」与「无权访问」返回同一个 404，是刻意的防枚举设计；
> 指标里合并成 `denied` 同理——不要为了区分而改。

## 处置

1. 先分清 `denied` 还是 `missing`（用 `result` 标签拆）
2. `denied` 集中 → 核对用户的部门 / 职位归属是否有变更
3. 分散且量大 → 按安全事件处理

## 恢复标准

- 增速回落到基线；如属越权探测，完成封禁与复盘
