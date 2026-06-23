from __future__ import annotations

import httpx

from wechat_bot.config import Settings
from wechat_bot.executor import NetworkExecutor
from wechat_bot.models import HttpAction


class FakeDeepSeek:
    def __init__(self):
        self.chat_calls = []

    def chat(self, text):
        self.chat_calls.append(text)
        return "联网失败，先给出简要回答。"

    def summarize_http_result(self, original_text, instruction, response_text):
        return "总结"


def test_execute_falls_back_to_chat_on_http_error(monkeypatch):
    deepseek = FakeDeepSeek()
    executor = NetworkExecutor(Settings(DEEPSEEK_API_KEY="test"), deepseek)

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def request(self, *args, **kwargs):
            raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(httpx, "Client", FakeClient)

    result = executor.execute("帮我查询全球ai热点", HttpAction(url="https://example.com"))

    assert result == "联网失败，先给出简要回答。"
    assert deepseek.chat_calls


def test_execute_formats_weather_json(monkeypatch):
    deepseek = FakeDeepSeek()
    executor = NetworkExecutor(Settings(DEEPSEEK_API_KEY="test"), deepseek)

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "application/json"}
        text = "{}"

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "daily": {
                    "time": ["2026-06-21", "2026-06-22"],
                    "weather_code": [0, 61],
                    "temperature_2m_max": [30, 28],
                    "temperature_2m_min": [22, 21],
                    "precipitation_sum": [0, 3.5],
                    "precipitation_probability_max": [10, 70],
                    "wind_speed_10m_max": [12, 18],
                }
            }

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def request(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(httpx, "Client", FakeClient)

    result = executor.execute(
        "上海五天天气",
        HttpAction(
            url="https://api.open-meteo.com/v1/forecast",
            params={"_kind": "weather", "_city": "上海", "forecast_days": 2},
        ),
    )

    assert "上海未来2天天气" in result
    assert "2026-06-21：晴" in result
    assert "2026-06-22：小雨" in result
    assert deepseek.chat_calls == []
