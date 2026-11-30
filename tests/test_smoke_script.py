"""``scripts/ci/smoke.py`` 的回归测试（用 MockTransport，不需要真应用）。

起因：smoke.py 里写过 ``client.get("/", base_url=BASE_URL)``，而 ``base_url``
是 ``httpx.Client`` 的**构造参数**。这行在任何 httpx 上都会 TypeError，
但脚本从不被测试覆盖，直到 CI 冒烟才炸。这里把它锁死。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import httpx
import pytest

SMOKE_PATH = (
    Path(__file__).resolve().parents[1] / "scripts/ci/smoke.py"
)

# 在任何 monkeypatch 之前抓住真正的 httpx.Client（见 _install_client 注释）
_REAL_CLIENT = httpx.Client


def _load_smoke():
    spec = importlib.util.spec_from_file_location("smoke_script", SMOKE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _handler(request: httpx.Request) -> httpx.Response:
    """按 smoke.py 的期望返回响应。"""
    path = request.url.path
    if path == "/":
        return httpx.Response(200, json={"message": "Hello World"})
    if path == "/api/user/token":
        return httpx.Response(200, json={"access_token": "fake-token"})
    if path == "/api/user/me":
        return httpx.Response(200, json={"id": "u1"})
    if path == "/api/position/list":
        return httpx.Response(200, json={"items": []})
    if path == "/api/candidate/list":
        return httpx.Response(200, json={"items": []})
    if path == "/api/candidate/candidate/7d":
        return httpx.Response(
            200, json=[{"day": f"d{i}", "count": 0} for i in range(7)]
        )
    return httpx.Response(404, json={"detail": "unexpected path"})


def _install_client(monkeypatch, module, handler) -> None:
    """把 smoke 模块用的 httpx.Client 换成走 MockTransport 的版本。

    注意：``module.httpx`` 就是全局 httpx 模块，直接替换 ``Client`` 会让
    工厂函数递归调用自己——所以必须持有**原始** Client 的引用。
    """

    def factory(**kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        return _REAL_CLIENT(**kwargs)

    monkeypatch.setattr(module.httpx, "Client", factory)


@pytest.fixture
def smoke(monkeypatch):
    module = _load_smoke()
    _install_client(monkeypatch, module, _handler)
    return module


def test_smoke_passes_against_mock_app(smoke):
    assert smoke.main() == 0


def test_smoke_does_not_pass_per_request_base_url():
    """源码层面锁死：``base_url`` 只能出现在 Client 构造函数里。

    用 AST 判断而不是字符串匹配——注释里提到这个坑不算违规。
    """
    import ast

    src = SMOKE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)

    request_methods = {"get", "post", "put", "patch", "delete", "request", "stream"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in request_methods:
            for kw in node.keywords:
                assert kw.arg != "base_url", (
                    f"第 {node.lineno} 行：{name}() 不能传 base_url，"
                    "它是 httpx.Client 的构造参数"
                )

    # 构造函数必须给 base_url
    assert "base_url=BASE_URL" in src


def test_smoke_fails_when_root_not_ok(smoke, monkeypatch):
    def boom(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server error")

    _install_client(monkeypatch, smoke, boom)
    with pytest.raises(SystemExit):
        smoke.main()


def test_smoke_fails_when_7d_returns_wrong_shape(smoke, monkeypatch):
    def bad(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, json={"message": "Hello World"})
        if request.url.path == "/api/user/token":
            return httpx.Response(200, json={"access_token": "t"})
        if request.url.path == "/api/candidate/candidate/7d":
            return httpx.Response(200, json=[{"day": "d0"}])   # 只有 1 条
        return httpx.Response(200, json={})

    _install_client(monkeypatch, smoke, bad)
    with pytest.raises(SystemExit):
        smoke.main()


def test_smoke_module_importable():
    """脚本必须能被 import（否则测试/工具链用不了）。"""
    assert _load_smoke() is not None


def test_smoke_file_exists():
    assert SMOKE_PATH.exists(), f"找不到 {SMOKE_PATH}"
