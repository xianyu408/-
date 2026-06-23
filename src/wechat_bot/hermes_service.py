from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import Settings
from .deepseek import DeepSeekClient
from .executor import NetworkExecutor
from .models import IncomingMessage
from .models import HttpAction, HttpMethod, ScheduleKind, TaskSchedule
from .scheduler import TaskScheduler
from .storage import Storage, utc_now


LOGGER = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")


class HermesBotService:
    """Route WeChat messages into the installed Hermes CLI.

    WeChat only handles transport. Hermes owns agent behavior, tools, memory,
    and model routing; DeepSeek is configured in Hermes itself.
    """

    def __init__(self, settings: Settings, storage: Storage, messenger):
        self.settings = settings
        self.storage = storage
        self.messenger = messenger
        self.room_locks: dict[str, threading.Semaphore] = {}
        self.lock = threading.Lock()
        self.deepseek = DeepSeekClient(settings)
        self.executor = NetworkExecutor(settings, self.deepseek)
        self.scheduler = TaskScheduler(storage, self.executor, self.messenger.send_text)

    def start(self) -> None:
        self.scheduler.start()
        LOGGER.info("Hermes CLI backend started executable=%s", self._resolve_executable())

    def stop(self) -> None:
        self.scheduler.shutdown()
        LOGGER.info("Hermes CLI backend stopped")

    def handle_message(self, message: IncomingMessage) -> None:
        if not self._should_handle(message):
            return
        text = self._strip_mention(message.content)
        if not text:
            return
        LOGGER.info("Handling Hermes message sender=%s room=%s text=%r", message.sender, message.room_id, text[:200])
        self.storage.add_message(message.room_id, message.sender, text)
        started = utc_now()
        try:
            local_reply = self._handle_local_command(message, text)
            if local_reply is not None:
                reply = local_reply
            else:
                reply = self._with_room_limit(message.room_id, lambda: self._run_for_room(message, text))
            self.storage.add_execution_log(None, message.sender, message.room_id, text, "success", reply, None, started, utc_now())
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("Hermes handling failed")
            reply = f"Hermes 执行失败：{str(exc)[:1000]}"
            self.storage.add_execution_log(None, message.sender, message.room_id, text, "failed", None, str(exc), started, utc_now())
        self.messenger.send_text(message.room_id, reply)
        LOGGER.info("Hermes reply sent room=%s chars=%d", message.room_id, len(reply))

    def _handle_local_command(self, message: IncomingMessage, text: str) -> str | None:
        if re.search(r"(查看|列出|我的).*(任务|定时)", text):
            tasks = self.storage.list_tasks(message.sender)
            if not tasks:
                return "你还没有任务。"
            lines = ["你的任务："]
            for item in tasks[:20]:
                next_run = item.next_run_at.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M") if item.next_run_at else "-"
                lines.append(f"{item.id}. [{item.status}] {item.title} | 下次：{next_run}")
            return "\n".join(lines)
        m = re.match(r"^(删除|取消|停止)\s*任务\s*(\d+)", text)
        if m:
            task_id = int(m.group(2))
            ok = self.storage.set_task_status(message.sender, task_id, "deleted")
            if ok:
                self.scheduler.remove_job(task_id)
                return f"任务 {task_id} 已删除。"
            return f"没有找到属于你的任务 {task_id}。"
        return None

    @staticmethod
    def _parse_fast_search_query(text: str) -> str | None:
        normalized = text.strip()
        if re.search(r"(搜一下|搜索|查询|查一下|帮我搜|帮我查)", normalized):
            query = re.sub(r"^(?:帮我|给我)?\s*(?:搜一下|搜索|查询|查一下|搜|查)\s*", "", normalized).strip()
            return HermesBotService._clean_search_query(query or normalized)
        if "链接" in normalized and re.search(r"(什么时候|何时|多久|开票|买票|购票)", normalized):
            return HermesBotService._clean_search_query(normalized)
        return None

    @staticmethod
    def _clean_search_query(query: str) -> str:
        cleaned = query.strip()
        cleaned = re.sub(r"^(?:查看|看看|查查|了解一下|帮我|给我)\s*", "", cleaned)
        cleaned = re.sub(r"(?:什么时候|何时|多久)\s*", "", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" ，。？！;；:")
        if re.search(r"bw", cleaned, re.I) and re.search(r"(票|链接|开票|购票|买票)", cleaned):
            year = datetime.now(SHANGHAI).year
            return f"BilibiliWorld BW {year} 开票 购票 官方链接"
        return cleaned or query.strip()

    def _parse_create_task(self, text: str) -> tuple[str, TaskSchedule] | None:
        normalized = text.strip()
        m = re.match(r"^每\s*(\d+)\s*(分钟|小时|天|周)\s*(?:帮我|给我|提醒我|查询|搜索|搜|汇报)?\s*(.+)$", normalized, re.I)
        if m:
            amount = int(m.group(1))
            unit = m.group(2)
            title = self._clean_task_title(m.group(3))
            seconds = amount * {"分钟": 60, "小时": 3600, "天": 86400, "周": 604800}[unit]
            return title, TaskSchedule(kind=ScheduleKind.INTERVAL, interval_seconds=seconds)

        m = re.match(
            r"^每天\s*(?:(早上|上午|中午|下午|晚上)?)\s*(\d{1,2})(?:点|:)(\d{1,2})?分?\s*(?:帮我|给我|提醒我|查询|搜索|搜|汇报)?\s*(.+)$",
            normalized,
            re.I,
        )
        if m:
            part, hour_text, minute_text, title = m.group(1), m.group(2), m.group(3), m.group(4)
            hour = int(hour_text)
            if part in {"下午", "晚上"} and hour < 12:
                hour += 12
            if part == "中午" and hour < 11:
                hour += 12
            minute = int(minute_text or 0)
            return self._clean_task_title(title), TaskSchedule(kind=ScheduleKind.DAILY, time_of_day=f"{hour:02d}:{minute:02d}")

        m = re.match(r"^每(天|小时)\s*(?:帮我|给我|提醒我|查询|搜索|搜|汇报)?\s*(.+)$", normalized, re.I)
        if m:
            title = self._clean_task_title(m.group(2))
            if m.group(1) == "小时":
                return title, TaskSchedule(kind=ScheduleKind.INTERVAL, interval_seconds=3600)
            return title, TaskSchedule(kind=ScheduleKind.DAILY, time_of_day="09:00")
        return None

    @staticmethod
    def _clean_task_title(value: str) -> str:
        cleaned = re.sub(r"^[，。；;：:\s]+|[，。；;：:\s]+$", "", value).strip()
        cleaned = re.sub(r"^(?:帮我|给我|提醒我|查询|搜索|搜|汇报)\s*", "", cleaned)
        return cleaned[:80]

    @staticmethod
    def _search_action(query: str) -> HttpAction:
        return HttpAction(
            method=HttpMethod.GET,
            url="https://www.bing.com/search",
            params={"q": query, "setlang": "zh-Hans"},
            summarize_instruction=f"用中文直接回答这个搜索需求：{query}。优先提取官方链接、时间、购票入口；没有明确结果就说明未搜到可靠信息。",
        )

    def _run_for_room(self, message: IncomingMessage, text: str) -> str:
        prompt = self._build_prompt(text, message.sender, message.room_id)
        command = [self._resolve_executable(), "--yolo", "--ignore-rules", "-t", "web,browser,cronjob"]
        if self.settings.hermes_provider:
            command += ["--provider", self.settings.hermes_provider]
        if self.settings.hermes_model:
            command += ["--model", self.settings.hermes_model]
        command += ["-z", prompt]
        env = os.environ.copy()
        if self.settings.hermes_home:
            env["HERMES_HOME"] = str(self.settings.hermes_home)
        if self.settings.deepseek_api_key and not env.get("DEEPSEEK_API_KEY"):
            env["DEEPSEEK_API_KEY"] = self.settings.deepseek_api_key
        env["HERMES_IGNORE_RULES"] = "1"
        LOGGER.info("Running Hermes command: %s <prompt>", " ".join(command[:-1]))
        with tempfile.TemporaryDirectory(prefix="wechat_hermes_") as tmpdir:
            completed = subprocess.run(
                command,
                cwd=tmpdir,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.settings.hermes_timeout_seconds,
                check=False,
            )
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        if completed.returncode != 0:
            LOGGER.error("Hermes failed stdout=%s stderr=%s", stdout[-4000:], stderr[-4000:])
            raise RuntimeError(f"Hermes 退出码 {completed.returncode}：{stderr[-800:] or stdout[-800:] or '无输出'}")
        reply = stdout.strip()
        if not reply:
            reply = stderr.strip()
        return reply or "Hermes 已执行完成，但没有返回内容。"

    @staticmethod
    def _build_prompt(text: str, sender: str, room_id: str) -> str:
        return "\n\n".join(
            [
                f"微信用户（{sender}，会话 {room_id}）的问题：{text}",
                "只回答上面这一条当前问题；不要沿用、猜测或引用任何旧对话主题。",
                "请直接回复微信用户。不要自我介绍，不要解释系统实现，不要读取本地项目文件。",
                "需要实时信息时使用 Hermes 可用工具联网获取；天气、新闻、搜索结果必须基于实时来源。",
                "如果用户要求创建定时、自动化、提醒或周期任务，必须使用 Hermes 的 cron/cronjob 工具真正创建任务，不要只口头说已创建。",
                "回复中文，简洁自然，适合微信阅读。",
            ]
        )

    def _session_workdir(self, room_id: str) -> Path:
        root = self.settings.hermes_sessions_root.resolve()
        workdir = root / _safe_dir_name(room_id)
        workdir.mkdir(parents=True, exist_ok=True)
        return workdir

    def _with_room_limit(self, room_id: str, fn):
        with self.lock:
            sem = self.room_locks.setdefault(room_id, threading.Semaphore(1))
        if not sem.acquire(blocking=False):
            return "你当前有 Hermes 任务正在执行，请稍后再试。"
        try:
            return fn()
        finally:
            sem.release()

    def _should_handle(self, message: IncomingMessage) -> bool:
        if not message.is_group:
            return True
        if message.mentioned_me:
            return True
        return ("@" + self.settings.bot_display_name) in (message.content or "")

    def _strip_mention(self, content: str) -> str:
        return (content or "").replace("@" + self.settings.bot_display_name, "").strip()

    def _resolve_executable(self) -> str:
        candidate = self.settings.hermes_executable
        path = Path(candidate)
        if path.is_file():
            return str(path)
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
        localappdata = os.environ.get("LOCALAPPDATA")
        if localappdata:
            fallback = Path(localappdata) / "hermes" / "hermes-agent" / "venv" / "Scripts" / "hermes.exe"
            if fallback.is_file():
                return str(fallback)
        raise RuntimeError(f"Hermes executable not found: {candidate!r}")


def _safe_dir_name(room_id: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in room_id).strip("_") or "session"
    digest = hashlib.sha1(room_id.encode("utf-8")).hexdigest()[:8]
    return f"{safe[:40]}_{digest}"
