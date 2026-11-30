#!/usr/bin/env python3
"""合成监控：从**外部视角**拨测核心链路，结果推 Pushgateway 供 Prometheus 告警。

与 ``smoke.py`` 的区别：

* ``smoke.py`` 是**发布前**跑一次，失败就非 0 退出（阻断流水线）；
* 本脚本是**长期周期**运行（每 5 分钟），把每次探测的**成功/耗时**写成指标，
  供 ``SyntheticProbeFailing`` / ``MonitoringItselfDown`` 两条告警使用。

环境变量：

    SMOKE_BASE_URL          被拨测的入口（默认 http://127.0.0.1:8000）
    SMOKE_SEED_EMAIL        登录用账号
    SMOKE_SEED_PASSWORD     登录用密码
    PUSHGATEWAY_URL         默认 http://pushgateway:9091

退出码：全部通过 0，任一失败 1（供容器日志 / 人工排查参考）。
"""
from __future__ import annotations

import os
import sys
import time

import httpx
from prometheus_client import CollectorRegistry, Gauge, push_to_gateway

BASE_URL = os.environ.get("SMOKE_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
API_ROOT = BASE_URL + "/api"
SEED_EMAIL = os.environ.get("SMOKE_SEED_EMAIL", "boss@qq.com")
SEED_PASSWORD = os.environ.get("SMOKE_SEED_PASSWORD", "111111")
GATEWAY = os.environ.get("PUSHGATEWAY_URL", "http://pushgateway:9091")
JOB_NAME = os.environ.get("SYNTHETICS_JOB_NAME", "simplejob-synthetics")

registry = CollectorRegistry()
SUCCESS = Gauge(
    "simplejob_synthetic_probe_success",
    "合成探测是否成功（1=成功，0=失败）",
    ["check"],
    registry=registry,
)
DURATION = Gauge(
    "simplejob_synthetic_probe_duration_seconds",
    "合成探测耗时（秒）",
    ["check"],
    registry=registry,
)
# 死开关用：每次运行都刷新。若循环死了，这个值停止增长，
# MonitoringItselfDown（time() - 它 > 600）就会触发。
LAST_RUN = Gauge(
    "simplejob_synthetic_last_run_unixtime",
    "最近一次合成探测的时间戳（unix 秒）；长时间不更新说明监控自己挂了",
    registry=registry,
)

_failed: list[str] = []


def run(check: str, fn) -> None:
    """执行一次探测并记录指标；失败不抛异常（否则后面的检查项就不跑了）。"""
    start = time.perf_counter()
    ok = 0.0
    try:
        resp = fn()
        # 4xx 说明链路通、业务正常拒绝；5xx / 网络异常才算失败
        if resp.status_code < 500:
            ok = 1.0
        else:
            print(f"[synthetics] {check} → HTTP {resp.status_code}")
    except Exception as e:  # noqa: BLE001 - 探测失败必须被记成指标而不是崩溃
        print(f"[synthetics] {check} 异常: {e}")

    SUCCESS.labels(check).set(ok)
    DURATION.labels(check).set(time.perf_counter() - start)
    if ok == 0.0:
        _failed.append(check)


def main() -> int:
    with httpx.Client(base_url=API_ROOT, timeout=10.0) as c:
        # 探针端点不带 /api 前缀
        run("healthz", lambda: c.get("/healthz", base_url=BASE_URL))
        run("readyz", lambda: c.get("/readyz", base_url=BASE_URL))

        def login():
            r = c.post("/user/token", json={"email": SEED_EMAIL, "password": SEED_PASSWORD})
            token = r.json().get("access_token") if r.status_code < 500 else None
            if token:
                c.headers["Authorization"] = f"Bearer {token}"
            return r

        run("login", login)

        # 下面三个依赖登录态；登录失败时它们必然 401/403（<500，算「链路通」），
        # 所以不会重复报同一故障——真正要抓的是 5xx 与超时。
        run("candidate_list", lambda: c.get("/candidate/list", params={"page": 1, "size": 10}))
        run(
            "candidate_distribution",
            lambda: c.get("/candidate/candidate/distribution"),
        )

    LAST_RUN.set(time.time())

    try:
        push_to_gateway(GATEWAY, job=JOB_NAME, registry=registry)
    except Exception as e:  # noqa: BLE001 - Pushgateway 不可达时不能让循环退出
        print(f"[synthetics] 推送失败（Pushgateway 不可达？）: {e}")
        return 1

    if _failed:
        print(f"❌ 合成探测失败：{_failed}")
        return 1
    print("✅ 合成探测全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
