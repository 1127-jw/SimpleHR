#!/bin/sh
# 合成监控循环：每 SYNTHETICS_INTERVAL_SECONDS（默认 300s）拨测一次。
#
# 为什么用 shell 循环而不是 cron：镜像基于 python:3.13-slim，不带 cron，
# 装 crond 会多一层需要维护的包；而这条链路只需要「定时跑一个脚本」。
#
# 退出策略：脚本内部已把探测失败记成指标（pushgateway），所以这里**不因为
# 单次探测失败就退出容器**——否则探针本身就变成了新的单点故障。
set -u

INTERVAL="${SYNTHETICS_INTERVAL_SECONDS:-300}"

echo "[synthetics-loop] start, interval=${INTERVAL}s, base=${SMOKE_BASE_URL:-http://127.0.0.1:8000}"

while true; do
    echo "[synthetics-loop] $(date '+%F %T') run"
    if ! uv run python scripts/ci/synthetics.py; then
        # 指标已经推上去了（SyntheticProbeFailing 会响）；这里只是留痕
        echo "[synthetics-loop] $(date '+%F %T') probe failed (metrics pushed)"
    fi
    sleep "$INTERVAL"
done
