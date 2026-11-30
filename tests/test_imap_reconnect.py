"""IMAP 连接/重连的非阻塞与超时行为。

回归背景：``ImapClient._reconnect()`` 原本**同步**调用
``imaplib.IMAP4_SSL(...)``——DNS 解析、TCP 建连、TLS 握手全程阻塞事件循环，
且没有任何超时。对端假死（网络黑洞、服务器不响应）时，整个应用的事件循环
被卡住，所有请求都无法处理。

修复后：连接创建走 ``asyncio.to_thread``（不阻塞事件循环），
socket 层有 ``timeout``，外面再包一层 ``asyncio.wait_for`` 兜底。
"""
from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import pytest

from utils.emailbot.imap_client import ImapClient


class _FakeConn:
    """够用的 imaplib 连接替身。"""

    def __init__(self, *args, **kwargs):
        self.init_args = args
        self.init_kwargs = kwargs
        self.state = "AUTH"
        self.logged_in = False
        self.selected: str | None = None
        self.logout_called = False

    def login(self, username, password):
        self.logged_in = True

    def _simple_command(self, *args, **kwargs):
        return "OK", [b""]

    def select(self, mailbox):
        self.selected = mailbox
        self.state = "SELECTED"

    def logout(self):
        self.logout_called = True


def _patch_ssl(return_value=None):
    return patch(
        "utils.emailbot.imap_client.imaplib.IMAP4_SSL",
        return_value=return_value or _FakeConn(),
    )


async def _heartbeat(ticks: list[int], n: int = 3) -> None:
    """事件循环是否还在跑的探针。"""
    for _ in range(n):
        await asyncio.sleep(0.01)
        ticks.append(1)


# ==================== socket 超时透传 ====================

async def test_open_passes_timeout_to_imaplib():
    """超时必须传给底层 imaplib，否则对端假死时线程永久挂起。"""
    client = ImapClient("imap.test", 993, ssl=True, timeout=7.5)

    with _patch_ssl() as mocked:
        await asyncio.to_thread(client._open)

    mocked.assert_called_once_with("imap.test", 993, timeout=7.5)


async def test_open_plain_mode_passes_timeout():
    client = ImapClient("imap.test", 143, ssl=False, timeout=3.0)

    with patch(
        "utils.emailbot.imap_client.imaplib.IMAP4", return_value=_FakeConn()
    ) as mocked:
        await asyncio.to_thread(client._open)

    mocked.assert_called_once_with("imap.test", 143, timeout=3.0)


# ==================== 不阻塞事件循环 ====================

async def test_connect_does_not_block_event_loop():
    """connect() 期间事件循环必须能推进其它任务。"""
    client = ImapClient("imap.test", 993, timeout=5)
    ticks: list[int] = []

    with _patch_ssl():
        await asyncio.gather(client.connect(), _heartbeat(ticks))

    assert len(ticks) == 3, "connect() 阻塞了事件循环"


async def test_reconnect_does_not_block_event_loop():
    """重连同样不能阻塞——这正是本次修复的核心位置。"""
    client = ImapClient("imap.test", 993, timeout=5)
    client._username = "u@test.com"
    client._password = "pw"
    client._mailbox = "INBOX"
    ticks: list[int] = []

    with _patch_ssl():
        await asyncio.gather(client._reconnect(), _heartbeat(ticks))

    assert len(ticks) == 3, "_reconnect() 阻塞了事件循环"
    assert client._conn is not None
    assert client._conn.logged_in is True
    assert client._conn.selected == "INBOX"


async def test_reconnect_skip_id_still_selects():
    """skip_id=True 时不发 ID 命令，但仍需 SELECT 恢复可用状态。"""
    client = ImapClient("imap.test", 993, timeout=5)
    client._username = "u@test.com"
    client._password = "pw"
    client._mailbox = "INBOX"

    conn = _FakeConn()
    with _patch_ssl(return_value=conn):
        await client._reconnect(skip_id=True)

    assert conn.selected == "INBOX"
    assert conn.state == "SELECTED"


# ==================== 超时兜底 ====================

async def test_connect_raises_on_hang():
    """底层连接长时间不返回时，wait_for 兜底抛 TimeoutError。

    这里把 socket timeout 和线程池 grace 都压到很小，避免真等 6 秒。
    注意：``wait_for`` 超时后**线程本身不会被中断**（asyncio 杀不死线程），
    真正让线程返回的是 socket 层的 ``timeout``——两层是互补关系。
    """
    client = ImapClient("imap.test", 993, timeout=0.2)
    client._CONNECT_GRACE_SECONDS = 0.05   # 总窗口 ≈ 0.25s

    def _hang():
        time.sleep(2)
        return _FakeConn()

    with patch.object(client, "_open", side_effect=_hang):
        with pytest.raises(asyncio.TimeoutError):
            await client.connect()


# ==================== 配置透传 ====================

def test_settings_default_timeout():
    """MailSettings 有默认超时，且不传时保持默认。"""
    from utils.emailbot.config import MailSettings

    s = MailSettings(
        imap_host="imap.test",
        smtp_host="smtp.test",
        email="a@b.c",
        password="x",
    )
    assert s.imap_timeout == 10.0


def test_settings_timeout_validation():
    from pydantic import ValidationError

    from utils.emailbot.config import MailSettings

    base = dict(
        imap_host="imap.test",
        smtp_host="smtp.test",
        email="a@b.c",
        password="x",
    )
    with pytest.raises(ValidationError):
        MailSettings(**base, imap_timeout=0)      # 低于下界
    with pytest.raises(ValidationError):
        MailSettings(**base, imap_timeout=10_000)  # 高于上界
