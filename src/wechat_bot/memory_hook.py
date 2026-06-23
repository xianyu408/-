"""Memory hook for Weixin 4.x: read incoming chat messages out of process RAM."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Iterable, Iterator

import psutil

LOGGER = logging.getLogger(__name__)

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
MEM_IMAGE = 0x1000000
MEM_MAPPED = 0x40000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100
PAGE_EXECUTE = 0x10
PAGE_EXECUTE_READ = 0x20
PAGE_EXECUTE_READWRITE = 0x40
PAGE_EXECUTE_WRITECOPY = 0x80
PAGE_READWRITE = 0x04
PAGE_WRITECOPY = 0x08
EXECUTE_MASK = (
    PAGE_EXECUTE | PAGE_EXECUTE_READ | PAGE_EXECUTE_READWRITE | PAGE_EXECUTE_WRITECOPY
)
WRITABLE_MASK = PAGE_READWRITE | PAGE_WRITECOPY

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_ulonglong),
        ("AllocationBase", ctypes.c_ulonglong),
        ("AllocationProtect", wt.DWORD),
        ("__align1", wt.DWORD),
        ("RegionSize", ctypes.c_ulonglong),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
        ("__align2", wt.DWORD),
    ]


_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.CloseHandle.argtypes = [wt.HANDLE]
_kernel32.CloseHandle.restype = wt.BOOL
_kernel32.ReadProcessMemory.argtypes = [
    wt.HANDLE,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
_kernel32.ReadProcessMemory.restype = wt.BOOL
_kernel32.VirtualQueryEx.argtypes = [
    wt.HANDLE,
    ctypes.c_void_p,
    ctypes.POINTER(_MBI),
    ctypes.c_size_t,
]
_kernel32.VirtualQueryEx.restype = ctypes.c_size_t


@dataclass(frozen=True)
class MessageEnvelope:
    """A (peer_wxid, text) pair recovered from Weixin process memory."""

    peer: str
    text: str
    sender: str | None = None


@dataclass
class _Region:
    base: int
    size: int


_WXID_OK = (
    set(range(0x30, 0x3A))
    | set(range(0x41, 0x5B))
    | set(range(0x61, 0x7B))
    | {ord("_"), ord("-"), ord("."), ord("@")}
)

_WXID_RE = rb"(?:wxid_[A-Za-z0-9]{4,24}|[0-9]{4,}@chatroom|filehelper)"


def _readable_regions(
    handle: int,
    *,
    max_addr: int = 1 << 47,
    private_only: bool = True,
    writable_only: bool = True,
    max_region_size: int = 64 * 1024 * 1024,
    include_mapped: bool = False,
) -> Iterator[_Region]:
    info = _MBI()
    addr = 0
    while addr < max_addr:
        rc = _kernel32.VirtualQueryEx(
            handle, ctypes.c_void_p(addr), ctypes.byref(info), ctypes.sizeof(info)
        )
        if rc == 0:
            return
        next_addr = info.BaseAddress + info.RegionSize
        if (
            info.State == MEM_COMMIT
            and info.Protect != 0
            and not (info.Protect & PAGE_NOACCESS)
            and not (info.Protect & PAGE_GUARD)
            and not (info.Protect & EXECUTE_MASK)
            and (not private_only or info.Type == MEM_PRIVATE)
            and (not writable_only or (info.Protect & WRITABLE_MASK))
            and (info.Type == MEM_PRIVATE or (include_mapped and info.Type == MEM_MAPPED))
            and info.RegionSize <= max_region_size
        ):
            yield _Region(base=info.BaseAddress, size=info.RegionSize)
        if next_addr <= addr:
            return
        addr = next_addr


def _read(handle: int, address: int, size: int) -> bytes | None:
    buffer = (ctypes.c_ubyte * size)()
    read = ctypes.c_size_t()
    ok = _kernel32.ReadProcessMemory(
        handle, ctypes.c_void_p(address), buffer, size, ctypes.byref(read)
    )
    if not ok:
        return None
    return bytes(buffer[: read.value])


def _parse_varint(buf: bytes, i: int) -> tuple[int | None, int]:
    shift = 0
    result = 0
    n = len(buf)
    while i < n:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, i
        shift += 7
        if shift > 35:
            return None, i
    return None, i


def find_envelopes(buf: bytes) -> Iterator[MessageEnvelope]:
    """Yield every (peer_wxid, text) message envelope embedded in the buffer.

    Weixin 4.x keeps inbound messages in this layout:

        <peer wxid bytes, untagged, immediately before the 0x1a tag>
        field 3 (0x1a), length-delimited: sub-message holding the sender wxid
            field 1 (0x0a), length-delimited: ASCII sender wxid
        field 4 (0x20), varint
        field 5 (0x2a), length-delimited: sub-message holding the text
            field 1 (0x0a), length-delimited: UTF-8 message text

    Outgoing/self-sent envelopes are intentionally not scanned here. The bot's
    own replies sit in memory with the same durability as real chat text and
    caused self-trigger loops when parsed as incoming messages.
    """
    seen: set[tuple[str, str]] = set()
    for finder in (_find_group, _find_inbound):
        for env in finder(buf):
            key = (env.peer, env.text)
            if key in seen:
                continue
            seen.add(key)
            yield env


def find_preview_envelopes(buf: bytes) -> Iterator[MessageEnvelope]:
    seen: set[tuple[str, str]] = set()
    for finder in (_find_utf8_preview,):
        for env in finder(buf):
            key = (env.peer, env.text)
            if key in seen:
                continue
            seen.add(key)
            yield env


def _decode_text(raw: bytes) -> str | None:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(ord(c) < 0x20 and c not in "\n\r\t" for c in text):
        return None
    return text


def _decode_utf16_text(raw: bytes) -> str | None:
    try:
        text = raw.decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    if any(ord(c) < 0x20 and c not in "\n\r\t" for c in text):
        return None
    return text


def _looks_like_message_text(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < 2 or len(stripped) > 500:
        return False
    if any(ord(ch) < 0x20 and ch not in "\n\r\t" for ch in stripped):
        return False
    if "http://" in stripped or "https://" in stripped or "wx.qlogo.cn" in stripped:
        return False
    if stripped.startswith("@stranger") or "TextView" in stripped or "session_name" in stripped:
        return False
    if stripped.startswith("<") or "<msg" in stripped or "<sysmsg" in stripped:
        return False
    if stripped.count("?") >= max(4, len(stripped) // 2):
        return False
    useful = 0
    for ch in stripped:
        code = ord(ch)
        if "\u4e00" <= ch <= "\u9fff" or ch.isascii() and (ch.isalnum() or ch.isspace() or ch in "，。？！、：:,.!?@-_"):
            useful += 1
    if useful / max(len(stripped), 1) < 0.85:
        return False
    return any("\u4e00" <= ch <= "\u9fff" for ch in stripped) or any(ch.isascii() and ch.isalpha() for ch in stripped)


def _looks_like_request_preview(text: str) -> bool:
    stripped = text.strip()
    if not _looks_like_message_text(stripped):
        return False
    # Preview strings have no reliable direction bit. To avoid treating the
    # bot's own private replies as new incoming messages, only use preview as a
    # group-mention fallback. Private messages are handled by the real inbound
    # envelope parser and hook callback.
    if not stripped.startswith("@") and "@邦布2233" not in stripped:
        return False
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
    request_markers = (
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
    return any(marker in stripped for marker in request_markers)


def _nearest_wxid_ascii(buf: bytes, center: int, radius: int = 2048) -> str | None:
    start = max(0, center - radius)
    end = min(len(buf), center + radius)
    chunk = buf[start:end]
    matches = list(re.finditer(_WXID_RE, chunk))
    if not matches:
        return None
    best = min(matches, key=lambda m: abs((start + m.start()) - center))
    return best.group().decode("ascii", errors="ignore")


def _find_utf8_preview(buf: bytes) -> Iterator[MessageEnvelope]:
    """Find human chat-preview UTF-8 strings near a wxid.

    The left conversation list stores unread previews as loose UTF-8 strings
    in mapped pages. They are not wrapped in the protobuf envelopes parsed by
    _find_inbound/_find_outgoing, so recover them by scanning around wxid
    markers and decoding adjacent UTF-8 runs.
    """
    wxid_re = re.compile(_WXID_RE)
    for match in wxid_re.finditer(buf):
        peer = match.group().decode("ascii", errors="ignore")
        start = max(0, match.start() - 1536)
        end = min(len(buf), match.end() + 1536)
        chunk = buf[start:end]
        yielded: set[str] = set()
        i = 0
        while i < len(chunk):
            b = chunk[i]
            if b != 0x40 and not (0xE4 <= b <= 0xEF):
                i += 1
                continue
            text, run_end = _greedy_utf8(chunk, i, 512)
            if run_end <= i:
                i += 1
                continue
            text = _trim_preview_text(text)
            if text and text not in yielded and _looks_like_request_preview(text) and any("\u4e00" <= ch <= "\u9fff" for ch in text):
                yielded.add(text)
                yield MessageEnvelope(peer=peer, text=text)
            i = max(run_end, i + 1)


def _trim_preview_text(text: str) -> str:
    text = text.strip("\x00\r\n\t ")
    for index, ch in enumerate(text):
        if ord(ch) < 0x20 and ch not in "\n\r\t":
            text = text[:index]
            break
    # Drop common UI/property labels that appear next to preview text.
    for marker in ("TextView", "Icon", "View", "timestamp", "session_name", "voice_"):
        if marker in text:
            text = text.split(marker, 1)[0]
    text = text.strip("\x00\r\n\t ")
    if len(text) > 120:
        text = text[:120].strip()
    text = re.sub(r"j7[\w\"'\\^|]{0,24}$", "", text).strip()
    text = re.sub(r"[A-Z]\d?$", "", text).strip()
    return text


def _find_utf16_preview(buf: bytes) -> Iterator[MessageEnvelope]:
    """Find UTF-16LE chat-list/message-preview strings near a wxid.

    Some Weixin 4.x builds keep unread preview text in mapped read-only pages
    instead of the protobuf message envelope parsed above. This fallback emits
    only human-looking UTF-16 strings that have a nearby wxid/chatroom marker.
    """
    n = len(buf)
    i = 0
    while i < n - 4:
        start = i
        chars = 0
        has_cjk = False
        while i + 1 < n:
            lo = buf[i]
            hi = buf[i + 1]
            code = lo | (hi << 8)
            if code == 0:
                break
            if code < 0x20 and code not in (0x09, 0x0A, 0x0D):
                break
            if 0xD800 <= code <= 0xDFFF:
                break
            if 0x4E00 <= code <= 0x9FFF:
                has_cjk = True
            if code > 0xFF or lo in (0x09, 0x0A, 0x0D) or 0x20 <= lo <= 0x7E:
                chars += 1
                i += 2
                continue
            break
        byte_len = i - start
        if chars >= 2 and byte_len >= 4 and (has_cjk or chars >= 4):
            text = _decode_utf16_text(buf[start:i])
            if text and _looks_like_message_text(text) and any("\u4e00" <= ch <= "\u9fff" for ch in text):
                peer = _nearest_wxid_ascii(buf, start)
                if peer:
                    yield MessageEnvelope(peer=peer, text=text.strip())
        i = max(i + 2, start + 2)


def _find_outgoing(buf: bytes) -> Iterator[MessageEnvelope]:
    n = len(buf)
    if n < 8:
        return
    i = buf.find(b"\x0a", 0)
    while 0 <= i < n - 6:
        outer_len, j = _parse_varint(buf, i + 1)
        if outer_len is None or outer_len < 4 or outer_len > 256:
            i = buf.find(b"\x0a", i + 1)
            continue
        if j + outer_len > n or buf[j] != 0x0A:
            i = buf.find(b"\x0a", i + 1)
            continue
        wlen, k = _parse_varint(buf, j + 1)
        if wlen is None or wlen < 4 or wlen > 64:
            i = buf.find(b"\x0a", i + 1)
            continue
        if k + wlen != j + outer_len:
            i = buf.find(b"\x0a", i + 1)
            continue
        wxid_bytes = buf[k : k + wlen]
        if not all(b in _WXID_OK for b in wxid_bytes):
            i = buf.find(b"\x0a", i + 1)
            continue
        m = k + wlen
        if m >= n or buf[m] != 0x12:
            i = buf.find(b"\x0a", i + 1)
            continue
        tlen, t = _parse_varint(buf, m + 1)
        if tlen is None or tlen < 1 or tlen > 4096:
            i = buf.find(b"\x0a", i + 1)
            continue
        if t + tlen > n:
            return
        text = _decode_text(buf[t : t + tlen])
        if text is None:
            i = buf.find(b"\x0a", i + 1)
            continue
        yield MessageEnvelope(peer=wxid_bytes.decode("ascii"), text=text)
        i = buf.find(b"\x0a", t + tlen)


def _read_wxid_submessage(buf: bytes, start: int) -> tuple[str | None, int]:
    """Parse `0x0a <len> <ascii wxid>` at start; return (wxid, end_index)."""
    n = len(buf)
    if start >= n or buf[start] != 0x0A:
        return None, start
    wlen, k = _parse_varint(buf, start + 1)
    if wlen is None or wlen < 4 or wlen > 64 or k + wlen > n:
        return None, start
    wxid_bytes = buf[k : k + wlen]
    if not all(b in _WXID_OK for b in wxid_bytes):
        return None, start
    return wxid_bytes.decode("ascii"), k + wlen


def _trailing_wxid(buf: bytes, end: int) -> str | None:
    """Read the untagged peer wxid that sits immediately before index `end`."""
    j = end
    while j > 0 and buf[j - 1] in _WXID_OK:
        j -= 1
    candidate = buf[j:end]
    if len(candidate) < 4 or len(candidate) > 64:
        return None
    if not (0x61 <= candidate[0] <= 0x7A or 0x41 <= candidate[0] <= 0x5A):
        # wxid/group ids begin with a letter; trim any leading non-letter noise.
        for offset, b in enumerate(candidate):
            if 0x61 <= b <= 0x7A or 0x41 <= b <= 0x5A:
                candidate = candidate[offset:]
                break
        else:
            return None
    if len(candidate) < 4:
        return None
    return candidate.decode("ascii")


def _find_inbound(buf: bytes) -> Iterator[MessageEnvelope]:
    n = len(buf)
    if n < 10:
        return
    i = buf.find(b"\x1a", 0)
    while 0 <= i < n - 6:
        sub_len, j = _parse_varint(buf, i + 1)
        if sub_len is None or sub_len < 6 or sub_len > 64 or j + sub_len > n:
            i = buf.find(b"\x1a", i + 1)
            continue
        sender, after_sender = _read_wxid_submessage(buf, j)
        if sender is None or after_sender != j + sub_len:
            i = buf.find(b"\x1a", i + 1)
            continue
        # field 4 (0x20) varint, then field 5 (0x2a) text sub-message.
        p = after_sender
        if p < n and buf[p] == 0x20:
            _v, p = _parse_varint(buf, p + 1)
            if _v is None:
                i = buf.find(b"\x1a", i + 1)
                continue
        if p >= n or buf[p] != 0x2A:
            i = buf.find(b"\x1a", i + 1)
            continue
        body_len, q = _parse_varint(buf, p + 1)
        if body_len is None or body_len < 2 or body_len > 8192 or q + body_len > n:
            i = buf.find(b"\x1a", i + 1)
            continue
        if buf[q] != 0x0A:
            i = buf.find(b"\x1a", i + 1)
            continue
        tlen, t = _parse_varint(buf, q + 1)
        if tlen is None or tlen < 1 or t + tlen > q + body_len:
            i = buf.find(b"\x1a", i + 1)
            continue
        text = _decode_text(buf[t : t + tlen])
        if text is None:
            i = buf.find(b"\x1a", i + 1)
            continue
        peer = _trailing_wxid(buf, i) or sender
        yield MessageEnvelope(peer=peer, text=text)
        i = buf.find(b"\x1a", q + body_len)


_GROUP_ID_RE = re.compile(rb"[0-9]{4,}@chatroom")


def _trim_group_text(text: str) -> str:
    """Drop trailing pointer/junk bytes that greedy UTF-8 decoding glued on.

    Group records are followed by binary pointer tables whose leading bytes are
    sometimes valid ASCII (e.g. ``j5``). When a short ASCII run is appended
    directly after a CJK/full-width character, treat it as junk and remove it.
    """
    if not text:
        return text
    # Strip a trailing short ASCII run that is glued onto a non-ASCII character.
    trimmed = re.sub(r"(?<=[^\x00-\x7f])[A-Za-z0-9]{1,4}$", "", text)
    return trimmed.strip()


def _greedy_utf8(buf: bytes, start: int, max_len: int = 4096) -> tuple[str, int]:
    """Decode UTF-8 from start until an invalid byte; return (text, end)."""
    end = start
    n = min(len(buf), start + max_len)
    while end < n:
        b = buf[end]
        if b == 0x00:
            break
        if b < 0x80:
            end += 1
            continue
        if 0xC2 <= b <= 0xDF and end + 1 < n and 0x80 <= buf[end + 1] <= 0xBF:
            end += 2
            continue
        if 0xE0 <= b <= 0xEF and end + 2 < n and 0x80 <= buf[end + 1] <= 0xBF and 0x80 <= buf[end + 2] <= 0xBF:
            end += 3
            continue
        if 0xF0 <= b <= 0xF4 and end + 3 < n and all(0x80 <= buf[end + j] <= 0xBF for j in (1, 2, 3)):
            end += 4
            continue
        break
    try:
        return buf[start:end].decode("utf-8"), end
    except UnicodeDecodeError:
        return "", start


def _is_clean_group_text(text: str) -> bool:
    """Reject control-char noise and obvious non-message binary spill."""
    if not text:
        return False
    for ch in text:
        o = ord(ch)
        if o < 0x20 and ch not in "\n\r\t":
            return False
    return True


def _find_group(buf: bytes) -> Iterator[MessageEnvelope]:
    """Parse Weixin group-chat envelopes.

    Layout observed in 4.1.10.x memory:

        <group-id>@chatroom <few binary bytes> <UTF-8 text> <binary> wxid_<sender>

    Only messages that mention someone (text starts with ``@``) are emitted.
    The bot only ever acts on group messages when it is @-mentioned, so this
    restriction also filters out the large amount of group metadata, history,
    and binary spill that otherwise sits next to a ``@chatroom`` id in memory.
    """
    n = len(buf)
    for match in _GROUP_ID_RE.finditer(buf):
        group_id = match.group().decode("ascii")
        scan = match.end()
        # The message text is anchored at the '@' that starts the mention and
        # must appear within a short gap after the group id.
        limit = min(n, scan + 24)
        at_pos = buf.find(b"\x40", scan, limit)
        if at_pos == -1:
            continue
        candidate, _end = _greedy_utf8(buf, at_pos)
        text = _trim_group_text(candidate.strip())
        # Require a real mention payload: "@name<sep>content".
        if not text.startswith("@") or len(text) < 3:
            continue
        if not _is_clean_group_text(text):
            continue
        sender = None
        tail = buf[match.end() : min(n, match.end() + 600)]
        sm = re.search(rb"wxid_[A-Za-z0-9_-]{4,32}", tail)
        if sm:
            sender = sm.group().decode("ascii")
        yield MessageEnvelope(peer=group_id, text=text, sender=sender)


def _wechat_all_pids() -> list[int]:
    pids: list[int] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name in {"weixin.exe", "wechat.exe", "wechatappex.exe"}:
                pids.append(int(proc.info["pid"]))
        except Exception:
            continue
    if not pids:
        raise RuntimeError("No WeChat/Weixin/WeChatAppEx processes found")
    return pids


def _wechat_main_pid(candidates: Iterable[int] | None = None) -> int | None:
    allowed = set(candidates or [])
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = int(proc.info["pid"])
            if allowed and pid not in allowed:
                continue
            if (proc.info.get("name") or "").lower() not in {"weixin.exe", "wechat.exe"}:
                continue
            cmdline = proc.info.get("cmdline") or []
            if any(str(arg).startswith("--type=") for arg in cmdline):
                continue
            return pid
        except Exception:
            continue
    return None



class WeixinMemoryReader:
    """Repeatedly snapshot the Weixin main process and emit new chat envelopes.

    The reader requires the host Python to run with SeDebugPrivilege (i.e. an
    elevated terminal). On startup it captures the existing message backlog so
    only freshly delivered envelopes after that baseline are emitted.
    """

    def __init__(self, pid: int | list[int], *, chunk_size: int = 4 * 1024 * 1024):
        if isinstance(pid, list):
            self.pids = pid
            self.pid = pid[0]  # keep first PID for compat
        else:
            self.pids = [pid]
            self.pid = pid
        self.chunk_size = chunk_size
        self._seen: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        self.handles: list[int] = []
        self.handle_pids: list[int] = []
        opened_pids: list[int] = []
        errors: list[str] = []
        for p in self.pids:
            h = _kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, p)
            if not h:
                err = ctypes.get_last_error()
                errors.append(f"pid={p} WinError {err}")
                LOGGER.warning("Skipping unreadable Weixin process pid=%s WinError=%s", p, err)
                continue
            self.handles.append(h)
            self.handle_pids.append(p)
            opened_pids.append(p)
        if not self.handles:
            detail = "; ".join(errors) or "no candidate pids"
            raise PermissionError(
                f"OpenProcess failed for all Weixin processes ({detail}). "
                "Run the bot from an elevated PowerShell so SeDebugPrivilege applies."
            )
        self.pids = opened_pids
        self.pid = opened_pids[0]
        self.handle = self.handles[0]
        self.main_pid = _wechat_main_pid(opened_pids) or self.pid

    def close(self) -> None:
        for h in self.handles:
            if h:
                _kernel32.CloseHandle(h)
        self.handles.clear()
        self.handle = 0

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def snapshot(self, *, include_preview: bool = True) -> list[MessageEnvelope]:
        out: list[MessageEnvelope] = []
        local_seen: set[tuple[str, str]] = set()
        for handle, pid in zip(self.handles, self.handle_pids):
            for region in _readable_regions(handle):
                offset = 0
                while offset < region.size:
                    want = min(self.chunk_size, region.size - offset)
                    data = _read(handle, region.base + offset, want)
                    if data is None:
                        break
                    for envelope in find_envelopes(data):
                        key = (envelope.peer, envelope.text)
                        if key in local_seen:
                            continue
                        local_seen.add(key)
                        out.append(envelope)
                    offset += want
            if not include_preview or pid != self.main_pid:
                continue
            for region in _readable_regions(
                handle,
                private_only=True,
                writable_only=True,
                include_mapped=False,
                max_region_size=64 * 1024 * 1024,
            ):
                offset = 0
                while offset < region.size:
                    want = min(self.chunk_size, region.size - offset)
                    data = _read(handle, region.base + offset, want)
                    if data is None:
                        break
                    if b"wxid_" not in data and b"@chatroom" not in data and b"filehelper" not in data:
                        offset += want
                        continue
                    for envelope in find_preview_envelopes(data):
                        key = (envelope.peer, envelope.text)
                        if key in local_seen:
                            continue
                        local_seen.add(key)
                        out.append(envelope)
                    offset += want
        return out

    def prime_baseline(self) -> int:
        envelopes = self.snapshot(include_preview=True)
        with self._lock:
            for env in envelopes:
                self._seen.add((env.peer, env.text))
        return len(envelopes)

    def fresh(self) -> list[MessageEnvelope]:
        envelopes = self.snapshot()
        new: list[MessageEnvelope] = []
        with self._lock:
            for env in envelopes:
                key = (env.peer, env.text)
                if key in self._seen:
                    continue
                self._seen.add(key)
                new.append(env)
        return new

    def mark_seen(self, peer: str, text: str) -> None:
        with self._lock:
            self._seen.add((peer, text))

    def watch(self, callback, *, poll_seconds: float = 1.5, stop_event: threading.Event | None = None) -> None:
        stop_event = stop_event or threading.Event()
        baseline = self.prime_baseline()
        LOGGER.info("memory hook baseline: %d envelopes recorded", baseline)
        while not stop_event.is_set():
            try:
                fresh = self.fresh()
            except Exception:
                LOGGER.exception("memory snapshot failed")
                stop_event.wait(poll_seconds)
                continue
            for env in fresh:
                try:
                    callback(env)
                except Exception:
                    LOGGER.exception("memory hook callback failed")
            stop_event.wait(poll_seconds)
