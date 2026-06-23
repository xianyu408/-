from __future__ import annotations

import logging
import queue
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import urljoin

import httpx

from .config import Settings
from .memory_hook import MessageEnvelope, WeixinMemoryReader
from .models import IncomingMessage

LOGGER = logging.getLogger(__name__)


class WeChatMessenger:
    def ensure_login(self) -> None:
        raise NotImplementedError

    def send_text(self, room_id: str, text: str) -> None:
        raise NotImplementedError

    def listen_forever(self, handler: Callable[[IncomingMessage], None]) -> None:
        raise NotImplementedError


class WcferryAdapter(WeChatMessenger):
    def __init__(self):
        try:
            from wcferry import Wcf  # type: ignore
        except ImportError as exc:
            raise RuntimeError("wcferry is not installed. Run: python -m pip install -e .") from exc
        self.wcf = Wcf()
        self.self_wxid = ""

    def ensure_login(self) -> None:
        if hasattr(self.wcf, "is_login") and not self.wcf.is_login():
            raise RuntimeError("微信未登录。请先打开兼容版本 PC 微信并扫码登录。")
        if hasattr(self.wcf, "get_self_wxid"):
            self.self_wxid = self.wcf.get_self_wxid()
        if hasattr(self.wcf, "get_user_info"):
            LOGGER.info("WeChat user info: %s", self.wcf.get_user_info())

    def send_text(self, room_id: str, text: str) -> None:
        chunks = _split_text(text, 1800)
        for chunk in chunks:
            result = self.wcf.send_text(chunk, room_id)
            LOGGER.debug("send_text result=%s room=%s", result, room_id)

    def listen_forever(self, handler: Callable[[IncomingMessage], None]) -> None:
        self.ensure_login()
        if not self.wcf.enable_receiving_msg():
            raise RuntimeError("WeChatFerry failed to enable message receiving")
        LOGGER.info("Started receiving WeChat messages")
        while True:
            try:
                msg = self.wcf.get_msg(block=True)
                if msg is None:
                    time.sleep(0.2)
                    continue
                incoming = self._convert_message(msg)
                if incoming:
                    handler(incoming)
            except queue.Empty:
                continue
            except KeyboardInterrupt:
                raise
            except Exception:
                LOGGER.exception("Failed to receive or convert WeChat message")
                time.sleep(1)

    def _convert_message(self, msg: Any) -> IncomingMessage | None:
        if _call_bool(msg, "from_self"):
            return None
        if hasattr(msg, "is_text") and not msg.is_text():
            return None
        content = _get_attr(msg, "content", "msg", "text") or ""
        msg_type = _get_attr(msg, "type", "msg_type")
        if msg_type not in (None, 1):
            return None
        room_id = _get_attr(msg, "roomid", "room_id", "receiver", "sender")
        sender = _get_attr(msg, "sender", "wxid", "from_user")
        if not room_id:
            room_id = sender
        if not sender:
            sender = room_id
        is_group = _call_bool(msg, "from_group") or bool(str(room_id).endswith("@chatroom"))
        mentioned_me = False
        if is_group and self.self_wxid and hasattr(msg, "is_at"):
            mentioned_me = bool(msg.is_at(self.self_wxid))
        if is_group and str(sender).endswith("@chatroom"):
            actual_sender, stripped = _split_group_sender(content)
            if actual_sender:
                sender = actual_sender
                content = stripped
        return IncomingMessage(
            room_id=str(room_id),
            sender=str(sender),
            content=str(content).strip(),
            is_group=is_group,
            mentioned_me=mentioned_me,
            raw=msg,
        )


