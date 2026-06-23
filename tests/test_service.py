from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from wechat_bot.config import Settings
from wechat_bot.models import HttpAction, IncomingMessage, IntentType, ParsedIntent, ScheduleKind, TaskSchedule
from wechat_bot.service import BotService
from wechat_bot.storage import Storage


class FakeDeepSeek:
    def __init__(self, intent: ParsedIntent):
        self.intent = intent
        self.chat_calls = []
        self.parse_calls = []

    def parse_intent(self, text, now):
        self.parse_calls.append(text)
        return self.intent

    def chat(self, text):
        self.chat_calls.append(text)
        return f"chat:{text}"


class FakeMessenger:
    def __init__(self):
        self.sent = []

    def send_text(self, room_id, text):
        self.sent.append((room_id, text))


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        DEEPSEEK_API_KEY="test",
        SQLITE_PATH=tmp_path / "bot.sqlite3",
        BOT_DISPLAY_NAME="机器人",
        MAX_TASKS_PER_USER=2,
    )


def test_group_without_mention_is_ignored(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    service = BotService(settings, storage, FakeDeepSeek(ParsedIntent(intent=IntentType.HELP)), messenger)

    service.handle_message(IncomingMessage(room_id="g@chatroom", sender="u", content="你好", is_group=True))

    assert messenger.sent == []


def test_group_with_mention_is_handled(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    service = BotService(settings, storage, FakeDeepSeek(ParsedIntent(intent=IntentType.HELP)), messenger)

    service.handle_message(IncomingMessage(room_id="g@chatroom", sender="u", content="@机器人 帮助", is_group=True))

    assert messenger.sent
    assert "可用指令" in messenger.sent[0][1]


def test_create_task_persists(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    run_at = datetime.now(ZoneInfo("Asia/Shanghai")) + timedelta(hours=1)
    intent = ParsedIntent(
        intent=IntentType.CREATE_TASK,
        title="天气",
        action=HttpAction(url="https://example.com"),
        schedule=TaskSchedule(kind=ScheduleKind.ONCE, run_at=run_at),
    )
    service = BotService(settings, storage, FakeDeepSeek(intent), messenger)
    service.start()
    try:
        service.handle_message(IncomingMessage(room_id="u", sender="u", content="一小时后查天气", is_group=False))
    finally:
        service.stop()

    tasks = storage.list_tasks("u")
    assert len(tasks) == 1
    assert tasks[0].title == "天气"
    assert "任务 1 已创建" in messenger.sent[0][1]


def test_list_tasks(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    action = HttpAction(url="https://example.com")
    schedule = TaskSchedule(kind=ScheduleKind.INTERVAL, interval_seconds=3600)
    storage.add_task("u", "u", "测试任务", "原始指令", action, schedule, None)
    service = BotService(settings, storage, FakeDeepSeek(ParsedIntent(intent=IntentType.LIST_TASKS)), messenger)

    service.handle_message(IncomingMessage(room_id="u", sender="u", content="查看我的任务", is_group=False))

    assert "测试任务" in messenger.sent[0][1]


def test_chat_intent_reuses_parsed_reply(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    deepseek = FakeDeepSeek(ParsedIntent(intent=IntentType.CHAT, reply="直接回复"))
    service = BotService(settings, storage, deepseek, messenger)

    service.handle_message(IncomingMessage(room_id="u", sender="u", content="你好", is_group=False))

    assert messenger.sent == [("u", "直接回复")]
    assert deepseek.chat_calls == []


def test_fast_daily_task_creation_skips_deepseek(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    deepseek = FakeDeepSeek(ParsedIntent(intent=IntentType.CHAT, reply="不应调用"))
    service = BotService(settings, storage, deepseek, messenger)
    service.start()
    try:
        service.handle_message(
            IncomingMessage(room_id="u", sender="u", content="每天早上9点帮我查询美元兑人民币汇率", is_group=False)
        )
    finally:
        service.stop()

    tasks = storage.list_tasks("u")
    assert len(tasks) == 1
    assert tasks[0].title == "美元兑人民币汇率"
    assert tasks[0].schedule.kind == ScheduleKind.DAILY
    assert tasks[0].schedule.time_of_day == "09:00"
    assert "任务 1 已创建" in messenger.sent[0][1]
    assert deepseek.parse_calls == []


def test_fast_interval_task_creation_skips_deepseek(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    deepseek = FakeDeepSeek(ParsedIntent(intent=IntentType.CHAT, reply="不应调用"))
    service = BotService(settings, storage, deepseek, messenger)
    service.start()
    try:
        service.handle_message(IncomingMessage(room_id="u", sender="u", content="每隔30分钟帮我查询AI热点", is_group=False))
    finally:
        service.stop()

    tasks = storage.list_tasks("u")
    assert len(tasks) == 1
    assert tasks[0].title == "AI热点"
    assert tasks[0].schedule.kind == ScheduleKind.INTERVAL
    assert tasks[0].schedule.interval_seconds == 1800
    assert deepseek.parse_calls == []


def test_fast_search_skips_intent_parsing(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    deepseek = FakeDeepSeek(ParsedIntent(intent=IntentType.CHAT, reply="不应调用"))
    service = BotService(settings, storage, deepseek, messenger)
    captured = {}

    def fake_execute(original_text, action):
        captured["original_text"] = original_text
        captured["params"] = action.params
        return "查询结果"

    service.executor.execute = fake_execute

    service.handle_message(IncomingMessage(room_id="u", sender="u", content="帮我查询全球ai热点", is_group=False))

    assert messenger.sent == [("u", "查询结果")]
    assert captured == {"original_text": "帮我查询全球ai热点", "params": {"q": "全球ai热点", "setlang": "zh-Hans"}}
    assert deepseek.parse_calls == []


def test_weather_query_uses_weather_api(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    deepseek = FakeDeepSeek(ParsedIntent(intent=IntentType.CHAT, reply="不应调用"))
    service = BotService(settings, storage, deepseek, messenger)
    captured = {}

    def fake_execute(original_text, action):
        captured["url"] = str(action.url)
        captured["params"] = action.params
        return "上海未来5天天气"

    service.executor.execute = fake_execute

    service.handle_message(IncomingMessage(room_id="u", sender="u", content="上海五天天气", is_group=False))

    assert messenger.sent == [("u", "上海未来5天天气")]
    assert captured["url"] == "https://api.open-meteo.com/v1/forecast"
    assert captured["params"]["_kind"] == "weather"
    assert captured["params"]["_city"] == "上海"
    assert captured["params"]["forecast_days"] == 5
    assert deepseek.parse_calls == []
