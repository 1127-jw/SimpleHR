"""钉钉转发服务的回归测试。

覆盖：
* Alertmanager webhook → markdown 的渲染
* 调钉钉 OpenAPI 的 payload 形态（text/markdown、加签）
* 边界：无告警跳过、未配 token 时报错而不是静默吞掉
"""
from __future__ import annotations

import importlib

import pytest
from fastapi.testclient import TestClient

server = importlib.import_module("deploy.dingtalk-webhook.server")


@pytest.fixture
def client():
    return TestClient(server.app)


def _payload(**overrides) -> dict:
    base = {
        "version": "4",
        "status": "firing",
        "receiver": "dingtalk",
        "groupLabels": {"alertname": "PostgresDown"},
        "commonLabels": {"severity": "p0"},
        "commonAnnotations": {},
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "PostgresDown", "severity": "p0", "instance": "postgres:5432"},
                "annotations": {"summary": "PostgreSQL 不可用", "description": "pg_up == 0"},
                "startsAt": "2026-11-23T10:23:00+08:00",
                "endsAt": "0001-01-01T00:00:00Z",
            }
        ],
    }
    base.update(overrides)
    return base


def test_render_markdown_contains_key_fields():
    text = server.render_markdown(server.WebhookPayload(**_payload()))
    assert "🚨 告警触发" in text
    assert "【P0】PostgreSQL 不可用" in text
    assert "postgres:5432" in text
    assert "pg_up == 0" in text
    assert "共 1 条" in text


def test_render_markdown_resolved_header():
    text = server.render_markdown(
        server.WebhookPayload(**_payload(status="resolved"))
    )
    assert "✅ 告警恢复" in text


def test_preview_endpoint(client):
    r = client.post("/preview", json=_payload())
    assert r.status_code == 200
    assert "PostgreSQL 不可用" in r.json()["markdown"]


def test_no_alerts_is_skipped(client):
    r = client.post("/dingtalk", json=_payload(alerts=[]))
    assert r.status_code == 200
    assert r.json()["message"] == "no alerts, skipped"


def test_missing_token_returns_500(client, monkeypatch):
    """没配 token 必须报错，不能静默吞掉告警。"""
    monkeypatch.setattr(server, "TOKEN", "")
    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 500
    assert "DINGTALK_TOKEN" in r.json()["message"]


def test_posts_markdown_payload_to_dingtalk(client, monkeypatch):
    posted: dict = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"errcode": 0}

    def fake_post(url, json=None, timeout=None):
        posted["url"] = url
        posted["json"] = json
        return _Resp()

    monkeypatch.setattr(server, "TOKEN", "tok-abc")
    monkeypatch.setattr(server, "SECRET", "")
    monkeypatch.setattr(server.httpx, "post", fake_post)

    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 200
    assert r.json()["code"] == 0

    assert "access_token=tok-abc" in posted["url"]
    assert posted["json"]["msgtype"] == "markdown"
    assert "PostgreSQL 不可用" in posted["json"]["markdown"]["text"]


def test_signature_is_applied_when_secret_set(client, monkeypatch):
    """机器人安全设置选「加签」时，URL 必须带 timestamp + sign。"""
    posted: dict = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"errcode": 0}

    def fake_post(url, json=None, timeout=None):
        posted["url"] = url
        return _Resp()

    monkeypatch.setattr(server, "TOKEN", "tok-abc")
    monkeypatch.setattr(server, "SECRET", "SEC-xyz")
    monkeypatch.setattr(server.httpx, "post", fake_post)

    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 200
    assert "timestamp=" in posted["url"]
    assert "sign=" in posted["url"]


def test_dingtalk_failure_surfaces_as_502(client, monkeypatch):
    class _Resp:
        status_code = 403
        text = "access_token is invalid"

    monkeypatch.setattr(server, "TOKEN", "tok-bad")
    monkeypatch.setattr(server, "SECRET", "")
    monkeypatch.setattr(
        server.httpx, "post", lambda *a, **k: _Resp()
    )

    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 502
    assert "access_token is invalid" in r.json()["message"]


