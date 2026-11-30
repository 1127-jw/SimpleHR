"""LangGraph 节点的异常处理基础设施。

提供 ``node_error_wrapper`` 装饰器：加在节点函数上，把 ``BusinessException``
转为错误状态返回，让状态图继续流转到 error 节点；``ExternalServiceError``
则继续向上传播，由外层捕获。

用法（在节点函数上直接使用装饰器）::

    # screening_node.py
    @node_error_wrapper
    async def screening_node(state: CandidateRecruitmentState) -> dict:
        ...

然后正常注册到状态图::

    graph.add_node("screening", screening_node)

错误终结点节点在 ``candidate_nodes/error_node.py``。
"""
import logging
import time
from functools import wraps
from typing import Awaitable, Callable

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

logger = logging.getLogger(__name__)

tracer = trace.get_tracer("simplejob.workflow")

from app.core.metrics import (
    WORKFLOW_NODE_DURATION,
    WORKFLOW_NODE_FAIL_TOTAL,
    WORKFLOW_STAGE_TOTAL,
)
from app.workflow.candidate_state import CandidateRecruitmentState
from app.core.exceptions import AppException, BusinessException, ExternalServiceError


def node_error_wrapper(
    node_func: Callable[[CandidateRecruitmentState], Awaitable[dict]],
) -> Callable[[CandidateRecruitmentState], Awaitable[dict]]:
    """节点函数装饰器。

    - 捕获 ``BusinessException`` 及其子类 → 返回错误状态 dict，让状态图流转到 error 节点。
    - ``ExternalServiceError`` 及其子类 → 不捕获，继续向上传播。
    - 其他未知异常 → 包装为 ``AppException`` 后向上传播（防御性处理）。

    顺带做两件事（都在节点这一层，本来就要调用它）：

    * **指标**：``WORKFLOW_NODE_DURATION`` / ``_FAIL_TOTAL`` / ``WORKFLOW_STAGE_TOTAL``
    * **链路**：每个节点一个 ``langgraph:<节点名>`` span，挂在请求的
      ``BackgroundTask run_candidate_agent`` 之下；失败时写入异常与 ERROR 状态。
      这样在 Tempo 里能直接看到「图走到哪一步、哪一步慢/挂了」。

    直接用在节点函数上::

        @node_error_wrapper
        async def scoring_node(state: CandidateRecruitmentState) -> dict:
            ...
    """

    @wraps(node_func)
    async def wrapped(state: CandidateRecruitmentState) -> dict:
        stage = str(state.get("current_stage") or "unknown")
        candidate_id = state["candidate"].id
        start = time.perf_counter()

        with tracer.start_as_current_span(
            f"langgraph:{node_func.__name__}",
            attributes={"candidate.id": candidate_id, "stage": stage},
        ) as span:
            try:
                result = await node_func(state)
                WORKFLOW_STAGE_TOTAL.labels(stage=stage, result="ok").inc()
                return result
            except BusinessException as e:
                logger.warning(
                    "[error_wrap] %s BusinessException: %s (code=%s) | "
                    "candidate_id=%s | routing to error node",
                    node_func.__name__, e.message, e.code, candidate_id,
                )
                span.record_exception(e)
                span.set_status(Status(StatusCode.ERROR, e.message))
                WORKFLOW_NODE_FAIL_TOTAL.labels(node=node_func.__name__).inc()
                WORKFLOW_STAGE_TOTAL.labels(stage=stage, result="error").inc()
                return {
                    "current_stage": "error",
                    "error_occurred": True,
                    "error_message": e.message,
                    "error_stage": stage,
                }
            except ExternalServiceError as e:
                # 外部服务异常要冒泡给 TimeoutSweepManager 重试；
                # 先把异常记进 span，免得链路上看不到原因。
                span.record_exception(e)
                span.set_status(Status(StatusCode.ERROR, e.message))
                raise
            except Exception as e:
                logger.error(
                    "[error_wrap] %s unexpected exception | candidate_id=%s",
                    node_func.__name__, candidate_id,
                    exc_info=True,
                )
                span.record_exception(e)
                span.set_status(Status(StatusCode.ERROR, str(e)))
                WORKFLOW_NODE_FAIL_TOTAL.labels(node=node_func.__name__).inc()
                WORKFLOW_STAGE_TOTAL.labels(stage=stage, result="error").inc()
                raise AppException(
                    f"节点 {node_func.__name__} 未知异常: {e}"
                ) from e
            finally:
                WORKFLOW_NODE_DURATION.labels(node=node_func.__name__).observe(
                    time.perf_counter() - start
                )

    return wrapped
