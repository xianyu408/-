from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import httpx
from pydantic import ValidationError
from tenacity import retry, stop_after_attempt, wait_exponential

from .config import Settings
from .models import ParsedIntent


INTENT_SYSTEM_PROMPT = """你是微信自动化机器人的指令解析器。
把用户中文消息解析为严格 JSON，不要输出 Markdown。

可用 intent:
- execute_now: 立即联网查询或调用 API
- create_task: 创建定时/重复联网任务
- list_tasks: 查看任务
- delete_task: 删除任务
- pause_task: 暂停任务
- resume_task: 恢复任务
- help: 用户询问用法
- chat: 普通闲聊或无法形成联网任务

JSON 字段:
{
  "intent": "execute_now|create_task|list_tasks|delete_task|pause_task|resume_task|help|chat",
  "reply": "可选，给用户的直接回复",
  "task_id": 数字，可选,
  "title": "任务标题，可选",
  "action": {
    "method": "GET|POST",
    "url": "https://...",
    "headers": {},
    "params": {},
    "json": null,
    "body": null,
    "summarize_instruction": "中文总结要求"
  },
  "schedule": {
    "kind": "once|interval|daily|weekly",
    "run_at": "ISO时间，可选",
    "interval_seconds": 数字，可选,
    "time_of_day": "HH:MM，可选",
    "weekdays": [1,2,3]
  }
}

约束:
- chat/help 必须在 reply 字段给出可直接发送给用户的简短中文回复。
- create_task 必须包含 action 和 schedule。
- execute_now 必须包含 action。
- 删除/暂停/恢复任务时提取 task_id。
- 当前系统没有浏览器登录态，不要生成需要登录网站的步骤。
- 如果用户只说“查看任务/删除任务/暂停任务/恢复任务”，不要创建 HTTP action。
- 所有时间按 Asia/Shanghai 理解；run_at 输出带时区 ISO。
- 如果不知道具体 API，可以使用 GET 访问公开网页或搜索/查询类公开 URL，并让总结指令说明需要提取的信息。
"""


SUMMARY_SYSTEM_PROMPT = """你是微信机器人结果总结器。根据 HTTP 响应内容，用中文简洁回答用户。
不要编造响应中不存在的数据。响应太长时只提炼最相关信息。"""


CHAT_SYSTEM_PROMPT = """你是微信里的智能助手，直接回答用户问题。
回复要简洁、自然，优先完成用户提出的任务。不要反复介绍自己的身份。"""


WEB_SEARCH_SYSTEM_PROMPT = """根据用户的问题生成 1 到 3 条中文搜索引擎查询词。
每行只输出一条查询词，不要编号，不要解释。"""


class DeepSeekClient:
    def __init__(self, settings: Settings):
        if not settings.deepseek_api_key:
            raise ValueError("DEEPSEEK_API_KEY is required")
        self.settings = settings
        self.client = httpx.Client(timeout=settings.request_timeout_seconds)

    @retry(wait=wait_exponential(multiplier=1, min=1, max=8), stop=stop_after_attempt(3))
    def _chat(
        self,
        messages: list[dict[str, str]],
        response_format: dict[str, str] | None = None,
        *,
        max_tokens: int | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.settings.deepseek_model,
            "messages": messages,
            "temperature": 0.2,
        }
        if response_format:
            payload["response_format"] = response_format
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        response = self.client.post(
            self.settings.deepseek_chat_url,
            headers={
                "Authorization": f"Bearer {self.settings.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"]

    def parse_intent(self, text: str, now: datetime) -> ParsedIntent:
        content = self._chat(
            [
                {"role": "system", "content": INTENT_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"当前时间: {now.isoformat()}\n用户消息: {text}",
                },
            ],
            response_format={"type": "json_object"},
            max_tokens=1200,
        )
        try:
            return ParsedIntent.model_validate(json.loads(content))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise ValueError(f"DeepSeek returned invalid intent JSON: {content}") from exc

    def chat(self, text: str) -> str:
        """Generate a conversational AI response for CHAT intent."""
        return self._chat(
            [
                {"role": "system", "content": CHAT_SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
            max_tokens=800,
        ).strip()

    def generate_search_queries(self, text: str) -> list[str]:
        """Generate optimal search engine queries from user text."""
        raw = self._chat(
            [
                {"role": "system", "content": WEB_SEARCH_SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
            max_tokens=120,
        ).strip()
        return [q.strip() for q in raw.split("\n") if q.strip()][:3]

    def summarize_http_result(self, original_text: str, instruction: str, response_text: str) -> str:
        clipped = response_text[:12000]
        return self._chat(
            [
                {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"用户原始需求: {original_text}\n"
                        f"总结要求: {instruction}\n"
                        f"HTTP响应内容:\n{clipped}"
                    ),
                },
            ],
            max_tokens=1200,
        ).strip()
