from __future__ import annotations

import json
from pathlib import Path

from wechat_bot.config import Settings
from wechat_bot.wechat_adapter import HookHttpAdapter


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        DEEPSEEK_API_KEY="",
        SQLITE_PATH=tmp_path / "bot.sqlite3",
        WECHAT_ADAPTER="hook_http",
        HOOK_HTTP_BASE_URL="http://127.0.0.1:30001",
        BOT_DISPLAY_NAME="机器人",
    )


def test_hook_callback_parses_common_message_shape(tmp_path):
    adapter = HookHttpAdapter(make_settings(tmp_path))
    body = json.dumps(
        {
            "roomid": "group@chatroom",
            "sender": "wxid_sender",
            "content": "@机器人 跑测试",
        },
        ensure_ascii=False,
    ).encode("utf-8")

    msg = adapter._convert_callback(body)

    assert msg is not None
    assert msg.room_id == "group@chatroom"
    assert msg.sender == "wxid_sender"
    assert msg.is_group is True
    assert msg.mentioned_me is True


def test_hook_callback_ignores_non_json(tmp_path):
    adapter = HookHttpAdapter(make_settings(tmp_path))

    assert adapter._convert_callback(b"not-json") is None