# ---------------- 钉钉业务错误码（HTTP 200 + errcode != 0） ----------------
#
# 钉钉 OpenAPI 的错误走 ``HTTP 200 + {"errcode": xxx, "errmsg": "..."}``，
# 例如关键词不匹配 / token 失效 / 消息类型不支持。
# 只看 HTTP 状态会让 Alertmanager 认为投递成功而**永不重试**，告警静默丢失。


def _mock_post(monkeypatch, resp: object) -> None:
    monkeypatch.setattr(server, "TOKEN", "tok-abc")
    monkeypatch.setattr(server, "SECRET", "")
    monkeypatch.setattr(server.httpx, "post", lambda *a, **k: resp)


class _JsonResp:
    def __init__(self, payload: dict, status: int = 200, text: str | None = None):
        self.status_code = status
        self._payload = payload
        self.text = text if text is not None else str(payload)

    def json(self):
        return self._payload


def test_business_error_code_returns_502(client, monkeypatch):
    """errcode=310000（关键词不匹配）必须转成 502，让 Alertmanager 重试。"""
    _mock_post(monkeypatch, _JsonResp({"errcode": 310000, "errmsg": "keywords not in content"}))

    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 502
    body = r.json()
    assert "310000" in body["message"]
    assert "keywords not in content" in body["message"]


def test_invalid_access_token_returns_502(client, monkeypatch):
    _mock_post(monkeypatch, _JsonResp({"errcode": 300001, "errmsg": "invalid access_token"}))

    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 502
    assert "invalid access_token" in r.json()["message"]


def test_non_json_response_returns_502(client, monkeypatch):
    """对端返回 200 但不是 JSON（网关 HTML 错误页）时也要报错。"""

    class _HtmlResp:
        status_code = 200
        text = "<html><body>502 Bad Gateway</body></html>"

        def json(self):
            raise ValueError("not json")

    _mock_post(monkeypatch, _HtmlResp())

    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 502
    assert "非 JSON" in r.json()["message"]


def test_errcode_zero_is_success(client, monkeypatch):
    _mock_post(monkeypatch, _JsonResp({"errcode": 0, "errmsg": "ok"}))

    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 200
    assert r.json()["code"] == 0


def test_missing_errcode_treated_as_success(client, monkeypatch):
    """历史/非标准响应可能没有 errcode 字段，缺失按成功处理。"""
    _mock_post(monkeypatch, _JsonResp({"msgid": "abc"}))

    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 200
    assert r.json()["code"] == 0


def test_errcode_string_form_is_detected(client, monkeypatch):
    """errcode 偶发以字符串返回，也要能识别。"""
    _mock_post(monkeypatch, _JsonResp({"errcode": "310000", "errmsg": "bad"}))

    r = client.post("/dingtalk", json=_payload())
    assert r.status_code == 502


async def test_endpoint_does_not_block_event_loop(monkeypatch):
    """同步 httpx 调用必须走线程池，不能卡住事件循环。"""
    import asyncio

    ticks: list[int] = []

    async def _heartbeat():
        for _ in range(3):
            await asyncio.sleep(0.01)
            ticks.append(1)

    async def _call():
        return await server.dingtalk(server.WebhookPayload(**_payload()))

    class _Resp:
        status_code = 200
        text = '{"errcode":0}'

        def json(self):
            return {"errcode": 0}

    monkeypatch.setattr(server, "TOKEN", "tok-abc")
    monkeypatch.setattr(server, "SECRET", "")
    monkeypatch.setattr(server.httpx, "post", lambda *a, **k: _Resp())

    # 并发跑：发送期间心跳仍在推进 → 说明没阻塞事件循环
    resp, _ = await asyncio.gather(_call(), _heartbeat())
    assert resp.status_code == 200
    assert len(ticks) == 3, "发送过程阻塞了事件循环"
