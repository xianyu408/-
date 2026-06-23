from __future__ import annotations

import subprocess
import sys
import os
from pathlib import Path

from wechat_bot.codex_service import CodexBotService
from wechat_bot.codex_client import CodexClient, CodexResult
from wechat_bot.config import Settings
from wechat_bot.models import IncomingMessage
from wechat_bot.storage import Storage


class FakeMessenger:
    def __init__(self):
        self.sent = []

    def send_text(self, room_id, text):
        self.sent.append((room_id, text))


class FakeCodex:
    def __init__(self):
        self.calls = []

    def run(self, prompt, sender, room_id, workdir=None, thread_id=None):
        self.calls.append((prompt, sender, room_id))
        return CodexResult(reply=f"Codex收到：{prompt}", thread_id="t-123")


def make_service(tmp_path: Path):
    settings = Settings(
        DEEPSEEK_API_KEY="",
        BOT_BACKEND="codex",
        SQLITE_PATH=tmp_path / "bot.sqlite3",
        BOT_DISPLAY_NAME="机器人",
        CODEX_SESSIONS_ROOT=tmp_path / "sessions",
    )
    messenger = FakeMessenger()
    service = CodexBotService(settings, Storage(settings.sqlite_path), messenger)
    fake_codex = FakeCodex()
    service.codex = fake_codex
    return service, messenger, fake_codex


def test_codex_group_requires_mention(tmp_path):
    service, messenger, fake_codex = make_service(tmp_path)

    service.handle_message(IncomingMessage(room_id="g@chatroom", sender="u", content="改一下代码", is_group=True))

    assert messenger.sent == []
    assert fake_codex.calls == []


def test_codex_group_mention_routes_prompt(tmp_path):
    service, messenger, fake_codex = make_service(tmp_path)

    service.handle_message(IncomingMessage(room_id="g@chatroom", sender="u", content="@机器人 改一下代码", is_group=True))

    assert fake_codex.calls == [("改一下代码", "u", "g@chatroom")]
    assert messenger.sent == [("g@chatroom", "Codex收到：改一下代码")]


def test_codex_private_routes_directly(tmp_path):
    service, messenger, fake_codex = make_service(tmp_path)

    service.handle_message(IncomingMessage(room_id="u", sender="u", content="跑测试", is_group=False))

    assert fake_codex.calls == [("跑测试", "u", "u")]
    assert messenger.sent == [("u", "Codex收到：跑测试")]


def test_codex_ignores_echoed_outbound_reply(tmp_path):
    service, messenger, fake_codex = make_service(tmp_path)

    service.handle_message(IncomingMessage(room_id="u", sender="u", content="跑测试", is_group=False))
    service.handle_message(IncomingMessage(room_id="u", sender="u", content="Codex收到：跑测试", is_group=False))

    assert fake_codex.calls == [("跑测试", "u", "u")]
    assert messenger.sent == [("u", "Codex收到：跑测试")]


def test_codex_ignores_outbound_reply_from_previous_process(tmp_path):
    service, messenger, fake_codex = make_service(tmp_path)
    service.storage.add_execution_log(
        None,
        "u",
        "u",
        "帮我查询",
        "success",
        "收到，我是邦布2233。你可以直接告诉我想查什么、写什么、整理什么，或需要我帮你分析什么。",
        None,
        __import__("wechat_bot.storage", fromlist=["utc_now"]).utc_now(),
        __import__("wechat_bot.storage", fromlist=["utc_now"]).utc_now(),
    )
    service._load_recent_outbound_history()

    service.handle_message(
        IncomingMessage(
            room_id="u",
            sender="u",
            content="收到，我是邦布2233。你可以直接告诉我想查什么、写什么、整理什么，或需要我帮你分析什么。",
            is_group=False,
        )
    )

    assert fake_codex.calls == []
    assert messenger.sent == []


