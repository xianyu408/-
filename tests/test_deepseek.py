from __future__ import annotations

import json

from wechat_bot.config import Settings
from wechat_bot.deepseek import DeepSeekClient


class FakeResponse:
    def __init__(self, content: str):
        self._content = content

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


class FakeHttpClient:
    def __init__(self, content: str):
        self.content = content
        self.requests = []

    def post(self, url, *, headers, json):
        self.requests.append({"url": url, "headers": headers, "json": json})
        return FakeResponse(self.content)


def make_client(content: str = "ok") -> tuple[DeepSeekClient, FakeHttpClient]:
    settings = Settings(DEEPSEEK_API_KEY="test-key")
    client = DeepSeekClient(settings)
    fake = FakeHttpClient(content)
    client.client = fake
    return client, fake


def test_chat_uses_defined_prompt():
    client, fake = make_client("回答")

    assert client.chat("你好") == "回答"
    assert fake.requests[0]["json"]["messages"][0]["role"] == "system"
    assert "不要反复介绍自己的身份" in fake.requests[0]["json"]["messages"][0]["content"]


def test_generate_search_queries_uses_defined_prompt():
    client, _fake = make_client("今日 AI 热点\nGLM 5.2 发布时间")

    assert client.generate_search_queries("帮我查 AI 热点") == ["今日 AI 热点", "GLM 5.2 发布时间"]


def test_summarize_http_result_is_client_method():
    client, fake = make_client("总结")

    assert client.summarize_http_result("查新闻", "提炼重点", "HTTP body") == "总结"
    payload = fake.requests[0]["json"]
    assert payload["messages"][0]["role"] == "system"
    assert "HTTP body" in payload["messages"][1]["content"]


def test_parse_intent_accepts_json_object():
    content = json.dumps({"intent": "list_tasks"}, ensure_ascii=False)
    client, _fake = make_client(content)

    assert client.parse_intent("查看任务", __import__("datetime").datetime.now()).intent == "list_tasks"
