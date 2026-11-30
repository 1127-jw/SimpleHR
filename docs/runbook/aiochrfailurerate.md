# AiOcrFailureRate

> 级别：**P1** ｜ 通道：钉钉 ｜ Runbook 版本：2026-11-23

## 现象

- 表达式：
  ```promql
  sum(rate(simplejob_external_request_total{service=~"dashscope|paddleocr", result="error"}[10m]))
    / sum(rate(simplejob_external_request_total{service=~"dashscope|paddleocr"}[10m])) > 0.05
  ```
  持续 10 分钟
- 含义：AI（DashScope）或 OCR（PaddleOCR）的失败率超过 5%

> **标签来源**（写规则/看板时别用错）：
>
> | service | 调用点 |
> |---|---|
> | `paddleocr` | `utils/ocr_service.py`（建任务 / 轮询 / 取结果） |
> | `dingtalk` | `app/service/dingtalk_ser.py` |
> | `dashscope` | LLM 调用，统一走 `app/agents/llms.py::ainvoke_llm` |
>
> 三处都是**显式声明**的 `service=`，不要依赖 URL 域名推导
> （推导值如 `paddleocr-aistudio-app` / `api-dingtalk`，与规则里的语义名对不上）。
>
> 另注：**HTTP 4xx/5xx 也算失败**——httpx 默认不抛异常，代理层会显式判状态码。

## 影响

- 简历解析失败 → 候选人流程卡在 `scoring`
- AI 邮件意图识别失败 → 协商邮件回复不了

## 快速定位

```bash
# 1. 哪家在失败？
curl -s http://<server>:9090/api/v1/query --data-urlencode \
  'query=sum by (service) (rate(simplejob_external_request_total{result="error"}[10m]))'

# 2. 耗时是不是也涨了？（超时 vs 报错）
curl -s http://127.0.0.1:8000/metrics | grep simplejob_external_request_duration
```

常见原因：

| 现象 | 原因 |
|---|---|
| 全部请求失败、错误信息是超时 | 网络/服务商故障，或本服务限流 |
| 特定类型的请求失败 | 服务商对某种输入报错（图片格式、文本长度） |
| 失败率缓慢爬升 | 触发了 RPM 限流 |
| 伴随大量重试日志 | 重试风暴（检查 `BACKGROUND_TASK_RETRY_TIMES`） |

## 处置

1. **先降级**：关掉非核心的 AI 调用（如简历评分走人工），保住主流程
2. 查看服务商状态页 / 账号额度
3. 确认本服务限流配置（`LLM_RPM_LIMIT`）
4. 若为单点脏数据导致 → 处理该数据，不必全量重试

> **不要无脑调大重试次数**：下游已经故障时，重试只会放大压力。

## 恢复标准

- 失败率回落到 5% 以下并稳定 15 分钟
- 积压任务处理完（看 `simplejob_candidate_status_count{status="处理中"}`）

## 升级

- 30 分钟未恢复 → 服务负责人；影响面试安排时立即升级
