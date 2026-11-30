"""钉钉告警转发服务：接收 Alertmanager 的 webhook，转成钉钉机器人消息。

为什么自建：
    Alertmanager 的 webhook 只发「通用 JSON」，而钉钉机器人要特定的 payload
    + access_token（可选加签）。用第三方适配器会绑死它的版本与配置格式
    （v1 是 ``/dingtalk/<token>/send``，v2 改成 ``config.file`` + ``targets``，
    且它并不消费 Alertmanager 的 ``message`` 字段）。自建几十行，模板与字段完全可控。

环境变量：
    DINGTALK_TOKEN     钉钉机器人 access_token（必填）
    DINGTALK_SECRET    加签密钥（机器人安全设置选「加签」时填）
    DINGTALK_API       钉钉 OpenAPI 地址（默认官方）
    DINGTALK_TIMEOUT   发送超时秒数（默认 5）

Alertmanager 侧只需（不要写 message）：

    receivers:
      - name: dingtalk
        webhook_configs:
          - url: 'http://dingtalk-webhook:8060/dingtalk'
            send_resolved: true
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import time
import urllib.parse

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

API = os.getenv(
    "DINGTALK_API", "https://oapi.dingtalk.com/robot/send"
)
TOKEN = os.getenv("DINGTALK_TOKEN", "")
SECRET = os.getenv("DINGTALK_SECRET", "")
TIMEOUT = float(os.getenv("DINGTALK_TIMEOUT", "5"))

app = FastAPI(title="SimpleJob 钉钉告警转发")


# ==================== Alertmanager webhook 数据结构 ====================

class Alert(BaseModel):
    status: str = "firing"
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}
    startsAt: str | None = None
    endsAt: str | None = None
    generatorURL: str | None = None
    fingerprint: str | None = None


class WebhookPayload(BaseModel):
    version: str = "4"
    status: str = "firing"
    receiver: str | None = None
    groupLabels: dict[str, str] = {}
    commonLabels: dict[str, str] = {}
    commonAnnotations: dict[str, str] = {}
    externalURL: str | None = None
    alerts: list[Alert] = []


# ==================== 渲染 ====================

def _fmt_time(value: str | None) -> str:
    """把 RFC3339 时间格式化成可读形式；解析失败就原样返回。"""
    if not value:
        return "-"
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value


def render_markdown(payload: WebhookPayload) -> str:
    """把 Alertmanager 的一组告警渲染成钉钉 markdown。"""
    lines: list[str] = []
    header = "🚨 告警触发" if payload.status == "firing" else "✅ 告警恢复"
    lines.append(f"## {header}")
    lines.append("")

    for alert in payload.alerts:
        labels = alert.labels or {}
        annotations = alert.annotations or {}
        severity = (labels.get("severity") or "unknown").upper()

        lines.append(f"**【{severity}】{annotations.get('summary') or labels.get('alertname') or '告警'}**")
        if labels.get("instance"):
            lines.append(f"- 实例：`{labels['instance']}`")
        if annotations.get("description"):
            lines.append(f"- 详情：{annotations['description']}")
        if annotations.get("runbook"):
            lines.append(f"- Runbook：{annotations['runbook']}")
        lines.append(f"- 开始：{_fmt_time(alert.startsAt)}")
        lines.append("")

    lines.append(f"> 共 {len(payload.alerts)} 条 | receiver={payload.receiver or '-'}")
    return "\n".join(lines).rstrip()


# ==================== 发送 ====================

def _sign_url(timestamp: int) -> str:
    """钉钉「加签」安全设置：HMAC-SHA256(timestamp + '\\n' + secret)。"""
    string_to_sign = f"{timestamp}\n{SECRET}"
    hmac_code = hmac.new(
        SECRET.encode("utf-8"), string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
    ).digest()
    # base64.b64encode 将不可读的二进制数据转化为安全的ASCII文本。
    # urllib.parse.quote_plus()会严格按照RFC3986标准，将危险字符转义为 % XX格式：
    # + → %2B
    # / → %2
    # = → %3D
    sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
    sep = "&" if "?" in API else "?"
    return f"{API}{sep}access_token={TOKEN}&timestamp={timestamp}&sign={sign}"


def _post_to_dingtalk(text: str, title: str) -> httpx.Response:
    if SECRET:
        url = _sign_url(int(time.time() * 1000))
    else:
        url = f"{API}?access_token={TOKEN}"

    body = {
        "msgtype": "markdown",
        "markdown": {"title": title, "text": text},
    }
    # 保持同步 httpx：调用方用 asyncio.to_thread 包一层，避免阻塞事件循环
    return httpx.post(url, json=body, timeout=TIMEOUT)


def _extract_errcode(data: object) -> int:
    """从钉钉响应里取 errcode；缺失/类型异常时按 0（成功）处理。"""
    if isinstance(data, dict):
        raw = data.get("errcode", 0)
        try:
            return int(raw or 0)
        except (TypeError, ValueError):
            return 0
    return 0


# ==================== 接口 ====================

@app.get("/healthz", response_class=PlainTextResponse)
async def healthz():
    return "ok"


@app.post("/dingtalk")
async def dingtalk(payload: WebhookPayload):
    if not payload.alerts:
        return JSONResponse({"code": 0, "message": "no alerts, skipped"})

    if not TOKEN:
        # 没配 token 时不要把告警静默吞掉，返回 500 让 Alertmanager 重试
        return JSONResponse(
            {"code": 1, "message": "DINGTALK_TOKEN 未配置"}, status_code=500
        )

    text = render_markdown(payload)
    title = (
        f"告警触发（{len(payload.alerts)} 条）"
        if payload.status == "firing"
        else f"告警恢复（{len(payload.alerts)} 条）"
    )

    try:
        # 用 to_thread：同步 httpx 不能直接跑在事件循环里（会阻塞所有请求）
        resp = await asyncio.to_thread(_post_to_dingtalk, text, title)
    except httpx.HTTPError as e:
        return JSONResponse({"code": 1, "message": f"发送失败: {e}"}, status_code=502)

    if resp.status_code != 200:
        return JSONResponse(
            {"code": 1, "message": f"钉钉返回 {resp.status_code}: {resp.text[:200]}"},
            status_code=502,
        )

    # ⚠️ 钉钉的业务错误走 HTTP 200 + errcode != 0，例如：
    #    {"errcode": 310000, "errmsg": "keywords not in content"}
    #    {"errcode": 300001, "errmsg": "invalid access_token"}
    #    只看 HTTP 状态会让 Alertmanager 认为投递成功，从此不再重试。
    try:
        data = resp.json()
    except ValueError:
        return JSONResponse(
            {"code": 1, "message": f"钉钉返回非 JSON: {resp.text[:200]}"},
            status_code=502,
        )

    errcode = _extract_errcode(data)
    if errcode != 0:
        return JSONResponse(
            {
                "code": 1,
                "message": f"钉钉业务错误 errcode={errcode}: {data.get('errmsg')}",
            },
            status_code=502,
        )

    return JSONResponse({"code": 0, "message": "ok", "dingtalk": data})


@app.post("/preview")
async def preview(payload: WebhookPayload):
    """不发钉钉，只回渲染结果——用于本地核对模板。

    curl -s -XPOST http://127.0.0.1:8060/preview \\
      -H 'Content-Type: application/json' -d @alert.json
    """
    return {"markdown": render_markdown(payload)}
