from __future__ import annotations

from pathlib import Path

from wechat_bot.config import Settings
from wechat_bot.hermes_service import HermesBotService
from wechat_bot.models import IncomingMessage
from wechat_bot.storage import Storage


class FakeMessenger:
    def __init__(self):
        self.sent = []

    def send_text(self, room_id, text):
        self.sent.append((room_id, text))


def test_hermes_routes_message_to_cli(monkeypatch, tmp_path):
    settings = Settings(
        BOT_BACKEND="hermes",
        DEEPSEEK_API_KEY="test",
        SQLITE_PATH=tmp_path / "bot.sqlite3",
        HERMES_EXECUTABLE="hermes.exe",
        HERMES_HOME=tmp_path / "home",
        HERMES_SESSIONS_ROOT=tmp_path / "sessions",
        HERMES_MODEL="deepseek-chat",
        HERMES_PROVIDER="custom",
    )
    messenger = FakeMessenger()
    service = HermesBotService(settings, Storage(settings.sqlite_path), messenger)
    monkeypatch.setattr(service, "_resolve_executable", lambda: "hermes.exe")
    calls = {}

    class Completed:
        returncode = 0
        stdout = "Hermes回复"
        stderr = ""

    def fake_run(command, **kwargs):
        calls["command"] = command
        calls["cwd"] = kwargs["cwd"]
        calls["env"] = kwargs["env"]
        return Completed()

    monkeypatch.setattr("subprocess.run", fake_run)

    service.handle_message(IncomingMessage(room_id="wxid_a", sender="u", content="上海五天天气"))

    assert messenger.sent == [("wxid_a", "Hermes回复")]
    assert calls["command"][:8] == ["hermes.exe", "--yolo", "--ignore-rules", "-t", "web,browser,cronjob", "--provider", "custom", "--model"]
    assert calls["command"][8] == "deepseek-chat"
    assert calls["command"][9] == "-z"
    assert Path(calls["cwd"]).name.startswith("wechat_hermes_")
    assert calls["env"]["HERMES_HOME"] == str(tmp_path / "home")
    assert calls["env"]["DEEPSEEK_API_KEY"] == "test"
    assert calls["env"]["HERMES_IGNORE_RULES"] == "1"


def test_hermes_group_requires_mention(tmp_path):
    settings = Settings(
        BOT_BACKEND="hermes",
        DEEPSEEK_API_KEY="test",
        SQLITE_PATH=tmp_path / "bot.sqlite3",
        BOT_DISPLAY_NAME="机器人",
        HERMES_SESSIONS_ROOT=tmp_path / "sessions",
    )
    messenger = FakeMessenger()
    service = HermesBotService(settings, Storage(settings.sqlite_path), messenger)

    service.handle_message(IncomingMessage(room_id="g@chatroom", sender="u", content="天气", is_group=True))

    assert messenger.sent == []


def test_hermes_routes_task_creation_to_cli(monkeypatch, tmp_path):
    settings = Settings(
        BOT_BACKEND="hermes",
        DEEPSEEK_API_KEY="test",
        SQLITE_PATH=tmp_path / "bot.sqlite3",
        HERMES_SESSIONS_ROOT=tmp_path / "sessions",
    )
    messenger = FakeMessenger()
    service = HermesBotService(settings, Storage(settings.sqlite_path), messenger)
    monkeypatch.setattr(service, "_resolve_executable", lambda: "hermes.exe")
    calls = {}

    class Completed:
        returncode = 0
        stdout = "Hermes 已创建 cron 任务"
        stderr = ""

    def fake_run(command, **kwargs):
        calls["command"] = command
        return Completed()

    monkeypatch.setattr("subprocess.run", fake_run)
    service.handle_message(
        IncomingMessage(room_id="wxid_a", sender="u", content="每天9点汇报全球ai热点", is_group=False)
    )

    assert messenger.sent == [("wxid_a", "Hermes 已创建 cron 任务")]
    assert "cronjob" in calls["command"][4]


def test_hermes_routes_search_to_cli(monkeypatch, tmp_path):
    settings = Settings(
        BOT_BACKEND="hermes",
        DEEPSEEK_API_KEY="test",
        SQLITE_PATH=tmp_path / "bot.sqlite3",
        HERMES_SESSIONS_ROOT=tmp_path / "sessions",
    )
    storage = Storage(settings.sqlite_path)
    messenger = FakeMessenger()
    service = HermesBotService(settings, storage, messenger)
    monkeypatch.setattr(service, "_resolve_executable", lambda: "hermes.exe")
    calls = {}

    class Completed:
        returncode = 0
        stdout = "Hermes 搜索结果"
        stderr = ""

    def fake_run(command, **kwargs):
        calls["command"] = command
        return Completed()

    monkeypatch.setattr("subprocess.run", fake_run)
    service.handle_message(
        IncomingMessage(room_id="wxid_a", sender="u", content="帮我搜一下查看bw什么时候开买票链接", is_group=False)
    )

    assert messenger.sent == [("wxid_a", "Hermes 搜索结果")]
    assert calls["command"][9] == "-z"
