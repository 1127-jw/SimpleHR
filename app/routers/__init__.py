"""路由统一注册入口。

⚠️ 子路由的 import **刻意写在** ``setup_routers()`` **函数内部**。

原因：在模块层写

    from app.routers.xxx_router import router as xxx_router

这个别名会把父包的属性 ``app.routers.xxx_router`` 从「子模块」覆盖成
``APIRouter`` 实例。于是外部

    import app.routers.xxx_router as m      # ❌ m 是 APIRouter，不是模块

会拿到错误的对象（``import ... as`` 走的是属性链，只有属性不存在时才回退
``sys.modules``）。函数内的局部名字不会污染包命名空间，问题从根上消失。

历史：本坑在 ``docs/change2026-11-17.md`` 里已有记录，多处测试用
``sys.modules[...]`` / ``importlib.import_module`` 绕过；那些写法现在可以
简化，但保持原样也无害。
"""
from fastapi import FastAPI

# 业务路由统一前缀：Nginx 只需一条 ``location /api/`` 即可反代全部接口，
# 新增路由时不用再去动反向代理配置。
#
# ⚠️ 健康检查（/healthz /startupz /readyz）与 /metrics **刻意不加前缀**：
#    探针走内网直连 backend（容器 healthcheck、blackbox-exporter），
#    不经过 Nginx；保持短地址也让 curl 探针更简单。
API_PREFIX = "/api"


def setup_routers(app: FastAPI) -> None:
    """注册所有路由。"""
    # 函数内 import：避免别名覆盖 app.routers.<子模块> 属性（见模块 docstring）
    from app.routers.user_router import router as user_router
    from app.routers.position_router import router as position_router
    from app.routers.candidate_router import router as candidate_router
    from app.routers.mail_submission_router import router as mail_submission_router
    from app.routers.mail_review_router import router as mail_review_router
    from app.routers.calendar_router import router as calendar_router
    from app.routers.health_router import router as health_router

    # 健康检查不带业务前缀（探针要短地址、不鉴权）
    app.include_router(health_router)

    for business_router in (
        user_router,
        position_router,
        candidate_router,
        mail_submission_router,
        mail_review_router,
        calendar_router,
    ):
        app.include_router(business_router, prefix=API_PREFIX)
