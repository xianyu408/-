from __future__ import annotations

import logging
import hashlib
import re
import threading
import time as _time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .codex_client import CodexClient, ResumeFailed
from .config import Settings
from .models import (
    HttpAction, HttpMethod, IncomingMessage,
    ScheduleKind, TaskSchedule,
)
from .scheduler import TaskScheduler, calculate_next_run
from .storage import Storage, utc_now

LOGGER = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")

_GREETING_RE = re.compile(
    r'^\s*(你好|在吗|嗨|hi|hello|你是谁|你是|你叫什么|邦布|2233|早上好|下午好|晚上好|嘿)\s*[。！？!?]*\s*$',
    re.IGNORECASE,
)

_MEANINGFUL_RE = re.compile(r'[?？一-鿿]{3,}|帮|查|搜|找|告诉|怎么|什么|哪|谁|啥')


class CodexBotService:
    def __init__(self, settings: Settings, storage: Storage, messenger):
        self.settings = settings
        self.storage = storage
        self.messenger = messenger
        self.codex = CodexClient(settings)
        self.room_locks: dict[str, threading.Semaphore] = {}
        self.lock = threading.Lock()
        self.scheduler = TaskScheduler(
            storage,
            _CodexTaskExecutor(self),
            messenger.send_text,
        )
        self._recent_outbound: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._outbound_dedup_ttl: float = 10 * 60.0

    def start(self) -> None:
        self._load_recent_outbound_history()
        self.scheduler.start()
        LOGGER.info("Codex backend started (with scheduler)")

    def stop(self) -> None:
        self.scheduler.shutdown()
        LOGGER.info("Codex backend stopped")

    def handle_message(self, message: IncomingMessage) -> None:
        if self._is_recent_outbound(message) or _looks_like_bot_identity_reply(message.content):
            LOGGER.info("Ignoring echoed outbound message room=%s sender=%s", message.room_id, message.sender)
            return
        if not self._should_handle(message):
            return
        text = self._strip_mention(message.content)
        if not text:
            return
        self.storage.add_message(message.room_id, message.sender, text)
        started = utc_now()
        try:
            reply = self._with_room_limit(
                message.room_id,
                lambda: self._run_for_room(message, text),
            )
            self.storage.add_execution_log(None, message.sender, message.room_id, text, "success", reply, None, started, utc_now())
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("Codex handling failed")
            reply = f"Codex 执行失败：{str(exc)[:1000]}"
            self.storage.add_execution_log(None, message.sender, message.room_id, text, "failed", None, str(exc), started, utc_now())
        self._remember_outbound(message.room_id, reply)
        self.messenger.send_text(message.room_id, reply)

    def _remember_outbound(self, room_id: str, text: str) -> None:
        now = _time.monotonic()
        self._recent_outbound[(room_id, _norm_text(text))] = now
        self._prune_recent_outbound(now)

    def _load_recent_outbound_history(self) -> None:
        now = _time.monotonic()
        for row in self.storage.list_recent_execution_results(200):
            self._recent_outbound[(row["room_id"], _norm_text(row["result"]))] = now
        self._prune_recent_outbound(now)

    def _is_recent_outbound(self, message: IncomingMessage) -> bool:
        now = _time.monotonic()
        self._prune_recent_outbound(now)
        incoming = _norm_text(message.content)
        key = (message.room_id, incoming)
        if key in self._recent_outbound:
            self._recent_outbound.move_to_end(key)
            return True
        for (room_id, outbound), _created in self._recent_outbound.items():
            if room_id != message.room_id:
                continue
            if _same_or_near_echo(incoming, outbound):
                return True
        return False

    def _prune_recent_outbound(self, now: float) -> None:
        while self._recent_outbound:
            _key, created = next(iter(self._recent_outbound.items()))
            if now - created <= self._outbound_dedup_ttl and len(self._recent_outbound) <= 200:
                break
            self._recent_outbound.popitem(last=False)

    def _run_for_room(self, message: IncomingMessage, text: str) -> str:
        """Run Codex in this conversation's isolated workdir and thread."""
        workdir = self._session_workdir(message.room_id)
        thread_id = None
        if self.settings.codex_resume_threads:
            session = self.storage.get_session(message.room_id)
            thread_id = session.get("thread_id") if session else None
        try:
            result = self.codex.run(
                text,
                sender=message.sender,
                room_id=message.room_id,
                workdir=workdir,
                thread_id=thread_id,
            )
        except ResumeFailed:
            LOGGER.warning("resume failed for room=%s; starting a fresh thread", message.room_id)
            self.storage.clear_session_thread(message.room_id)
            result = self.codex.run(
                text,
                sender=message.sender,
                room_id=message.room_id,
                workdir=workdir,
                thread_id=None,
            )
        if self.settings.codex_resume_threads and result.thread_id:
            self.storage.set_session_thread(message.room_id, result.thread_id)
        return result.reply

    def _session_workdir(self, room_id: str) -> Path:
        """Return (and create) the isolated working directory for a room.

        When isolation is disabled, fall back to the single shared
        CODEX_WORKDIR for backward compatibility.
        """
        if not self.settings.codex_isolate_sessions:
            return self.settings.codex_workdir
        sessions_root = self.settings.codex_sessions_root.resolve()
        existing = self.storage.get_session(room_id)
        if existing and existing.get("workdir") and _is_under(Path(existing["workdir"]), sessions_root):
            workdir = Path(existing["workdir"])
        else:
            workdir = sessions_root / _safe_dir_name(room_id)
            self.storage.upsert_session_workdir(room_id, str(workdir))
            self.storage.clear_session_thread(room_id)
        workdir.mkdir(parents=True, exist_ok=True)
        return workdir

    def _with_room_limit(self, room_id: str, fn):
        with self.lock:
            sem = self.room_locks.setdefault(room_id, threading.Semaphore(1))
        if not sem.acquire(blocking=False):
            return "你当前有 Codex 任务正在执行，请稍后再试。"
        try:
            return fn()
        finally:
            sem.release()

    # ---- Task management ----

    def _is_greeting(self, text):
        return bool(_GREETING_RE.match(text.strip()))

    def _is_meaningful(self, text):
        return len(text.strip()) >= 4 and bool(_MEANINGFUL_RE.search(text))

    def _detect_task_intent(self, text):
        """Regex-based task command detection."""
        m = re.match(
            r'(?:(?:æ¯|æ¯é)\s*(\d+)\s*(?:ä¸ª)?\s*(å°æ¶|åé|ç§|å¤©|å¨)|æ¯å¤©|æ¯å°æ¶)'
            r'\s*(?:å¸®?æ?)?\s*(æ¥è¯¢|æ£æ¥|æ±æ¥|æå|è·å|æç´¢|ç\s*ä¸ä¸?)?\s*(.+)',
            text,
        )
        if m:
            n_str, unit, verb, desc = m.groups()
            if not n_str and not unit:
                if 'å°æ¶' in text:
                    interval = 3600
                    unit = 'å°æ¶'
                else:
                    interval = 86400
                    unit = 'å¤©'
            else:
                n = int(n_str) if n_str else 1
                unit_map = {'ç§': 1, 'åé': 60, 'å°æ¶': 3600, 'å¤©': 86400, 'å¨': 604800}
                interval = n * unit_map.get(unit, 3600)
            return {
                "type": "create",
                "title": desc.strip()[:40],
                "interval_seconds": interval,
                "description": f"æ¯{interval // 3600}å°æ¶" if interval >= 3600 else f"æ¯{interval // 60}åé",
            }
        if re.match(r"(æ¥ç|ååº|æç)(ä»»å¡|å®æ¶)", text):
            return {"type": "list"}
        m = re.match(r"(?:å é¤|åæ¶|åæ­¢)\s*ä»»å¡\s*(\d+)", text)
        if m:
            return {"type": "delete", "task_id": int(m.group(1))}
        return None

    def _handle_task_intent(self, message, text, intent):
        if intent is None:
            return None
        if intent["type"] == "list":
            tasks = self.storage.list_tasks(message.sender)
            if not tasks:
                return "You have no scheduled tasks yet."
            lines = ["Your scheduled tasks:"]
            for task in tasks[:10]:
                nr = task.next_run_at.astimezone(SHANGHAI).strftime("%m-%d %H:%M") if task.next_run_at else "-"
                lines.append(f"{task.id}. [{task.status}] {task.title} | next: {nr}")
            return chr(10).join(lines)
        if intent["type"] == "delete":
            tid = intent["task_id"]
            ok = self.storage.set_task_status(message.sender, tid, "deleted")
            if ok:
                self.scheduler.remove_job(tid)
                return f"Task {tid} deleted."
            return f"Task {tid} not found."
        if intent["type"] == "create":
            if self.storage.count_active_tasks(message.sender) >= self.settings.max_tasks_per_user:
                return f"Task limit reached ({self.settings.max_tasks_per_user})."
            title = intent["title"]
            interval = intent["interval_seconds"]
            schedule = TaskSchedule(kind=ScheduleKind.INTERVAL, interval_seconds=interval)
            next_run = calculate_next_run(schedule, datetime.now(SHANGHAI))
            dummy_action = HttpAction(method=HttpMethod.GET, url="https://example.com")
            task = self.storage.add_task(
                message.sender, message.room_id, title, text,
                dummy_action, schedule, next_run,
            )
            self.scheduler.add_or_update_job(task)
            nr_text = next_run.astimezone(SHANGHAI).strftime("%m-%d %H:%M") if next_run else "interval"
            return f"Scheduled task {task.id} created: {title}\nInterval: {intent['description']}\nNext run: {nr_text}"
        return None

    def _extract_task_marker(self, reply):
        m = re.search(r'\xe5\xae\x9a\xe6\x97\xb6:\s*(.+?)\s*\|\s*(.+?)\]', reply)
        if not m:
            return None
        period_str = m.group(1).strip()
        desc = m.group(2).strip()
        interval = 3600
        for unit, secs in [('å°æ¶', 3600), ('åé', 60), ('ç§', 1), ('å¤©', 86400), ('å¨', 604800)]:
            pm = re.match(rf"(?:æ¯|æ¯é)?\s*(\d+)?\s*{unit}", period_str)
            if pm:
                n = int(pm.group(1)) if pm.group(1) else 1
                interval = n * secs
                break
        return {"type": "create", "title": desc[:40], "interval_seconds": interval}

    def _create_task_from_marker(self, message, text, info):
        if self.storage.count_active_tasks(message.sender) >= self.settings.max_tasks_per_user:
            return
        interval = info["interval_seconds"]
        schedule = TaskSchedule(kind=ScheduleKind.INTERVAL, interval_seconds=interval)
        next_run = calculate_next_run(schedule, datetime.now(SHANGHAI))
        dummy_action = HttpAction(method=HttpMethod.GET, url="https://example.com")
        task = self.storage.add_task(
            message.sender, message.room_id, info["title"], text,
            dummy_action, schedule, next_run,
        )
        self.scheduler.add_or_update_job(task)
        LOGGER.info("Auto-created scheduled task %d: %s (interval=%ds)", task.id, info["title"], interval)

    def _should_handle(self, message: IncomingMessage) -> bool:
        if not message.is_group:
            return True
        if message.mentioned_me:
            return True
        name = re.escape(self.settings.bot_display_name)
        return bool(re.search(rf"@{name}(\s|\u2005|\u2002|$)", message.content or ""))

    def _strip_mention(self, content: str) -> str:
        name = re.escape(self.settings.bot_display_name)
        return re.sub(rf"@{name}[\s\u2005\u2002]*", "", content or "").strip()