class WindowAdapter(WeChatMessenger):
    """Best-effort UI automation adapter for current Weixin 4.x windows.

    It watches the active/open Weixin window text and replies in the currently
    selected conversation. This is less capable than WCF: it cannot reliably
    monitor background chats or address replies by wxid.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.window = None
        self.last_seen = ""

    def ensure_login(self) -> None:
        self.window = self._find_window()
        title = self.window.window_text()
        LOGGER.info("Connected to Weixin window: title=%r handle=%s", title, self.window.handle)

    def send_text(self, room_id: str, text: str) -> None:
        if self.window is None:
            self.ensure_login()
        assert self.window is not None
        self.window.set_focus()
        try:
            import pyperclip
        except ImportError as exc:
            raise RuntimeError("pyperclip is required for window adapter") from exc
        for chunk in _split_text(text, 1500):
            pyperclip.copy(chunk)
            self.window.type_keys("^v{ENTER}", set_foreground=True)
            time.sleep(0.4)

    def listen_forever(self, handler: Callable[[IncomingMessage], None]) -> None:
        self.ensure_login()
        LOGGER.info("Started window polling; keep the target Weixin conversation open")
        while True:
            try:
                snapshot = self._read_snapshot()
                message = self._extract_latest_message(snapshot)
                if message and message != self.last_seen:
                    self.last_seen = message
                    handler(
                        IncomingMessage(
                            room_id="active-window",
                            sender="window-user",
                            content=message,
                            is_group=_looks_like_group(snapshot),
                            mentioned_me=self._mentions_bot(message),
                            raw=snapshot,
                        )
                    )
                time.sleep(self.settings.window_poll_seconds)
            except KeyboardInterrupt:
                raise
            except Exception:
                LOGGER.exception("Window polling failed")
                time.sleep(max(self.settings.window_poll_seconds, 2.0))

    def _find_window(self):
        candidates = list_wechat_windows()
        if not candidates:
            raise RuntimeError("No Weixin/WeChat window found. Open Weixin and select the chat to monitor.")
        for window in candidates:
            if window.is_visible():
                return window
        return candidates[0]

    def _read_snapshot(self) -> str:
        if self.window is None:
            self.ensure_login()
        assert self.window is not None
        try:
            texts = [
                control.window_text().strip()
                for control in self.window.descendants(control_type="Text")
                if control.window_text().strip()
            ]
            return "\n".join(dict.fromkeys(texts))
        except Exception:
            return self.window.window_text()

    def _extract_latest_message(self, snapshot: str) -> str:
        lines = [line.strip() for line in snapshot.splitlines() if line.strip()]
        ignored = {"??", "???", "??", "??", "??????", "??"}
        candidates = [line for line in lines if line not in ignored and not _looks_like_time(line)]
        if not candidates:
            return ""
        return candidates[-1]

    def _mentions_bot(self, content: str) -> bool:
        name = re.escape(self.settings.bot_display_name)
        return bool(re.search(rf"@{name}(\s|\u2005|\u2002|$)", content or ""))


def list_wechat_windows():
    try:
        from pywinauto import Desktop
    except ImportError as exc:
        raise RuntimeError("pywinauto is required for window adapter") from exc
    weixin_pids = _weixin_process_ids()
    desktop = Desktop(backend="uia")
    candidates = []
    for window in desktop.windows():
        title = window.window_text() or ""
        class_name = ""
        process_id = None
        try:
            class_name = window.element_info.class_name or ""
        except Exception:
            pass
        try:
            process_id = window.process_id()
        except Exception:
            pass
        if "Weixin" in class_name or "WeChat" in class_name or process_id in weixin_pids or title == "微信":
            candidates.append(window)
    if candidates:
        return candidates
    return _list_wechat_win32_windows()


class Win32WindowProxy:
    def __init__(self, hwnd: int):
        self.handle = hwnd

    def window_text(self) -> str:
        import win32gui

        return win32gui.GetWindowText(self.handle)

    def is_visible(self) -> bool:
        import win32gui

        return bool(win32gui.IsWindowVisible(self.handle))

    def set_focus(self) -> None:
        import win32gui

        win32gui.ShowWindow(self.handle, 5)
        win32gui.SetForegroundWindow(self.handle)

    def type_keys(self, keys: str, set_foreground: bool = True) -> None:
        from pywinauto.keyboard import send_keys

        if set_foreground:
            self.set_focus()
        send_keys(keys)

    def descendants(self, control_type: str | None = None):
        return []


def _list_wechat_win32_windows():
    try:
        import win32gui
        import win32process
    except ImportError:
        return []
    pids = _weixin_process_ids()
    windows = []

    def callback(hwnd, _):
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid not in pids:
            return
        title = win32gui.GetWindowText(hwnd) or ""
        class_name = win32gui.GetClassName(hwnd) or ""
        if win32gui.IsWindowVisible(hwnd) and (title or "QWindow" in class_name):
            windows.append(Win32WindowProxy(hwnd))

    win32gui.EnumWindows(callback, None)
    return windows


def _weixin_process_ids() -> set[int]:
    try:
        import psutil  # type: ignore
    except ImportError:
        return set()
    pids: set[int] = set()
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name in {"weixin.exe", "wechat.exe"}:
                pids.add(int(proc.info["pid"]))
        except Exception:
            continue
    return pids


class HookHttpAdapter(WeChatMessenger):
    """Adapter for Weixin 4.x hook DLLs that expose a local HTTP API.

    This matches projects such as aixed/WeChat-Hook, where version.dll starts
    a local service with /SendTextMsg and optional callback delivery.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.base_url = settings.hook_http_base_url.rstrip("/") + "/"
        self.client = httpx.Client(timeout=settings.request_timeout_seconds)
        self.server: ThreadingHTTPServer | None = None

    def ensure_login(self) -> None:
        try:
            response = self.client.get(urljoin(self.base_url, "QueryDB/status"))
            response.raise_for_status()
            LOGGER.info("Hook HTTP status: %s", response.text[:500])
            data = _safe_json(response)
            not_logged_in = isinstance(data, dict) and data.get("IsLogin") in (0, "0", False)
            if not_logged_in:
                if self.settings.hook_require_login:
                    raise RuntimeError("Hook HTTP service is online, but Weixin is not logged in yet.")
                LOGGER.warning(
                    "Hook HTTP online but Weixin reports IsLogin=0. Sending will fail "
                    "until you scan the QR code and log in."
                )
        except Exception as exc:
            if "not logged in" in str(exc):
                raise
            raise RuntimeError(
                "Hook HTTP service is not reachable. Start Weixin with a compatible hook DLL first."
            ) from exc

    def send_text(self, room_id: str, text: str) -> None:
        if room_id == "active-window" and self.settings.window_send_room_id != "active-window":
            room_id = self.settings.window_send_room_id
        for chunk in _split_text(text, 1800):
            response = self.client.post(
                urljoin(self.base_url, "SendTextMsg"),
                json={"wxidorgid": room_id, "msg": chunk},
            )
            if response.status_code >= 400:
                hint = ""
                if response.status_code == 500:
                    status = _safe_json(self.client.get(urljoin(self.base_url, "QueryDB/status")))
                    if isinstance(status, dict) and status.get("IsLogin") in (0, "0", False):
                        hint = "（微信未登录，IsLogin=0；请先扫码登录）"
                raise RuntimeError(
                    f"Hook 发送失败 HTTP {response.status_code} room={room_id}{hint}"
                )
            data = _safe_json(response)
            if isinstance(data, dict) and data.get("ret") not in (0, "0", None):
                raise RuntimeError(f"Hook send failed: {data}")
            LOGGER.info("Hook send_text success room=%s chars=%d response=%s", room_id, len(chunk), response.text[:300])

    def listen_forever(self, handler: Callable[[IncomingMessage], None]) -> None:
        self.ensure_login()
        adapter = self

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(length)
                try:
                    incoming = adapter._convert_callback(body)
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"ok")
                    if incoming:
                        threading.Thread(target=handler, args=(incoming,), daemon=True).start()
                except Exception as exc:  # noqa: BLE001
                    LOGGER.exception("Hook callback failed")
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(str(exc).encode("utf-8", errors="replace"))

            def log_message(self, format, *args):  # noqa: A002
                LOGGER.debug("hook callback: " + format, *args)

        self.server = ThreadingHTTPServer(
            (self.settings.hook_callback_host, self.settings.hook_callback_port),
            CallbackHandler,
        )
        LOGGER.info(
            "Hook callback server listening on http://%s:%s/callback",
            self.settings.hook_callback_host,
            self.settings.hook_callback_port,
        )
        self.server.serve_forever()

    def _convert_callback(self, body: bytes) -> IncomingMessage | None:
        import json

        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            LOGGER.warning("Ignoring non-JSON hook callback: %r", body[:200])
            return None
        content = _first_value(data, "content", "msg", "message", "text", "strContent")
        room_id = _first_value(data, "roomid", "room_id", "fromRoom", "from_wxid", "wxidorgid", "talker")
        sender = _first_value(data, "sender", "fromUser", "from_wxid", "wxid", "senderWxid")
        if not content:
            return None
        room_id = str(room_id or sender or "hook-callback")
        sender = str(sender or room_id)
        is_group = room_id.endswith("@chatroom") or sender.endswith("@chatroom")
        return IncomingMessage(
            room_id=room_id,
            sender=sender,
            content=str(content).strip(),
            is_group=is_group,
            mentioned_me=("@" + self.settings.bot_display_name) in str(content),
            raw=data,
        )


