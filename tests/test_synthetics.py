"""阶段五：合成监控与 Runbook 覆盖的回归测试。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _load_script():
    """按路径加载 scripts/ci/synthetics.py（不在包内）。"""
    path = ROOT / "scripts/ci/synthetics.py"
    spec = importlib.util.spec_from_file_location("synthetics", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def synth(monkeypatch):
    m = _load_script()
    pushed: dict = {}

    def fake_push(gateway, job=None, registry=None):
        pushed["gateway"] = gateway
        pushed["job"] = job
        pushed["registry"] = registry

    monkeypatch.setattr(m, "push_to_gateway", fake_push)
    m._failed.clear()
    return m, pushed


# ==================== 脚本行为 ====================

def test_metrics_are_exported_with_expected_names(synth):
    m, _ = synth
    assert m.SUCCESS is not None and m.DURATION is not None and m.LAST_RUN is not None

    body = (ROOT / "scripts/ci/synthetics.py").read_text(encoding="utf-8")
    for name in (
        "simplejob_synthetic_probe_success",
        "simplejob_synthetic_probe_duration_seconds",
        "simplejob_synthetic_last_run_unixtime",
    ):
        assert name in body


def test_failed_probe_is_recorded_not_raised(synth):
    """单个探测失败不能中断后面的检查项——否则后面的指标就缺失了。"""
    m, _ = synth

    class _Resp:
        status_code = 500

    def boom():
        return _Resp()

    m.run("healthz", boom)
    assert m.SUCCESS.labels("healthz")._value.get() == 0.0
    assert "healthz" in m._failed


def test_success_and_4xx_count_as_available(synth):
    """4xx 说明链路通、业务正常拒绝；只有 5xx / 网络异常才算不可用。"""
    m, _ = synth

    class _Resp:
        def __init__(self, code):
            self.status_code = code

    m.run("readyz", lambda: _Resp(200))
    m.run("login", lambda: _Resp(401))
    assert m.SUCCESS.labels("readyz")._value.get() == 1.0
    assert m.SUCCESS.labels("login")._value.get() == 1.0


def test_network_error_marks_failure(synth):
    m, _ = synth

    def boom():
        raise TimeoutError("connection refused")

    m.run("candidate_list", boom)
    assert m.SUCCESS.labels("candidate_list")._value.get() == 0.0


def test_main_pushes_and_returns_zero_on_success(synth, monkeypatch):
    m, pushed = synth

    class _Client:
        def __init__(self, *a, **k):
            self.headers: dict = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **k):
            class _R:
                status_code = 200
            return _R()

        def post(self, *a, **k):
            class _R:
                status_code = 200

                def json(self):
                    return {"access_token": "t"}
            return _R()

    monkeypatch.setattr(m.httpx, "Client", _Client)

    assert m.main() == 0
    assert pushed["job"] == "simplejob-synthetics"
    assert m.LAST_RUN._value.get() > 0


def test_main_returns_nonzero_when_gateway_unreachable(synth, monkeypatch):
    m, _ = synth

    def refuse(*a, **k):
        raise ConnectionError("pushgateway down")

    monkeypatch.setattr(m, "push_to_gateway", refuse)
    # httpx.Client 真实创建也无妨：这里只关心推送失败时的退出码
    assert m.main() == 1


# ==================== 编排与告警 ====================

def test_synthetics_service_in_compose():
    cfg = yaml.safe_load(
        (ROOT / "deploy/docker-compose.monitoring.yml").read_text(encoding="utf-8")
    )
    svc = cfg["services"]["synthetics"]
    assert svc["image"] == "simplejob-app:latest"
    # 依赖后端与 pushgateway，否则会在被拨测对象之前跑
    assert "backend" in svc["depends_on"]
    assert "pushgateway" in svc["depends_on"]


def test_dead_man_switch_and_probe_alerts_exist():
    cfg = yaml.safe_load((ROOT / "deploy/prometheus/alerts.yml").read_text(encoding="utf-8"))
    rules = {r["alert"]: r for g in cfg["groups"] for r in g["rules"]}

    assert "SyntheticProbeFailing" in rules
    assert "MonitoringItselfDown" in rules
    assert rules["SyntheticProbeFailing"]["labels"]["severity"] == "p0"
    assert rules["MonitoringItselfDown"]["labels"]["severity"] == "p0"


# ==================== Runbook 覆盖 ====================

def _alert_names():
    cfg = yaml.safe_load((ROOT / "deploy/prometheus/alerts.yml").read_text(encoding="utf-8"))
    prom = [r["alert"] for g in cfg["groups"] for r in g["rules"]]

    loki = yaml.safe_load((ROOT / "deploy/loki/rules/simplejob.yaml").read_text(encoding="utf-8"))
    log = [r["alert"] for g in loki["groups"] for r in g["rules"]]
    return prom, log


def test_every_alert_is_indexed_in_runbook_readme():
    prom, log = _alert_names()
    readme = (ROOT / "docs/runbook/README.md").read_text(encoding="utf-8")

    missing = [n for n in prom + log if f"`{n}`" not in readme]
    assert not missing, f"Runbook 索引缺少这些告警: {missing}"


def test_every_runbook_annotation_points_to_existing_file():
    cfg = yaml.safe_load((ROOT / "deploy/prometheus/alerts.yml").read_text(encoding="utf-8"))
    paths = {
        r["annotations"]["runbook"]
        for g in cfg["groups"]
        for r in g["rules"]
        if r.get("annotations", {}).get("runbook")
    }
    missing = [p for p in paths if not (ROOT / p).exists()]
    assert not missing, f"Runbook 文件不存在: {missing}"


def test_dashboard_has_synthetics_panel():
    dash = json.loads(
        (ROOT / "deploy/grafana/dashboards/simplejob-overview.json").read_text(encoding="utf-8")
    )
    titles = " ".join(p["title"] for p in dash["panels"])
    assert "合成探测" in titles, "看板未纳入合成探测指标"