def _safe_dir_name(room_id: str) -> str:
    """Map a wxid/group id to a filesystem-safe, collision-resistant folder."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", room_id).strip("_") or "session"
    digest = hashlib.sha1(room_id.encode("utf-8")).hexdigest()[:8]
    return f"{safe[:40]}_{digest}"


def _norm_text(text: str) -> str:
    return " ".join((text or "").split())


def _same_or_near_echo(incoming: str, outbound: str) -> bool:
    if not incoming or not outbound:
        return False
    if incoming == outbound:
        return True
    if len(incoming) >= 20 and incoming in outbound:
        return True
    if len(outbound) >= 20 and outbound in incoming:
        return True
    return False


def _looks_like_bot_identity_reply(text: str) -> bool:
    normalized = _norm_text(text)
    if "邦布2233" not in normalized:
        return False
    identity_terms = ("我是", "智能 AI 助手", "微信智能", "可以直接", "直接发", "帮你处理", "有什么事")
    return any(term in normalized for term in identity_terms)


def _is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent)
    except ValueError:
        return False
    return True

class _CodexTaskExecutor:
    """Duck-typed executor that runs Codex for scheduled tasks."""

    def __init__(self, service: CodexBotService):
        self.service = service

    def execute(self, original_text: str, action) -> str:
        tasks = self.service.storage.list_active_tasks()
        for task in tasks:
            if task.original_text == original_text:
                workdir = self.service._session_workdir(task.room_id)
                result = self.service.codex.run(
                    f"Scheduled task triggered: {original_text}",
                    sender=task.owner,
                    room_id=task.room_id,
                    workdir=workdir,
                    thread_id=None,
                )
                return result.reply
        result = self.service.codex.run(
            f"Scheduled task triggered: {original_text}",
            sender="scheduler",
            room_id="scheduler",
        )
        return result.reply

