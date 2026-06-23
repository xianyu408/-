from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, TYPE_CHECKING

import httpx

from .config import Settings
from .models import HttpAction

if TYPE_CHECKING:
    from .deepseek import DeepSeekClient


LOGGER = logging.getLogger(__name__)


class NetworkExecutor:
    def __init__(self, settings: Settings, deepseek: "DeepSeekClient"):
        self.settings = settings
        self.deepseek = deepseek

    def search_web(self, query: str) -> str:
        """Search Bing and return a formatted summary of results.

        Falls back gracefully when the search returns no useful data.
        """
        with httpx.Client(timeout=self._timeout(), follow_redirects=True) as client:
            try:
                response = client.get(
                    "https://www.bing.com/search",
                    params={"q": query, "setlang": "zh-Hans"},
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                )
                response.raise_for_status()
                return self._extract_bing_results(response.text)
            except Exception as exc:
                raise RuntimeError(f"Web search failed for query '{query}': {exc}") from exc

    def _extract_bing_results(self, html: str) -> str:
        """Extract search result titles and URLs from Bing HTML."""
        results = re.findall(
            r'<li[^>]*class="[^"]*b_algo[^"]*"[^>]*>.*?<a[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>',
            html,
            re.DOTALL,
        )
        if not results:
            results = re.findall(
                r'<h2[^>]*><a[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>',
                html,
                re.DOTALL,
            )
        lines = [f"{self._clean_html(title)} — {url}" for url, title in results[:8]]
        if not lines:
            return "Bing search returned no clear results. Try rephrasing the query."
        return "\n".join(lines)

    @staticmethod
    def _clean_html(text: str) -> str:
        """Strip HTML tags from a string."""
        return re.sub(r"<[^>]+>", "", text).strip()[:200]

    def execute(self, original_text: str, action: HttpAction) -> str:
        url = str(action.url)
        params = self._clean_dict(action.params)
        try:
            with httpx.Client(timeout=self._timeout(), follow_redirects=True) as client:
                response = client.request(
                    action.method.value,
                    url,
                    headers=action.headers,
                    params=params,
                    json=action.json_body if action.json_body else None,
                    content=action.body,
                )
                response.raise_for_status()
                text = self._format_response(response)
                if self._is_weather_response(params):
                    return self._format_weather_json(response.json(), str(params.get("_city") or ""))
                if self._is_search_response(url, params):
                    text = self._extract_bing_results(text)
        except httpx.HTTPError as exc:
            LOGGER.warning("HTTP action failed url=%s params=%s error=%s", url, params, exc)
            return self.deepseek.chat(
                f"用户想查询：{original_text}\n"
                f"实时联网请求失败：{type(exc).__name__}: {exc}\n"
                f"请求地址：{url}\n"
                f"请求参数：{params}\n"
                "请直接用已有知识给出简洁回答，并说明这次实时联网失败。"
            )
        return self.deepseek.summarize_http_result(original_text, action.summarize_instruction, text)

    def _format_response(self, response: httpx.Response) -> str:
        content_type = response.headers.get("content-type", "")
        if "application/json" in content_type:
            return response.text
        return response.text

    def _clean_dict(self, value: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in value.items() if v is not None}

    @staticmethod
    def _is_search_response(url: str, params: dict[str, Any]) -> bool:
        return "bing.com/search" in url and bool(params.get("q"))

    @staticmethod
    def _is_weather_response(params: dict[str, Any]) -> bool:
        return params.get("_kind") == "weather"

    def _format_weather_json(self, data: dict[str, Any], city: str) -> str:
        daily = data.get("daily") or {}
        dates = daily.get("time") or []
        max_t = daily.get("temperature_2m_max") or []
        min_t = daily.get("temperature_2m_min") or []
        codes = daily.get("weather_code") or []
        precip = daily.get("precipitation_sum") or []
        precip_prob = daily.get("precipitation_probability_max") or []
        wind = daily.get("wind_speed_10m_max") or []
        if not dates:
            return f"没有拿到{city or '该城市'}的天气预报数据。"
        lines = [f"{city}未来{len(dates)}天天气："]
        for i, date in enumerate(dates):
            condition = self._weather_code_text(codes[i] if i < len(codes) else None)
            lo = self._value(min_t, i, "N/A")
            hi = self._value(max_t, i, "N/A")
            rain = self._value(precip, i, 0)
            prob = self._value(precip_prob, i, None)
            wind_speed = self._value(wind, i, None)
            extras = [f"{lo}-{hi}°C", f"降水{rain}mm"]
            if prob is not None:
                extras.append(f"降水概率{prob}%")
            if wind_speed is not None:
                extras.append(f"最大风速{wind_speed}km/h")
            lines.append(f"{date}：{condition}，" + "，".join(extras))
        return "\n".join(lines)

    @staticmethod
    def _value(values: list[Any], index: int, default: Any) -> Any:
        return values[index] if index < len(values) and values[index] is not None else default

    @staticmethod
    def _weather_code_text(code: Any) -> str:
        mapping = {
            0: "晴",
            1: "大部晴朗",
            2: "局部多云",
            3: "阴",
            45: "雾",
            48: "雾凇",
            51: "小毛毛雨",
            53: "中等毛毛雨",
            55: "较强毛毛雨",
            61: "小雨",
            63: "中雨",
            65: "大雨",
            71: "小雪",
            73: "中雪",
            75: "大雪",
            80: "阵雨",
            81: "较强阵雨",
            82: "强阵雨",
            95: "雷暴",
            96: "雷暴伴小冰雹",
            99: "雷暴伴大冰雹",
        }
        try:
            return mapping.get(int(code), f"天气代码{code}")
        except (TypeError, ValueError):
            return "未知天气"

    def _timeout(self) -> httpx.Timeout:
        total = min(float(self.settings.request_timeout_seconds), 12.0)
        return httpx.Timeout(total, connect=5.0)
