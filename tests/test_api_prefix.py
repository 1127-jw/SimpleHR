"""业务路由统一 ``/api`` 前缀的回归测试。

背景：Nginx 只需要一条 ``location /api/`` 就能反代全部接口，
前提是后端所有业务路由真的都带 ``/api``。这条约定一旦被破坏
（新增 router 忘了走 ``setup_routers``），反向代理就会静默失效。

⚠️ 健康检查与 /metrics **刻意不带前缀**：探针走内网直连 backend，
不经过 Nginx。

注：FastAPI ≥ 0.116 会把 ``include_router`` 的结果包成 ``_IncludedRouter``
（没有 ``path`` 属性），所以这里统一从 ``app.openapi()["paths"]`` 取真实路径。
"""
from __future__ import annotations


def _openapi_paths() -> set[str]:
    from app.main import app

    return set(app.openapi().get("paths", {}))


def test_business_routes_carry_api_prefix():
    paths = _openapi_paths()

    expected = {
        "/api/user/token",
        "/api/user/me",
        "/api/user/dingtalk/callback",
        "/api/position/list",
        "/api/candidate/list",
        "/api/mail-submissions",
        "/api/mail-reviews",
        "/api/calendar/events",
    }
    missing = expected - paths
    assert not missing, f"以下路由不在 /api 下（或缺前缀）：{sorted(missing)}"


def test_health_and_metrics_stay_unprefixed():
    """探针端点不能加 /api——容器 healthcheck 与 blackbox 都是直连 backend。"""
    paths = _openapi_paths()
    for expected in ("/healthz", "/startupz", "/readyz"):
        assert expected in paths, f"{expected} 不见了"
        assert f"/api{expected}" not in paths


def test_no_business_route_at_root():
    """业务路由不该同时挂在根路径上——否则会出现两套入口，
    任何「按前缀做的限制」都会被绕过。

    例外：健康检查三件套是**刻意**无前缀的（探针直连 backend）。
    """
    paths = _openapi_paths()
    allowed_at_root = {"/", "/healthz", "/readyz", "/startupz"}
    root_level = {
        p for p in paths
        if p not in allowed_at_root and not p.startswith("/api/")
    }
    assert not root_level, f"这些路由不在 /api 下：{sorted(root_level)}"


def test_openapi_docs_moved_under_api():
    """接口文档跟着业务前缀走，避免 Nginx 规则之外再开一个对外入口。"""
    from app.main import app

    assert app.openapi_url == "/api/openapi.json"
    assert app.docs_url == "/api/docs"
    assert app.redoc_url == "/api/redoc"


def test_oauth_token_url_matches_route():
    """OAuth2PasswordBearer 的 tokenUrl 必须与真实路由一致，
    否则 Swagger 的 Authorize 会 404。"""
    from app.core.auth import oauth2_scheme

    # fastapi 把值存在嵌套的 OAuthFlows 里，不同版本层级略有差异
    token_url = (
        oauth2_scheme.model.flows.password.tokenUrl
        if getattr(oauth2_scheme, "model", None) is not None
        else ""
    )
    assert str(token_url).endswith("/api/user/token")
