from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, HttpUrl


class IntentType(StrEnum):
    EXECUTE_NOW = "execute_now"
    CREATE_TASK = "create_task"
    LIST_TASKS = "list_tasks"
    DELETE_TASK = "delete_task"
    PAUSE_TASK = "pause_task"
    RESUME_TASK = "resume_task"
    HELP = "help"
    CHAT = "chat"


class ScheduleKind(StrEnum):
    ONCE = "once"
    INTERVAL = "interval"
    DAILY = "daily"
    WEEKLY = "weekly"


class HttpMethod(StrEnum):
    GET = "GET"
    POST = "POST"


class HttpAction(BaseModel):
    method: HttpMethod = HttpMethod.GET
    url: HttpUrl
    headers: dict[str, str] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    json_body: dict[str, Any] | None = Field(default=None, alias="json")
    body: str | None = None
    summarize_instruction: str = "请用中文简洁总结这个联网请求结果。"


class TaskSchedule(BaseModel):
    kind: ScheduleKind
    run_at: datetime | None = None
    interval_seconds: int | None = None
    time_of_day: str | None = None
    weekdays: list[int] = Field(default_factory=list)


class ParsedIntent(BaseModel):
    intent: IntentType
    reply: str | None = None
    task_id: int | None = None
    title: str | None = None
    action: HttpAction | None = None
    schedule: TaskSchedule | None = None


class IncomingMessage(BaseModel):
    room_id: str
    sender: str
    content: str
    is_group: bool = False
    mentioned_me: bool = False
    raw: Any = None


class TaskRecord(BaseModel):
    id: int
    owner: str
    room_id: str
    title: str
    original_text: str
    action: HttpAction
    schedule: TaskSchedule
    status: Literal["active", "paused", "deleted"]
    next_run_at: datetime | None = None
    last_result: str | None = None
    created_at: datetime
    updated_at: datetime
