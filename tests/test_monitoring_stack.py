"""阶段三 / 四 监控栈部署产物校验。

只验证「配置文件本身是否自洽」，不启动容器：
* 各 YAML / JSON 能解析，关键字段正确
* Alloy 的 River 配置包含必要组件、花括号配平
* **Alloy 的正则真的能匹配本项目实际的日志行**（避免上线才发现抽不出标签）
* Loki 规则里的每条 LogQL 都能被解析出告警名
* 应用侧日志格式带 trace_id / span_id（阶段四打通日志与链路）
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"

EXPECTED_FILES = [
    "deploy/loki/loki-config.yml",
    "deploy/loki/alloy.alloy",
    "deploy/loki/rules/simplejob.yaml",
    "deploy/grafana/provisioning/datasources/prometheus.yml",
    "deploy/grafana/provisioning/datasources/loki.yml",
    "deploy/grafana/provisioning/datasources/tempo.yml",
    "deploy/grafana/provisioning/dashboards/default.yml",
    "deploy/grafana/dashboards/simplejob-overview.json",
    "deploy/tempo/tempo-config.yml",
]


def _load_yaml(rel: str):
    return yaml.safe_load((ROOT / rel).read_text(encoding="utf-8"))


# ==================== 文件存在性 ====================

def test_all_phase3_4_files_exist():
    missing = [f for f in EXPECTED_FILES if not (ROOT / f).exists()]
    assert not missing, f"缺少部署文件: {missing}"


# ==================== docker-compose ====================

def test_compose_enables_phase3_and_phase4_services():
    cfg = _load_yaml("deploy/docker-compose.monitoring.yml")
    svcs = cfg["services"]

    for name in ("loki", "alloy", "grafana", "tempo"):
        assert name in svcs, f"监控编排里缺少 {name} 服务"

    assert svcs["loki"]["image"].startswith("grafana/loki:")
    assert svcs["alloy"]["image"].startswith("grafana/alloy:")
    assert svcs["grafana"]["image"].startswith("grafana/grafana:")
    assert svcs["tempo"]["image"].startswith("grafana/tempo:")

    # Alloy 必须挂到日志目录，否则读不到任何东西
    alloy_vols = "\n".join(svcs["alloy"]["volumes"])
    assert "/var/log/simplejob" in alloy_vols
    assert "../logs" in alloy_vols

    # Alloy 不能再用 Promtail
    assert "promtail" not in json.dumps(cfg), "Promtail 已 EOL，不应再出现在编排里"

    for vol in ("loki_data", "grafana_data"):
        assert vol in cfg.get("volumes", {}), f"缺少卷 {vol}"


def test_exporters_folded_into_alloy():
    """postgres/redis/blackbox 三个无状态 exporter 内嵌进 Alloy。

    收益：少 3 个容器；存储与告警规则仍留在 Prometheus。
    node-exporter / pushgateway 保持独立（前者要宿主机视角，后者语义特殊）。
    """
    cfg = _load_yaml("deploy/docker-compose.monitoring.yml")
    svcs = cfg["services"]

    for gone in ("postgres-exporter", "redis-exporter", "blackbox-exporter"):
        assert gone not in svcs, f"{gone} 应已内嵌进 Alloy"
    for kept in ("node-exporter", "pushgateway", "prometheus"):
        assert kept in svcs, f"{kept} 应保留为独立服务"

    # Prometheus 必须开 remote-write receiver，否则 Alloy 送不进来
    cmd = " ".join(svcs["prometheus"]["command"])
    assert "--web.remote-write-receiver" in cmd

    # Alloy 要能读到 blackbox 模块定义和 PG 连接串
    alloy_vols = "\n".join(svcs["alloy"]["volumes"])
    assert "/etc/alloy/blackbox.yml" in alloy_vols
    assert "/etc/alloy/secrets" in alloy_vols


def test_prometheus_no_longer_scrapes_folded_exporters():
    """交给 Alloy 的三个 job 必须从 Prometheus 配置里删掉，否则重复采集。"""
    cfg = _load_yaml("deploy/prometheus/prometheus.yml")
    jobs = [j["job_name"] for j in cfg["scrape_configs"]]

    assert "simplejob" in jobs
    assert "node" in jobs
    assert "pushgateway" in jobs
    for gone in ("postgres", "redis", "blackbox"):
        assert gone not in jobs, f"Alloy 已在采 {gone}，Prometheus 不该再抓"


def test_tail_sampling_is_wired_between_receiver_and_exporter():
    """尾部采样必须串在 receiver 与 exporter 之间，否则等于没配。

    多条 policy 是 OR：出错 / 慢请求任一命中即整条保留。
    """
    text = (ROOT / "deploy/loki/alloy.alloy").read_text(encoding="utf-8")

    assert 'otelcol.processor.tail_sampling "default"' in text
    assert 'type = "status_code"' in text
    assert 'status_codes = ["ERROR"]' in text
    assert 'type = "latency"' in text
    assert 'threshold = "1s"' in text

    recv_out = text.index('otelcol.receiver.otlp "traces"')
    proc_in = text.index("otelcol.processor.tail_sampling.default.input")
    proc_out = text.index("otelcol.exporter.otlphttp.tempo.input")
    assert recv_out < proc_in < proc_out, (
        "链路顺序必须是 receiver → tail_sampling → tempo exporter"
    )


def test_monitoring_services_bind_to_loopback_by_default():
    """监控服务一律默认绑回环，避免指标/日志/Grafana 被公网读到。

    前端全站没配 TLS，对外暴露 Grafana 等于明文传密码；
    指标含 QPS / 错误率 / 候选人分布，日志含 request_id 与用户操作。
    """
    cfg = _load_yaml("deploy/docker-compose.monitoring.yml")

    for name in ("prometheus", "alertmanager", "loki", "grafana"):
        ports = cfg["services"][name].get("ports", [])
        assert ports, f"{name} 没有端口映射"
        binding = ports[0].split(":")[0]
        assert "127.0.0.1" in binding or "${MONITORING_BIND" in ports[0], (
            f"{name} 默认绑定到了非回环地址：{ports[0]}"
        )

    # Grafana 必须关闭自助注册，且不要外泄头像请求
    env = " ".join(
        f"{k}={v}" for k, v in cfg["services"]["grafana"].get("environment", {}).items()
    )
    assert "GF_USERS_ALLOW_SIGN_UP=false" in env
    assert "GF_SECURITY_DISABLE_GRAVATAR=true" in env


def test_alloy_collects_metrics_via_remote_write():
    text = (ROOT / "deploy/loki/alloy.alloy").read_text(encoding="utf-8")

    for component in (
        'prometheus.exporter.postgres "default"',
        'prometheus.exporter.redis "default"',
        'prometheus.exporter.blackbox "default"',
        'discovery.relabel "blackbox"',
        'prometheus.scrape "postgres"',
        'prometheus.scrape "redis"',
        'prometheus.scrape "blackbox"',
        'prometheus.remote_write "prometheus"',
    ):
        assert component in text, f"Alloy 配置缺少: {component}"

    assert "http://prometheus:9090/api/v1/write" in text
    # 连接串不能硬编码在配置仓库里（含口令）——注释里的生成命令除外
    code_only = "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("//")
    )
    assert 'local.file "pg_dsn"' in code_only
    assert "postgresql://" not in code_only, "DB 连接串不应明文写进配置"
    assert "${DB_PASSWORD}" not in code_only


# ==================== Alloy（River） ====================

def test_alloy_config_has_required_components():
    text = (ROOT / "deploy/loki/alloy.alloy").read_text(encoding="utf-8")

    for component in (
        'local.file_match "simplejob"',
        'loki.source.file "simplejob"',
        'loki.process "simplejob"',
        'loki.write "default"',
        'otelcol.receiver.otlp',
        'otelcol.exporter.otlphttp',
    ):
        assert component in text, f"Alloy 配置缺少组件: {component}"

    assert text.count("{") == text.count("}"), "Alloy 配置花括号不配平"


def test_alloy_regex_matches_real_log_lines():
    """Alloy 的 stage.regex 必须能解析本项目实际的日志格式。

    这是最容易翻车的地方：日志格式改了但采集配置没跟着改 →
    日志进得去，但 request_id / trace_id 抽不出来，白搭。
    """
    text = (ROOT / "deploy/loki/alloy.alloy").read_text(encoding="utf-8")
    m = re.search(r'stage\.regex\s*\{\s*expression\s*=\s*"([^"]*)"', text, re.S)
    assert m, "找不到 stage.regex 的 expression"
    pattern = m.group(1).replace("\\\\", "\\")   # River 的 \\ 转义还原成 \
    rx = re.compile(pattern)

    samples = [
        # 普通请求日志（未启用追踪时 trace/span 为 "-"）
        "2026-11-24 19:30:00 | INFO     | app.main:create_app:42 | "
        "asyncio-1 | req=abc123 | trace=- span=- | 启动完成",
        # 带真实链路的日志
        "2026-11-24 19:30:01 | ERROR    | app.routers.user_router:login:84 | "
        "asyncio-1 | req=f00d | trace=0af7651916cd43dd8448eb211c80319c "
        "span=b7ad6b7169203331 | 登录失败",
    ]

    for line in samples:
        matched = rx.match(line)
        assert matched, f"Alloy 正则匹配不上日志行:\n  {line}\n  pattern={pattern}"
        assert matched.group("request_id") in {"abc123", "f00d"}
        assert matched.group("level") in {"INFO", "ERROR"}
        assert matched.group("ts") == "2026-11-24 19:30:00" or matched.group("ts").startswith(
            "2026-11-24 19:30:0"
        )


# ==================== Loki ====================

def test_loki_config_shape():
    cfg = _load_yaml("deploy/loki/loki-config.yml")

    assert cfg["auth_enabled"] is False
    assert cfg["server"]["http_listen_port"] == 3100
    assert cfg["common"]["path_prefix"] == "/loki"
    assert cfg["schema_config"]["configs"][0]["store"] == "tsdb"

    ruler = cfg["ruler"]
    assert ruler["alertmanager_url"] == "http://alertmanager:9093"
    assert ruler["storage"]["local"]["directory"] == "/loki/rules"

    assert cfg["limits_config"]["allow_structured_metadata"] is True
    assert cfg["limits_config"]["retention_period"] == "168h"


def test_loki_rules_parseable():
    rules = _load_yaml("deploy/loki/rules/simplejob.yaml")
    group = rules["groups"][0]
    assert group["name"] == "simplejob-logs"

    names = []
    for r in group["rules"]:
        assert r["expr"], f"{r['alert']} 缺表达式"
        assert r["for"], f"{r['alert']} 缺 for"
        assert r["labels"]["severity"] in {"p0", "p1", "p2", "p3"}
        names.append(r["alert"])

    assert "LogErrorSpike" in names
    assert "AuditLoginFailedSpike" in names
    assert "ResumeFileMissingSpike" in names


# ==================== Grafana ====================

def test_datasources_cover_three_backends():
    prom = _load_yaml("deploy/grafana/provisioning/datasources/prometheus.yml")
    loki = _load_yaml("deploy/grafana/provisioning/datasources/loki.yml")
    tempo = _load_yaml("deploy/grafana/provisioning/datasources/tempo.yml")

    assert prom["datasources"][0]["url"] == "http://prometheus:9090"
    assert loki["datasources"][0]["url"] == "http://loki:3100"
    assert tempo["datasources"][0]["url"] == "http://tempo:3200"

    # 日志里点 trace_id 能跳到 Tempo（阶段三/四打通的关键）
    derived = loki["datasources"][0]["jsonData"]["derivedFields"]
    assert any(f["datasourceUid"] == "tempo" for f in derived)


def test_dashboard_is_valid_and_has_expected_panels():
    dash = json.loads(
        (ROOT / "deploy/grafana/dashboards/simplejob-overview.json").read_text(encoding="utf-8")
    )
    assert dash["uid"] == "simplejob-overview"
    assert dash["panels"], "看板没有面板"

    types = {p["type"] for p in dash["panels"]}
    assert {"timeseries", "stat", "logs"} <= types, f"面板类型不足: {types}"

    titles = " ".join(p["title"] for p in dash["panels"])
    for kw in ("请求速率", "5xx", "P95", "后台任务", "日志"):
        assert kw in titles, f"看板缺少关键面板: {kw}"

    # 每个面板都要有 datasource 和 target
    for p in dash["panels"]:
        assert p.get("datasource"), f"面板 {p['title']} 没有数据源"
        assert p.get("targets"), f"面板 {p['title']} 没有查询"


def test_dashboard_provider_points_to_mounted_dir():
    prov = _load_yaml("deploy/grafana/provisioning/dashboards/default.yml")
    opts = prov["providers"][0]["options"]
    assert opts["path"] == "/var/lib/grafana/dashboards"


# ==================== Tempo ====================

def test_tempo_config_otlp_receivers():
    cfg = _load_yaml("deploy/tempo/tempo-config.yml")
    receivers = cfg["distributor"]["receivers"]
    assert "otlp" in receivers, "Tempo 未开启 OTLP 接收"
    assert "http" in receivers["otlp"]["protocols"]
    assert "grpc" in receivers["otlp"]["protocols"]
    assert cfg["storage"]["trace"]["backend"] == "local"


# ==================== 应用侧（阶段四打通日志与链路） ====================

def test_log_format_carries_trace_ids():
    from app.core.logging_config import LOG_FORMAT

    assert "%(trace_id)s" in LOG_FORMAT, "日志格式未注入 trace_id（无法从日志跳链路）"
    assert "%(span_id)s" in LOG_FORMAT


def test_tracing_disabled_without_endpoint(monkeypatch):
    import app.core.tracing as tracing

    class _Settings:
        TRACE_ENABLED = True
        OTEL_EXPORTER_OTLP_ENDPOINT = ""
        environment = "production"
        debug = False
        SERVICE_NAME = "simplejob-backend"
        SERVICE_VERSION = "test"

    monkeypatch.setattr(tracing, "_initialised", False)
    monkeypatch.setattr(tracing, "_enabled", False)
    monkeypatch.setattr(tracing, "_provider", None)

    assert tracing.init_tracing(app=None, settings=_Settings()) is False
    assert tracing.get_trace_ids() == ("-", "-")


def test_tracing_enabled_with_endpoint(monkeypatch):
    import fastapi

    import app.core.tracing as tracing

    class _Settings:
        TRACE_ENABLED = True
        OTEL_EXPORTER_OTLP_ENDPOINT = "http://alloy:4318"
        environment = "production"
        debug = False
        SERVICE_NAME = "simplejob-backend"
        SERVICE_VERSION = "test"
        TRACE_SAMPLE_RATE = 0.1

    monkeypatch.setattr(tracing, "_initialised", False)
    monkeypatch.setattr(tracing, "_enabled", False)
    monkeypatch.setattr(tracing, "_provider", None)

    try:
        # 必须是真 FastAPI 实例：FastAPIInstrumentor 会替换 build_middleware_stack
        assert tracing.init_tracing(app=fastapi.FastAPI(), settings=_Settings()) is True
    finally:
        tracing.shutdown_tracing()
