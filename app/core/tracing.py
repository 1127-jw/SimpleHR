"""OpenTelemetry 链路追踪。

设计要点：

* **采样**：生产 ``ParentBased(TraceIDRatioBased(0.1))``（跟随上游决定）；
  ``DEBUG=True`` 时 ``AlwaysOnSample``（本地排查要全量）。
* **FastAPI 自动埋点**：由 ``opentelemetry-instrumentation-fastapi`` 完成，
  无需改路由代码。
* **日志打通**：``trace_id`` / ``span_id`` 注入每条日志（见 ``logging_config``），
  实现「日志里点 trace_id → Tempo 看整条链」。

环境变量 / 配置：

    TRACE_ENABLED=true
    OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4318      # Alloy 的 OTLP/HTTP 端口
    TRACE_SAMPLE_RATE=0.1
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

_provider = None          # TracerProvider 实例（未启用时为非记录实现）
_initialised = False
_enabled = False


def _build_resource(service_name: str, environment: str, version: str):
    from opentelemetry.sdk.resources import Resource

    return Resource.create(
        {
            "service.name": service_name,
            "service.version": version,
            "deployment.environment": environment,
            "telemetry.sdk.language": "python",
        }
    )


def is_enabled(settings) -> bool:
    """是否启用真实导出。缺 endpoint 视为未启用（避免误配成打本机）。"""
    return bool(getattr(settings, "TRACE_ENABLED", False)) and bool(
        getattr(settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "") or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    )


def init_tracing(app, settings) -> bool:
    """初始化链路追踪并对 FastAPI 自动埋点。
    Returns:
        True 表示已启用真实导出；False 表示未启用（只装非记录 provider）。
    幂等：重复调用直接返回上次结果。
    """
    # _provider: 全局 TracerProvider 实例
    # _initialised: 标记是否已初始化，防止重复埋点
    # _enabled: 标记当前追踪是否处于真实启用状态
    global _provider, _initialised, _enabled
    # 【幂等性保护】
    if _initialised:
        return _enabled

    _initialised = True
    # 检查配置开关和 endpoint 是否齐备
    _enabled = is_enabled(settings)

    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import (
        ALWAYS_OFF,           # 永不采样
        ALWAYS_ON,            # 全量采样
        ParentBased,          # 基于父级上下文的采样器（保证分布式链路不断裂）
        TraceIdRatioBased,    # 基于概率的采样器
    )
    # 获取 OTLP 接收端地址
    endpoint = (
        getattr(settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "")
        or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    )
    # 构建资源标识：注入服务名、环境、版本号，用于在可观测性平台中区分服务
    resource = _build_resource(
        service_name=getattr(settings, "SERVICE_NAME", "simplejob-backend"),
        environment=str(getattr(settings, "environment", "production")),
        version=getattr(settings, "SERVICE_VERSION", "unknown"),
    )
    # ==================== 降级策略：未启用追踪 ====================
    if not _enabled:
        # 未配置：用 ALWAYS_OFF，保证 span 创建几乎零成本
        _provider = TracerProvider(sampler=ALWAYS_OFF, resource=resource)
        trace.set_tracer_provider(_provider)
        logger.info("[tracing] 未启用（TRACE_ENABLED=false 或缺 OTLP endpoint）")
        return False

    # ==================== 生产环境：采样策略配置 ====================
    # 默认采样率为 10%，避免高并发下产生海量数据压垮 Collector
    # 采样器：跟随上游；没有上游时按 TRACE_SAMPLE_RATE
    ratio = float(getattr(settings, "TRACE_SAMPLE_RATE", 0.1))
    # DEBUG 模式下全量采样
    if bool(getattr(settings, "debug", False)):
        sampler = ALWAYS_ON
        logger.info("[tracing] DEBUG 模式：全量采样")
    else:
        # 生产环境核心策略：ParentBased 结合 TraceIdRatioBased
        # 1. 如果请求携带了上游传递的 Trace Context，则遵循上游的采样决定（防止链路断裂产生孤儿 Span）
        # 2. 如果请求是根节点（没有上游），则按照设定的 ratio 进行概率采样
        sampler = ParentBased(TraceIdRatioBased(ratio))
        logger.info("[tracing] 采样率 %s（parent-based）", ratio)

    _provider = TracerProvider(sampler=sampler, resource=resource)

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    # 配置导出端点，OpenTelemetry 规范要求在 endpoint 后拼接 /v1/traces
    exporter = OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces")
    # 使用 BatchSpanProcessor 进行异步批量导出
    # 它在后台维护一个队列和线程，避免网络 I/O 阻塞 FastAPI 的异步事件循环（Event Loop）
    _provider.add_span_processor(BatchSpanProcessor(exporter))
    # 将配置好的 Provider 注册为全局单例
    trace.set_tracer_provider(_provider)

    # FastAPI 自动埋点（ASGI 中间件，覆盖全部路由）
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, tracer_provider=_provider)

    logger.info("[tracing] 已启用，导出到 %s", endpoint)
    return True


def shutdown_tracing() -> None:
    """退出时 flush 并关闭 provider（避免尾部 span 丢失）。"""
    global _provider
    if _provider is None:
        return
    try:
        # BatchSpanProcessor 在后台维护一个内存队列，定时批量发送 Span。
        # 如果应用直接退出，队列中尚未发送的 Span 会随进程销毁而丢失（即“尾部丢失”问题）。
        # force_flush 会阻塞当前线程，强制将队列中所有待处理的 Span 同步发送给 OTLP Collector。
        # timeout_millis=5000 设置 5 秒超时，防止 Collector 无响应时导致应用无法退出（死锁）。
        _provider.force_flush(timeout_millis=5000)
    except Exception:  # noqa: BLE001 - 关闭路径不应抛错
        # 在应用退出阶段，即使 flush 失败也不应抛出异常阻断停机流程，仅记录警告日志
        logger.warning("[tracing] force_flush 失败", exc_info=True)
    try:
        _provider.shutdown()
    except Exception:  # noqa: BLE001
        pass
    _provider = None


def get_current_span_context():
    """返回当前 span 上下文（未启用时为 None）。"""
    try:
        from opentelemetry import trace

        return trace.get_current_span().get_span_context()
    except Exception:  # noqa: BLE001
        return None


def get_trace_ids() -> tuple[str, str]:
    """给日志格式化用：返回 ``(trace_id, span_id)``，无链路时都是 ``"-"``。
    """
    ctx = get_current_span_context()
    if ctx is None or not ctx.is_valid:
        return "-", "-"
    return format(ctx.trace_id, "032x"), format(ctx.span_id, "016x")
