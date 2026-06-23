from __future__ import annotations

import logging
import re
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import Settings
from .deepseek import DeepSeekClient
from .executor import NetworkExecutor
from .models import HttpAction, HttpMethod, IncomingMessage, IntentType, ParsedIntent, ScheduleKind, TaskSchedule
from .scheduler import TaskScheduler, calculate_next_run
from .storage import Storage, utc_now

LOGGER = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")


CITY_COORDS = {
    "上海": (31.2304, 121.4737),
    "北京": (39.9042, 116.4074),
    "广州": (23.1291, 113.2644),
    "深圳": (22.5431, 114.0579),
    "杭州": (30.2741, 120.1551),
    "南京": (32.0603, 118.7969),
    "苏州": (31.2989, 120.5853),
    "成都": (30.5728, 104.0668),
    "重庆": (29.5630, 106.5516),
    "武汉": (30.5928, 114.3055),
    "西安": (34.3416, 108.9398),
    "天津": (39.3434, 117.3616),
    "青岛": (36.0671, 120.3826),
    "厦门": (24.4798, 118.0894),
    "长沙": (28.2282, 112.9388),
    "郑州": (34.7466, 113.6254),
}


class BotService:
    def __init__(self, settings: Settings, storage: Storage, deepseek: DeepSeekClient, messenger):
        self.settings = settings
        self.storage = storage
        self.deepseek = deepseek
        self.messenger = messenger
        self.executor = NetworkExecutor(settings, deepseek)
        self.scheduler = TaskScheduler(storage, self.executor, self.messenger.send_text)
        self.user_locks: dict[str, threading.Semaphore] = {}
        self.lock = threading.Lock()

    def start(self) -> None:
        self.scheduler.start()

    def stop(self) -> None:
        self.scheduler.shutdown()

    def handle_message(self, message: IncomingMessage) -> None:
        if not self._should_handle(message):
            return
        text = self._strip_mention(message.content)
        if not text:
            return
        LOGGER.info("Handling message sender=%s room=%s text=%r", message.sender, message.room_id, text[:200])
        self.storage.add_message(message.room_id, message.sender, text)
        try:
            reply = self._with_user_limit(message.sender, lambda: self._process_text(message, text))
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("Failed to handle message")
            reply = f"处理失败：{str(exc)[:500]}"
        if reply:
            try:
                self.messenger.send_text(message.room_id, reply)
                LOGGER.info("Reply sent room=%s chars=%d", message.room_id, len(reply))
            except Exception:
                LOGGER.exception("Failed to send reply room=%s text=%r", message.room_id, reply[:500])
                raise

    def _process_text(self, message: IncomingMessage, text: str) -> str:
        fast_intent = self._parse_fast_intent(text)
        if fast_intent is not None:
            LOGGER.info("Parsed fast intent=%s sender=%s room=%s", fast_intent.intent, message.sender, message.room_id)
            return self._handle_intent(message, text, fast_intent)
        intent = self.deepseek.parse_intent(text, datetime.now(SHANGHAI))
        LOGGER.info("Parsed intent=%s sender=%s room=%s", intent.intent, message.sender, message.room_id)
        return self._handle_intent(message, text, intent)

    def _handle_intent(self, message: IncomingMessage, text: str, intent: ParsedIntent) -> str:
        if intent.intent == IntentType.HELP:
            return intent.reply or self._help_text()
        if intent.intent == IntentType.CHAT:
            if intent.reply:
                return intent.reply
            try:
                return self.deepseek.chat(text)
            except Exception:
                LOGGER.exception("Chat generation failed, using fallback")
                return intent.reply or "我可以帮你联网查询、创建定时任务、查看或删除任务。"
        if intent.intent == IntentType.LIST_TASKS:
            return self._list_tasks(message.sender)
        if intent.intent == IntentType.DELETE_TASK:
            return self._set_status(message.sender, intent.task_id, "deleted", "已删除")
        if intent.intent == IntentType.PAUSE_TASK:
            return self._set_status(message.sender, intent.task_id, "paused", "已暂停")
        if intent.intent == IntentType.RESUME_TASK:
            task_id = intent.task_id
            if task_id is None:
                return "请告诉我要恢复的任务编号。"
            ok = self.storage.set_task_status(message.sender, task_id, "active")
            task = self.storage.get_task(task_id)
            if ok and task:
                self.scheduler.add_or_update_job(task)
                return f"任务 {task_id} 已恢复。"
            return f"没有找到属于你的任务 {task_id}。"
        if intent.intent == IntentType.EXECUTE_NOW:
            return self._execute_now(message, text, intent)
        if intent.intent == IntentType.CREATE_TASK:
            return self._create_task(message, text, intent)
        return "暂时无法理解这个指令。"

    def _parse_fast_intent(self, text: str) -> ParsedIntent | None:
        normalized = text.strip()
        if re.match(r"^(查看|列出|我的).*(任务|定时)", normalized):
            return ParsedIntent(intent=IntentType.LIST_TASKS)
        m = re.match(r"^(删除|取消|停止)\s*任务\s*(\d+)", normalized)
        if m:
            return ParsedIntent(intent=IntentType.DELETE_TASK, task_id=int(m.group(2)))
        m = re.match(r"^(暂停)\s*任务\s*(\d+)", normalized)
        if m:
            return ParsedIntent(intent=IntentType.PAUSE_TASK, task_id=int(m.group(2)))
        m = re.match(r"^(恢复|继续)\s*任务\s*(\d+)", normalized)
        if m:
            return ParsedIntent(intent=IntentType.RESUME_TASK, task_id=int(m.group(2)))
        task = self._parse_fast_create_task(normalized)
        if task is None:
            weather = self._parse_weather_query(normalized)
            if weather is not None:
                city, days = weather
                return ParsedIntent(
                    intent=IntentType.EXECUTE_NOW,
                    title=f"{city}{days}天天气",
                    action=self._weather_action(city, days),
                )
            query = self._parse_fast_search_query(normalized)
            if query is None:
                return None
            return ParsedIntent(
                intent=IntentType.EXECUTE_NOW,
                title=query,
                action=self._search_action(query),
            )
        title, schedule = task
        return ParsedIntent(
            intent=IntentType.CREATE_TASK,
            title=title,
            action=self._search_action(title),
            schedule=schedule,
        )

    def _parse_fast_create_task(self, text: str) -> tuple[str, TaskSchedule] | None:
        m = re.match(
            r"^每(?:隔)?\s*(\d+)\s*(秒|分钟|小时|天|周)\s*(?:帮我|帮忙|给我|提醒我|查询|查|搜索|搜|看一下)?\s*(.+)$",
            text,
        )
        if m:
            amount = int(m.group(1))
            unit = m.group(2)
            title = self._clean_task_title(m.group(3))
            seconds = amount * {"秒": 1, "分钟": 60, "小时": 3600, "天": 86400, "周": 604800}[unit]
            return title, TaskSchedule(kind=ScheduleKind.INTERVAL, interval_seconds=seconds)

        m = re.match(
            r"^每(?:天|日)\s*(?:(早上|上午|中午|下午|晚上)?)\s*(\d{1,2})(?:点|:)(\d{1,2})?分?\s*(?:帮我|帮忙|给我|提醒我|查询|查|搜索|搜|看一下)?\s*(.+)$",
            text,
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

        m = re.match(r"^每(天|日|小时)\s*(?:帮我|帮忙|给我|提醒我|查询|查|搜索|搜|看一下)?\s*(.+)$", text)
        if m:
            title = self._clean_task_title(m.group(2))
            if m.group(1) == "小时":
                return title, TaskSchedule(kind=ScheduleKind.INTERVAL, interval_seconds=3600)
            return title, TaskSchedule(kind=ScheduleKind.DAILY, time_of_day="09:00")
        return None

    @staticmethod
    def _clean_task_title(value: str) -> str:
        cleaned = re.sub(r"^[，,。；;：:\s]+|[，,。；;：:\s]+$", "", value).strip()
        cleaned = re.sub(r"^(?:帮我|帮忙|给我|提醒我|查询|查|搜索|搜|看一下)\s*", "", cleaned)
        return cleaned[:80]

    def _parse_fast_search_query(self, text: str) -> str | None:
        m = re.match(r"^(?:帮我|帮忙|给我)?\s*(?:查询|查|搜索|搜|看一下)\s*(.+)$", text)
        if not m:
            return None
        query = self._clean_task_title(m.group(1))
        return query or None

    def _parse_weather_query(self, text: str) -> tuple[str, int] | None:
        query = self._clean_task_title(text)
        if "天气" not in query:
            return None
        days = self._extract_forecast_days(query)
        city_part = re.sub(r"天气.*$", "", query)
        city_part = re.sub(r"(?:未来)?(?:\d+|[一二两三四五六七八九十]+)天", "", city_part)
        city_part = city_part.replace("今天", "").replace("明天", "").replace("后天", "")
        city_part = re.sub(r"^(?:未来)?", "", city_part)
        city_part = re.sub(r"[的\s]+$", "", city_part).strip()
        for city in sorted(CITY_COORDS, key=len, reverse=True):
            if city in city_part or city in query:
                return city, days
        return None

    @staticmethod
    def _extract_forecast_days(query: str) -> int:
        if "一周" in query or "7天" in query or "七天" in query:
            return 7
        m = re.search(r"(\d+)\s*天", query)
        if m:
            return max(1, min(int(m.group(1)), 7))
        m = re.search(r"([一二两三四五六七八九十]+)\s*天", query)
        if m:
            values = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
            total = sum(values.get(ch, 0) for ch in m.group(1))
            return max(1, min(total or 1, 7))
        return 1

    @staticmethod
    def _search_action(query: str) -> HttpAction:
        return HttpAction(
            method=HttpMethod.GET,
            url="https://www.bing.com/search",
            params={"q": query, "setlang": "zh-Hans"},
            summarize_instruction=f"用中文简洁回答这个查询需求：{query}",
        )

    @staticmethod
    def _weather_action(city: str, days: int) -> HttpAction:
        latitude, longitude = CITY_COORDS[city]
        return HttpAction(
            method=HttpMethod.GET,
            url="https://api.open-meteo.com/v1/forecast",
            params={
                "_kind": "weather",
                "_city": city,
                "latitude": latitude,
                "longitude": longitude,
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max,wind_speed_10m_max",
                "timezone": "Asia/Shanghai",
                "forecast_days": days,
            },
            summarize_instruction=f"用中文回答{city}未来{days}天天气。",
        )

    def _execute_now(self, message: IncomingMessage, text: str, intent: ParsedIntent) -> str:
        if intent.action is None:
            return intent.reply or "没有识别到可执行的联网请求。"
        started = utc_now()
        try:
            result = self.executor.execute(text, intent.action)
            self.storage.add_execution_log(None, message.sender, message.room_id, text, "success", result, None, started, utc_now())
            return result
        except Exception as exc:  # noqa: BLE001
            self.storage.add_execution_log(None, message.sender, message.room_id, text, "failed", None, str(exc), started, utc_now())
            raise

    def _create_task(self, message: IncomingMessage, text: str, intent: ParsedIntent) -> str:
        if intent.action is None or intent.schedule is None:
            return intent.reply or "没有识别到完整的任务动作和时间。"
        if self.storage.count_active_tasks(message.sender) >= self.settings.max_tasks_per_user:
            return f"你的任务数量已达到上限 {self.settings.max_tasks_per_user} 个。"
        title = intent.title or text[:40]
        next_run = calculate_next_run(intent.schedule, datetime.now(SHANGHAI))
        if intent.schedule.kind == ScheduleKind.ONCE and next_run is None:
            return "没有识别到有效的执行时间。"
        task = self.storage.add_task(message.sender, message.room_id, title, text, intent.action, intent.schedule, next_run)
        self.scheduler.add_or_update_job(task)
        next_run_text = task.next_run_at.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S") if task.next_run_at else "按间隔调度"
        return f"任务 {task.id} 已创建：{task.title}\n下次执行：{next_run_text}"

    def _list_tasks(self, owner: str) -> str:
        tasks = self.storage.list_tasks(owner)
        if not tasks:
            return "你还没有任务。"
        lines = ["你的任务："]
        for task in tasks[:20]:
            next_run = task.next_run_at.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M") if task.next_run_at else "-"
            lines.append(f"{task.id}. [{task.status}] {task.title} | 下次：{next_run}")
        return "\n".join(lines)

    def _set_status(self, owner: str, task_id: int | None, status: str, label: str) -> str:
        if task_id is None:
            return "请告诉我要操作的任务编号。"
        ok = self.storage.set_task_status(owner, task_id, status)
        if ok:
            if status in {"deleted", "paused"}:
                self.scheduler.remove_job(task_id)
            return f"任务 {task_id} {label}。"
        return f"没有找到属于你的任务 {task_id}。"

    def _with_user_limit(self, owner: str, fn):
        with self.lock:
            sem = self.user_locks.setdefault(owner, threading.Semaphore(self.settings.max_concurrent_jobs_per_user))
        if not sem.acquire(blocking=False):
            return "你当前有较多任务正在执行，请稍后再试。"
        try:
            return fn()
        finally:
            sem.release()

    def _should_handle(self, message: IncomingMessage) -> bool:
        if not message.is_group:
            return True
        if message.mentioned_me:
            return True
        content = message.content or ""
        name = re.escape(self.settings.bot_display_name)
        return bool(re.search(rf"@{name}(\s|\u2005|\u2002|$)", content))

    def _strip_mention(self, content: str) -> str:
        name = re.escape(self.settings.bot_display_name)
        cleaned = re.sub(rf"@{name}[\s\u2005\u2002]*", "", content).strip()
        return cleaned

    def _help_text(self) -> str:
        return (
            "可用指令：\n"
            "1. @机器人 帮我查一下今天北京天气\n"
            "2. @机器人 每天早上9点查美元兑人民币汇率\n"
            "3. 查看我的任务\n"
            "4. 删除任务 3 / 暂停任务 3 / 恢复任务 3"
        )