def test_codex_ignores_bot_identity_template_but_not_query(tmp_path):
    service, messenger, fake_codex = make_service(tmp_path)

    service.handle_message(IncomingMessage(room_id="u", sender="u", content="好的，我是邦布2233，你的微信智能 AI 助手。有什么事直接发我就行。", is_group=False))
    service.handle_message(IncomingMessage(room_id="u", sender="u", content="帮我查询glm5.2什么时候发布的", is_group=False))

    assert fake_codex.calls == [("帮我查询glm5.2什么时候发布的", "u", "u")]
    assert messenger.sent == [("u", "Codex收到：帮我查询glm5.2什么时候发布的")]


def test_adapter_rejects_bot_outbound_identity_text():
    from wechat_bot.wechat_adapter import _looks_like_bot_outbound_text, _looks_like_user_peer

    assert _looks_like_bot_outbound_text(
        "收到，我是邦布2233。\n我会作为你的微信智能助手，帮你处理日常信息需求。你直接说需要什么就行。"
    )
    assert not _looks_like_bot_outbound_text("帮我搜索今日全球ai热点")
    assert not _looks_like_user_peer("chatroom")


def test_codex_client_extracts_agent_message(tmp_path):
    settings = Settings(DEEPSEEK_API_KEY="", SQLITE_PATH=tmp_path / "bot.sqlite3")
    client = CodexClient(settings)
    stdout = (
        '{"type":"thread.started","thread_id":"t"}\n'
        '{"type":"item.completed","item":{"type":"reasoning","text":"hidden"}}\n'
        '{"type":"item.completed","item":{"type":"agent_message","text":"最终回复"}}\n'
    )

    assert client._last_json_message(stdout) == "最终回复"


def test_codex_command_enables_search(tmp_path):
    settings = Settings(DEEPSEEK_API_KEY="", SQLITE_PATH=tmp_path / "bot.sqlite3", CODEX_ENABLE_SEARCH=True)
    client = CodexClient(settings)
    prompt_path = tmp_path / "prompt.txt"
    prompt_path.write_text("hi", encoding="utf-8")

    command = client._build_command(tmp_path, tmp_path / "out.txt", prompt_path)

    assert command[1:3] == ["--search", "exec"]


def test_cli_imports():
    from wechat_bot.cli import build_parser

    parser = build_parser()
    assert parser.prog


def test_cli_backend_validation_requires_deepseek_key():
    from wechat_bot.cli import _validate_backend_config

    settings = Settings(DEEPSEEK_API_KEY="", BOT_BACKEND="deepseek")

    try:
        _validate_backend_config(settings)
    except ValueError as exc:
        assert "DEEPSEEK_API_KEY" in str(exc)
    else:
        raise AssertionError("Expected missing DeepSeek key to fail validation")


def test_cli_backend_validation_requires_hermes_key():
    from wechat_bot.cli import _validate_backend_config

    settings = Settings(DEEPSEEK_API_KEY="", BOT_BACKEND="hermes")

    try:
        _validate_backend_config(settings)
    except ValueError as exc:
        assert "DEEPSEEK_API_KEY" in str(exc)
        assert "hermes" in str(exc)
    else:
        raise AssertionError("Expected missing Hermes key to fail validation")


def test_cli_backend_validation_accepts_hermes_with_key():
    from wechat_bot.cli import _validate_backend_config

    _validate_backend_config(Settings(DEEPSEEK_API_KEY="test", BOT_BACKEND="hermes"))


def test_cli_single_instance_lock_blocks_second_holder(tmp_path):
    from wechat_bot.cli import _acquire_single_instance_lock

    settings = Settings(DEEPSEEK_API_KEY="", SQLITE_PATH=tmp_path / "bot.sqlite3")
    first = _acquire_single_instance_lock(settings)
    try:
        script = (
            "from pathlib import Path\n"
            "from wechat_bot.cli import _acquire_single_instance_lock\n"
            "from wechat_bot.config import Settings\n"
            f"s=Settings(DEEPSEEK_API_KEY='', SQLITE_PATH=Path({str(tmp_path / 'bot.sqlite3')!r}))\n"
            "try:\n"
            "    _acquire_single_instance_lock(s)\n"
            "except RuntimeError:\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(1)\n"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path.cwd() / "src")
        completed = subprocess.run([sys.executable, "-c", script], check=False, env=env)
        assert completed.returncode == 0
    finally:
        first.close()


