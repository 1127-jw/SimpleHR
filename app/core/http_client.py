"""全局共享的 ``httpx.AsyncClient``。
这里复用一个 client，生命周期由 FastAPI lifespan 管理：

    # app/main.py
    await close_http_client()   # 关闭时

注意：**不要**在请求处理里 close 它，也不要跨事件循环复用。
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import httpx

from app.core.metrics import EXT_REQUEST_DURATION, EXT_REQUEST_TOTAL

# 连接池参数：并发上限远大于单 worker 的数据库连接数，够用即可
_DEFAULT_LIMITS = httpx.Limits(max_connections=50, max_keepalive_connections=10)
_DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

# 用字符串前向引用：InstrumentedClient 定义在本文件后面
_client: "InstrumentedClient | None" = None


def _service_from_url(url) -> str:
    """从 URL 推导低基数的 service 标签（域名，去掉 www. 和 TLD）。

    例：``https://maas.qianwenaiapi.com/...`` -> ``maas-qianwenaiapi``
    只在没有显式传 ``service=`` 时使用；域名种类有限，不会撑爆基数。
    """
    host = urlparse(str(url)).hostname or "unknown"
    host = host[4:] if host.startswith("www.") else host
    parts = [p for p in host.split(".") if p]
    # 去掉最后一段 TLD（com/cn/net...），保留有辨识度的部分
    if len(parts) > 1:
        parts = parts[:-1]
    return "-".join(parts)[:64] or "unknown"


def record_external_call(service: str, start: float, ok: bool) -> None:
    """记录一次外部调用（成功/失败 + 耗时），**同步**函数。

    公开出来是给**不走这个 client** 的外部调用用的
    （目前只有 LLM：``ChatOpenAI`` 用 openai SDK 自带的 httpx，拦不到）。
    """
    result = "ok" if ok else "error"
    EXT_REQUEST_TOTAL.labels(service=service, result=result).inc()
    EXT_REQUEST_DURATION.labels(service=service).observe(time.perf_counter() - start)


def _is_success_status(status_code: int) -> bool:
    """2xx/3xx 视为成功；4xx/5xx 必须记成 error。

    httpx 默认不对 4xx/5xx 抛异常（要显式 ``raise_for_status()``），
    所以只看「有没有抛异常」会把外部服务的错误响应统计成成功。
    """
    return 200 <= status_code < 400


class _InstrumentedStream:
    """包一层，让 ``client.stream()`` 也能记上指标。"""

    def __init__(self, cm, service: str):
        """

        :param cm: client.stream()
        :param service: 服务名
        """
        self._cm = cm
        self._service = service
        self._start = time.perf_counter()
        self._response: httpx.Response | None = None

    async def __aenter__(self):
        self._response = await self._cm.__aenter__()
        return self._response

    async def __aexit__(self, exc_type, exc, tb):
        """

        :param exc_type:异常的类型（class）
        :param exc:异常的实例（value）
        :param tb:异常的** traceback 对象
        :return:
        """
        try:
            return await self._cm.__aexit__(exc_type, exc, tb)
        finally:
            status = getattr(self._response, "status_code", None)
            ok = exc_type is None and (status is None or _is_success_status(status))
            record_external_call(self._service, self._start, ok)


class InstrumentedClient:
    """``httpx.AsyncClient`` 的透明代理：只拦「发请求」，其余属性照常转发。

    这样所有调用方（OCR / 钉钉 / OCR 云 / LLM）无需改动，
    外部调用指标自动覆盖。测试里 monkeypatch ``get_http_client`` 也不受影响。

    用法与 ``httpx.AsyncClient`` 完全一致，额外支持 ``service=`` 关键字：

        await get_http_client().get(url, service="dashscope")

    不传 ``service`` 时按 URL 域名推导。
    """

    def __init__(self, client: httpx.AsyncClient):
        object.__setattr__(self, "_client", client)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_client"), name)

    # ---------- 发请求的统一入口 ----------
    # ⚠️ ``service`` 必须显式声明（而不是只从 kwargs 里 pop）：
    #    get_http_client() 返回的是本类，若只靠 **kwargs 接收，
    #    类型检查器（Pylance/PyCharm/mypy）看不到这个参数，
    #    会在每个调用点报「意外实参 service」。
    async def request(
        self,
        method: str,
        url,
        *,
        service: str | None = None,
        **kwargs,
    ):
        resolved = service or _service_from_url(url)
        start = time.perf_counter()
        try:
            resp = await self._client.request(method, url, **kwargs)
        except Exception:
            record_external_call(resolved, start, ok=False)
            raise
        # ⚠️ 必须在 try 外面判断状态码：异常分支已经 return/raise 了。
        #    只记「没抛异常」会把外部服务的 4xx/5xx 全算成成功。
        record_external_call(resolved, start, ok=_is_success_status(resp.status_code))
        return resp

    async def get(self, url, *, service: str | None = None, **kwargs):
        return await self.request("GET", url, service=service, **kwargs)

    async def post(self, url, *, service: str | None = None, **kwargs):
        return await self.request("POST", url, service=service, **kwargs)

    async def put(self, url, *, service: str | None = None, **kwargs):
        return await self.request("PUT", url, service=service, **kwargs)

    async def patch(self, url, *, service: str | None = None, **kwargs):
        return await self.request("PATCH", url, service=service, **kwargs)

    async def delete(self, url, *, service: str | None = None, **kwargs):
        return await self.request("DELETE", url, service=service, **kwargs)

    async def head(self, url, *, service: str | None = None, **kwargs):
        return await self.request("HEAD", url, service=service, **kwargs)

    async def options(self, url, *, service: str | None = None, **kwargs):
        return await self.request("OPTIONS", url, service=service, **kwargs)

    def stream(
        self,
        method: str,
        url,
        *,
        service: str | None = None,
        **kwargs,
    ):
        resolved = service or _service_from_url(url)
        return _InstrumentedStream(
            self._client.stream(method, url, **kwargs), resolved
        )


def get_http_client() -> "InstrumentedClient":
    """返回全局复用的 client（懒创建，已加指标埋点）。

    返回类型标成本类而不是 ``httpx.AsyncClient``：
    这样调用方写 ``service=`` 时类型检查器不会误报「意外实参」，
    同时 IDE 仍能补全 httpx 的全部参数（靠 ``__getattr__`` 转发 + ``**kwargs``）。
    """
    global _client
    if _client is None or _client.is_closed:
        _client = InstrumentedClient(
            httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, limits=_DEFAULT_LIMITS)
        )
    return _client


async def close_http_client() -> None:
    """关闭全局 client（应用退出时调用）。"""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None
