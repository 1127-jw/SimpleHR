"""gunicorn 配置：多进程部署时由主进程（master）统一接管日志。

用法：
    gunicorn app.main:app -c gunicorn.conf.py

配置项（全部可用环境变量覆盖）：
    GUNICORN_BIND            监听地址，默认 127.0.0.1:8000
    GUNICORN_WORKERS         worker 数，默认 1（受邮件机器人长连接约束）
    GUNICORN_ACCESS_LOG      访问日志路径，默认 logs/access.log
    GUNICORN_ERROR_LOG       错误日志路径，默认 logs/error.log
    GUNICORN_TIMEOUT         单请求超时（秒），默认 60
"""
import os

worker_class = "uvicorn_worker.UvicornWorker"
bind = os.getenv("GUNICORN_BIND", "127.0.0.1:8000")

# 受邮件机器人约束，默认单 worker；拆分邮件机器人后可按需调大
workers = int(os.getenv("GUNICORN_WORKERS", "1"))

# 不需要 preload：when_ready 会在 master 里 import 日志模块，
# worker fork 后通过 sys.modules 继承同一份模块状态（含共享队列引用）。
preload_app = False

timeout = int(os.getenv("GUNICORN_TIMEOUT", "60"))
graceful_timeout = 60
keepalive = 5

# 日志路径走环境变量，避免把部署机绝对路径写死在仓库里
accesslog = os.getenv("GUNICORN_ACCESS_LOG", "logs/access.log")
errorlog = os.getenv("GUNICORN_ERROR_LOG", "logs/error.log")
loglevel = "info"

limit_request_line = 4094
limit_request_field_size = 8190
limit_request_file = 100


def when_ready(server):
    """master 进程在 fork worker 之前执行：建立共享日志队列 + 日志监听进程。"""
    from app.core.logging_config import bootstrap_logging

    bootstrap_logging()
    _init_prometheus_multiproc_dir()


def _init_prometheus_multiproc_dir():
    """多 worker 下为 prometheus_client 准备聚合目录。

    仅在设置了 ``PROMETHEUS_MULTIPROC_DIR`` 时动作（单 worker 默认不设，
    因此对现状零影响）。prometheus_client 要求该目录**预先存在且可写**，
    否则 worker 一 set() 就报错。

    目录里每个 worker 会写一个以 pid 命名的文件；异常退出会留下「幽灵文件」，
    由 ``worker_exit`` 钩子主动清理（见下），不要只依赖定期扫描。
    """
    import os

    path = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if not path:
        return
    os.makedirs(path, exist_ok=True)


def worker_exit(server, worker):
    """worker 进程退出时清掉自己的 prometheus 多进程指标文件。

    多进程模式下 ``multiprocess_mode`` 的 Gauge 每个 worker 各写一份
    ``gauge_<pid>_*.db``。worker 被杀（超时 / 部署替换）时来不及清理，
    残留文件会让聚合值一直带上「死进程」的数字——``CandidateStuckProcessing``
    这类绝对值告警就会长期卡在旧读数上。
    """
    try:
        from prometheus_client.multiprocess import mark_process_dead

        mark_process_dead(worker.pid)
    except Exception:  # noqa: BLE001 - 清理失败不该拖住退出流程
        pass


def on_exit(server):
    """master 进程退出：让监听进程排空队列后退出。"""
    from app.core.logging_config import stop_logging_server

    stop_logging_server()