class RecordingCodex:
    def __init__(self):
        self.calls = []

    def run(self, prompt, sender, room_id, workdir=None, thread_id=None):
        self.calls.append({"prompt": prompt, "room_id": room_id, "workdir": workdir, "thread_id": thread_id})
        return CodexResult(reply=f"ok:{prompt}", thread_id=f"thread-{room_id}")


def test_sessions_isolated_per_room(tmp_path):
    service, _messenger, _ = make_service(tmp_path)
    rec = RecordingCodex()
    service.codex = rec

    service.handle_message(IncomingMessage(room_id="wxid_a", sender="wxid_a", content="hi", is_group=False))
    service.handle_message(IncomingMessage(room_id="wxid_b", sender="wxid_b", content="hi", is_group=False))

    wd_a = rec.calls[0]["workdir"]
    wd_b = rec.calls[1]["workdir"]
    assert wd_a != wd_b
    # Each workdir lives under the sessions root, not the bot project.
    assert "sessions" in str(wd_a)
    assert wd_a.exists() and wd_b.exists()


def test_session_workdir_migrates_when_stored_path_is_outside_root(tmp_path):
    from wechat_bot.codex_service import _safe_dir_name

    service, _messenger, _ = make_service(tmp_path)
    old_root = tmp_path / "project" / "data" / "sessions"
    old_workdir = old_root / "wxid_a"
    service.storage.upsert_session_workdir("wxid_a", str(old_workdir))
    service.storage.set_session_thread("wxid_a", "old-thread")

    workdir = service._session_workdir("wxid_a")
    session = service.storage.get_session("wxid_a")

    assert workdir == (tmp_path / "sessions" / _safe_dir_name("wxid_a")).resolve()
    assert session["thread_id"] is None
    assert str(workdir).startswith(str((tmp_path / "sessions").resolve()))


def test_thread_id_persisted_and_resumed(tmp_path):
    service, _messenger, _ = make_service(tmp_path)
    rec = RecordingCodex()
    service.codex = rec

    service.handle_message(IncomingMessage(room_id="wxid_a", sender="wxid_a", content="first", is_group=False))
    # First call has no thread; service should persist the returned thread id.
    assert rec.calls[0]["thread_id"] is None
    assert service.storage.get_session("wxid_a")["thread_id"] == "thread-wxid_a"

    service.handle_message(IncomingMessage(room_id="wxid_a", sender="wxid_a", content="second", is_group=False))
    # Second call must resume the stored thread.
    assert rec.calls[1]["thread_id"] == "thread-wxid_a"


def test_resume_failure_falls_back_to_fresh_thread(tmp_path):
    from wechat_bot.codex_client import ResumeFailed

    service, _messenger, _ = make_service(tmp_path)
    service.storage.upsert_session_workdir("wxid_a", str(tmp_path / "sessions" / "wxid_a"))
    service.storage.set_session_thread("wxid_a", "stale-thread")

    class FlakyCodex:
        def __init__(self):
            self.calls = []

        def run(self, prompt, sender, room_id, workdir=None, thread_id=None):
            self.calls.append(thread_id)
            if thread_id == "stale-thread":
                raise ResumeFailed("stale-thread")
            return CodexResult(reply="recovered", thread_id="fresh-thread")

    flaky = FlakyCodex()
    service.codex = flaky
    service.handle_message(IncomingMessage(room_id="wxid_a", sender="wxid_a", content="go", is_group=False))

    assert flaky.calls == ["stale-thread", None]
    assert service.storage.get_session("wxid_a")["thread_id"] == "fresh-thread"