import re as _re
_NON_USER_PEER_PREFIXES = (
    "gh_",  # mp.weixin.qq.com official accounts
    "newsapp",
    "fmessage",
    "qmessage",
    "qqmail",
    "fakhongbao",
    "tmessage",
    "qqsync",
    "facebookapp",
    "blogapp",
    "userexperience_alarm",
    "official_account_user_alarm",
    "shakeapp",
)


def _looks_like_user_peer(peer: str) -> bool:
    """Heuristic: should the bot treat this peer as a real chat partner?

    The memory snapshot also surfaces system service identifiers and SDK URLs.
    Anything that isn't a personal wxid, group, or open-IM identifier is
    ignored so Codex isn't spammed with system traffic.
    """
    if not peer or "." in peer or "/" in peer or " " in peer:
        return False
    if peer == "chatroom":
        return False
    if peer == "filehelper":
        return True
    if peer.endswith("@chatroom") or peer.endswith("@openim"):
        return True
    if peer.startswith("wxid_"):
        return True
    if peer in _NON_USER_PEER_PREFIXES:
        return False
    if any(peer.startswith(prefix) for prefix in _NON_USER_PEER_PREFIXES):
        return False
    if peer.startswith("weixin"):
        return False
    # Legacy custom-alias accounts are 6-20 alphanumeric/underscore characters.
    return bool(_re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{5,19}", peer))


_CONTROL_TEXT_MARKERS = (
    "<msg",
    "<sysmsg",
    "<appmsg",
    "<voipmsg",
    "HandOffMaster",
    "<TitleList>",
    "<revokemsg",
    "<pat>",
    "<patmsg",
    "</msgsource>",
)


_REQUEST_TEXT_MARKERS = (
    "@邦布2233",
    "帮我",
    "查询",
    "搜索",
    "搜一下",
    "创建",
    "自动化",
    "工作日",
    "每小时",
    "每天",
    "整理",
    "总结",
    "分析",
    "翻译",
    "写",
    "推荐",
    "计划",
    "提醒",
)


def _looks_like_user_text(text: str) -> bool:
    """Reject protocol/XML control payloads that share the message envelope.

    Weixin keeps sync/handoff/system frames in the same memory structure as
    real chat text. They start with XML tags or carry protocol markers, so we
    drop anything that looks like markup rather than something a person typed.
    """
    stripped = text.strip()
    if not stripped:
        return False
    replacement_count = stripped.count("\ufffd")
    if replacement_count and replacement_count >= max(2, len(stripped) // 10):
        return False
    high_latin = sum(1 for ch in stripped if "\u00c0" <= ch <= "\u024f")
    if high_latin >= 2 and not any("\u4e00" <= ch <= "\u9fff" for ch in stripped):
        return False
    if stripped.startswith("<"):
        return False
    if any(marker in text for marker in _CONTROL_TEXT_MARKERS):
        return False
    return True


def _looks_like_action_request(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if "@" in stripped and ("@邦布2233" in stripped or stripped.startswith("@")):
        return True
    bot_reply_markers = (
        "你还没有任务",
        "当前没有收到待处理",
        "请告诉我",
        "有什么可以帮",
        "方便重新发",
        "我没看懂",
        "已为您创建",
        "好的，已",
        "不构成投资建议",
        "股市有风险",
    )
    if any(marker in stripped for marker in bot_reply_markers):
        return False
    if any(marker in stripped for marker in _REQUEST_TEXT_MARKERS):
        return True
    if _re.search(r"每\s*\d*\s*(分钟|小时|天|周|点)", stripped):
        return True
    return False


def _looks_like_bot_outbound_text(text: str) -> bool:
    normalized = _norm(text)
    assistant_reply_markers = (
        "查询已发出",
        "正在获取",
        "拿到了数据",
        "让我解读",
        "整理成",
        "设置定时任务",
        "这个想法不错",
        "你想通过 webhook",
        "指定源和频率",
        "确定好这些",
        "我可以在 Hermes 上",
        "上海未来五天天气预报",
        "网络环境限制",
        "外部API超时",
        "GitHub趋势",
        "HackerNews",
        "如需特定话题",
        "AAAI 2026",
        "大语言模型增强",
        "不构成投资建议",
        "股票有风险",
        "无法获取实时",
        "网络请求超时",
        "请直接回复微信用户",
        "我来回复微信用户",
        "传统BI",
        "AI-native",
        "课程推荐",
        "你只给了我一个标题",
        "朋友推荐的消息",
        "能直接把那位朋友",
        "任务 1 已创建",
        "下次执行",
    )
    if any(marker in normalized for marker in assistant_reply_markers):
        return True
    if "邦布2233" not in normalized:
        return False
    identity_terms = (
        "我是",
        "我会",
        "微信智能",
        "智能 AI 助手",
        "微信 AI 助手",
        "微信助手",
        "你的智能 AI 助手",
        "通过微信",
        "提供帮助",
        "收到",
        "在。",
        "消息收到了",
        "会话隔离",
        "会话目录",
        "直接发",
        "直接说",
        "直接告诉",
        "帮你处理",
        "日常信息",
        "有什么需要",
        "有什么事",
    )
    return any(term in normalized for term in identity_terms)


class HybridWindowHookAdapter(WeChatMessenger):
    """Receive from the active Weixin window, send through the hook HTTP API."""

    def __init__(self, settings: Settings):
        self.window = WindowAdapter(settings)
        self.hook = HookHttpAdapter(settings)

    def ensure_login(self) -> None:
        self.window.ensure_login()
        self.hook.ensure_login()

    def send_text(self, room_id: str, text: str) -> None:
        self.hook.send_text(room_id, text)

    def listen_forever(self, handler: Callable[[IncomingMessage], None]) -> None:
        self.window.listen_forever(handler)


def _find_weixin_main_pid() -> int | None:
    try:
        import psutil  # type: ignore
    except ImportError:
        return None
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        info = proc.info
        if (info.get("name") or "").lower() != "weixin.exe":
            continue
        cmdline = info.get("cmdline") or []
        if any(arg.startswith("--type=") for arg in cmdline):
            continue
        return int(info["pid"])
    return None


def _norm(text: str) -> str:
    """Normalize text for dedup: strip, collapse whitespace, unify quotes."""
    import unicodedata
    t = text.strip()
    t = unicodedata.normalize("NFKC", t)
    t = " ".join(t.split())
    return t


def _sent_text_matches(sent: str, incoming: str) -> bool:
    sent_norm = _echo_norm(sent)
    incoming_norm = _echo_norm(incoming)
    if not sent_norm or not incoming_norm:
        return False
    if sent_norm == incoming_norm:
        return True
    if len(incoming_norm) >= 8 and incoming_norm in sent_norm:
        return True
    if len(sent_norm) >= 8 and sent_norm in incoming_norm:
        return True
    return False


def _echo_norm(text: str) -> str:
    normalized = _norm(text)
    normalized = normalized.replace("\x7f", "").strip()
    normalized = _re.sub(r"j7[\w\"'\\^|~]{0,24}$", "", normalized).strip()
    return normalized


class MemoryHookAdapter(WeChatMessenger):
    """Pull incoming chat envelopes out of Weixin.exe memory; send via hook HTTP.

    The reader needs SeDebugPrivilege, which Windows grants to processes
    started from an elevated session. Sending text still goes through the local
    hook DLL HTTP API because that path is already proven to work for 4.1.10.x.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.hook = HookHttpAdapter(settings)
        self.reader: WeixinMemoryReader | None = None
        self._sent: set[tuple[str, str]] = set()
        self._sent_texts: set[str] = set()
        self._seen_incoming: list[tuple[str, str, str]] = []
        self._seen_incoming_set: set[tuple[str, str, str]] = set()
        self._seen_content: list[str] = []
        self._seen_content_set: set[str] = set()

    def ensure_login(self) -> None:
        self.hook.ensure_login()
        # Get bot's own wxid for self-message filtering
        self.self_wxid = ""
        try:
            r = self.hook.client.post(
                self.hook.base_url + "GetSelfProfile",
                json={},
            )
            if r.status_code == 200:
                data = _safe_json(r)
                if isinstance(data, dict):
                    self.self_wxid = str(data.get("wxid") or "")
            LOGGER.info("Bot wxid: %s", self.self_wxid or "(unknown)")
        except Exception:
            LOGGER.warning("Failed to get self wxid")
        from .memory_hook import _wechat_all_pids, _wechat_main_pid
        main_pid = _find_weixin_main_pid()
        memory_pid = _wechat_main_pid() or main_pid
        pids = [memory_pid] if memory_pid is not None else _wechat_all_pids()
        if not pids:
            raise RuntimeError("No WeChat/Weixin processes found. Open WeChat first.")
        self.reader = WeixinMemoryReader(pids)
        if main_pid is not None and main_pid not in self.reader.pids:
            raise RuntimeError(
                f"Memory hook could not read the main Weixin process pid={main_pid}. "
                "Start the bot from an elevated/admin PowerShell."
            )
        baseline = self.reader.prime_baseline()
        LOGGER.info("memory hook attached pids=%s baseline_envelopes=%d", pids, baseline)

    def send_text(self, room_id: str, text: str) -> None:
        target = room_id
        if room_id in {"active-window", "memory-hook"}:
            target = self.settings.window_send_room_id
            if target in {"", "active-window", "memory-hook"}:
                raise RuntimeError(
                    "MemoryHookAdapter cannot route reply: WINDOW_SEND_ROOM_ID is not configured."
                )
        if self.reader is not None:
            # Mark with normalized keys and full text to prevent self-triggering
            for marker in self._sent_text_markers(text):
                self._sent.add((target, marker))
                self._sent_texts.add(marker)
                self.reader.mark_seen(target, marker)
        self.hook.send_text(target, text)

    @staticmethod
    def _sent_text_markers(text: str) -> list[str]:
        markers: list[str] = []

        def add(value: str) -> None:
            value = value.strip()
            if len(value) >= 4 and value not in markers:
                markers.append(value)

        add(text)
        for chunk in _split_text(text, 1800):
            add(chunk)
        for line in text.splitlines():
            add(line)
            if len(line) > 80:
                add(line[:80])
                add(line[-80:])
        return markers

    def listen_forever(self, handler: Callable[[IncomingMessage], None]) -> None:
        if self.reader is None:
            self.ensure_login()
        assert self.reader is not None
        bot_name = self.settings.bot_display_name

        def dispatch(msg: IncomingMessage, source: str) -> None:
            content = msg.content or ""
            room_id = msg.room_id or msg.sender or "unknown"
            sender = msg.sender or room_id
            for sent_key in list(self._sent):
                if _norm(sent_key[0]) == _norm(room_id) and _sent_text_matches(sent_key[1], content):
                    self._sent.discard(sent_key)
                    LOGGER.info("wechat incoming ignored sent echo source=%s room=%s", source, room_id)
                    return
            for sent_text in list(self._sent_texts):
                if _sent_text_matches(sent_text, content):
                    self._sent_texts.discard(sent_text)
                    LOGGER.info("wechat incoming ignored sent text echo source=%s room=%s", source, room_id)
                    return
            if self.self_wxid and (sender == self.self_wxid or room_id == self.self_wxid):
                LOGGER.info("wechat incoming ignored self message source=%s room=%s sender=%s", source, room_id, sender)
                return
            if _looks_like_bot_outbound_text(content):
                LOGGER.info("wechat incoming ignored bot outbound source=%s room=%s", source, room_id)
                return
            if not _looks_like_user_peer(room_id):
                LOGGER.info(
                    "wechat incoming ignored non-user peer source=%s room=%s sender=%s text=%r",
                    source,
                    room_id,
                    sender,
                    content[:120],
                )
                return
            if not _looks_like_user_text(content):
                LOGGER.info(
                    "wechat incoming ignored non-user text source=%s room=%s sender=%s text=%r",
                    source,
                    room_id,
                    sender,
                    content[:120],
                )
                return
            if source == "memory" and not _looks_like_action_request(content):
                LOGGER.info(
                    "wechat incoming ignored non-request memory text source=%s room=%s sender=%s text=%r",
                    source,
                    room_id,
                    sender,
                    content[:120],
                )
                return
            content_key = _norm(content)
            if content_key in self._seen_content_set:
                LOGGER.info(
                    "wechat incoming ignored duplicate content source=%s room=%s sender=%s text=%r",
                    source,
                    room_id,
                    sender,
                    content[:120],
                )
                return
            key = (_norm(room_id), _norm(sender), _norm(content))
            if key in self._seen_incoming_set:
                LOGGER.info(
                    "wechat incoming ignored duplicate source=%s room=%s sender=%s text=%r",
                    source,
                    room_id,
                    sender,
                    content[:120],
                )
                return
            self._seen_incoming.append(key)
            self._seen_incoming_set.add(key)
            self._seen_content.append(content_key)
            self._seen_content_set.add(content_key)
            if len(self._seen_incoming) > 300:
                old = self._seen_incoming.pop(0)
                self._seen_incoming_set.discard(old)
            if len(self._seen_content) > 300:
                old_content = self._seen_content.pop(0)
                self._seen_content_set.discard(old_content)
            LOGGER.info(
                "wechat incoming accepted source=%s room=%s sender=%s group=%s text=%r",
                source,
                room_id,
                sender,
                msg.is_group,
                content[:160],
            )
            handler(msg)

        def start_callback_listener() -> None:
            callback_hook = HookHttpAdapter(self.settings)
            try:
                callback_hook.listen_forever(lambda msg: dispatch(msg, "hook_callback"))
            except Exception:
                LOGGER.exception("hook callback listener stopped")

        threading.Thread(target=start_callback_listener, daemon=True).start()

        def on_envelope(env: MessageEnvelope) -> None:
            # Normalized matching to catch self-sent replies even with encoding diffs
            for sent_key in list(self._sent):
                if _norm(sent_key[0]) == _norm(env.peer) and _sent_text_matches(sent_key[1], env.text):
                    self._sent.discard(sent_key)
                    return
            for sent_text in list(self._sent_texts):
                if _sent_text_matches(sent_text, env.text):
                    self._sent_texts.discard(sent_text)
                    if self.reader is not None:
                        self.reader.mark_seen(env.peer, env.text)
                    return
            if _looks_like_bot_outbound_text(env.text):
                LOGGER.info("ignoring bot outbound identity text peer=%s", env.peer)
                if self.reader is not None:
                    self.reader.mark_seen(env.peer, env.text)
                return
            # Filter out messages from the bot itself
            if self.self_wxid and (env.sender == self.self_wxid or env.peer == self.self_wxid):
                return
            if not _looks_like_user_peer(env.peer):
                LOGGER.info("memory hook ignored non-user peer=%s sender=%s text=%r", env.peer, env.sender, env.text[:120])
                return
            if not _looks_like_user_text(env.text):
                LOGGER.info("memory hook ignored non-user text peer=%s sender=%s text=%r", env.peer, env.sender, env.text[:120])
                return
            if not _looks_like_action_request(env.text):
                LOGGER.info("memory hook ignored non-request text peer=%s sender=%s text=%r", env.peer, env.sender, env.text[:120])
                return
            is_group = env.peer.endswith("@chatroom")
            dispatch(
                IncomingMessage(
                    room_id=env.peer,
                    sender=env.sender or env.peer,
                    content=env.text,
                    is_group=is_group,
                    mentioned_me=("@" + bot_name) in env.text,
                    raw=env,
                ),
                "memory",
            )

        # Memory snapshots take a few seconds even on the trimmed region set,
        # so we keep at least a 4-second cadence regardless of window-poll setting.
        poll = max(4.0, float(self.settings.window_poll_seconds))
        LOGGER.info("memory hook polling Weixin.exe every %.1fs", poll)
        self.reader.watch(on_envelope, poll_seconds=poll)


def _get_attr(obj: Any, *names: str):
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if hasattr(obj, name):
            return getattr(obj, name)
    return None


def _call_bool(obj: Any, name: str) -> bool:
    method = getattr(obj, name, None)
    if not callable(method):
        return False
    try:
        return bool(method())
    except Exception:
        return False


def _split_group_sender(content: str) -> tuple[str | None, str]:
    match = re.match(r"^([^:\n]+):\n?(.*)$", content, flags=re.S)
    if not match:
        return None, content
    return match.group(1), match.group(2)


def _split_text(text: str, size: int) -> list[str]:
    if len(text) <= size:
        return [text]
    return [text[i : i + size] for i in range(0, len(text), size)]


def _looks_like_time(value: str) -> bool:
    return bool(re.fullmatch(r"(\d{1,2}:\d{2}|昨天|星期[一二三四五六日天]|周[一二三四五六日天])", value))


def _looks_like_group(snapshot: str) -> bool:
    return "@所有人" in snapshot or "群公告" in snapshot or "群聊" in snapshot


def _safe_json(response: httpx.Response):
    try:
        return response.json()
    except ValueError:
        return None


def _first_value(data: Any, *names: str):
    if not isinstance(data, dict):
        return None
    for name in names:
        if name in data and data[name] not in (None, ""):
            return data[name]
    for value in data.values():
        if isinstance(value, dict):
            found = _first_value(value, *names)
            if found not in (None, ""):
                return found
    return None
