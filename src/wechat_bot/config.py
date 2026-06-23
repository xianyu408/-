from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return init_settings, dotenv_settings, env_settings, file_secret_settings

    deepseek_api_key: str = Field(default="", alias="DEEPSEEK_API_KEY")
    deepseek_model: str = Field(default="deepseek-chat", alias="DEEPSEEK_MODEL")
    deepseek_base_url: str = Field(default="https://api.deepseek.com", alias="DEEPSEEK_BASE_URL")
    bot_display_name: str = Field(default="机器人", alias="BOT_DISPLAY_NAME")
    sqlite_path: Path = Field(default=Path("data/bot.sqlite3"), alias="SQLITE_PATH")
    max_tasks_per_user: int = Field(default=20, alias="MAX_TASKS_PER_USER")
    max_concurrent_jobs_per_user: int = Field(default=2, alias="MAX_CONCURRENT_JOBS_PER_USER")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    request_timeout_seconds: float = Field(default=30.0, alias="REQUEST_TIMEOUT_SECONDS")
    bot_backend: str = Field(default="deepseek", alias="BOT_BACKEND")
    wechat_adapter: str = Field(default="wcferry", alias="WECHAT_ADAPTER")
    window_poll_seconds: float = Field(default=2.0, alias="WINDOW_POLL_SECONDS")
    window_send_via_clipboard: bool = Field(default=True, alias="WINDOW_SEND_VIA_CLIPBOARD")
    window_send_room_id: str = Field(default="active-window", alias="WINDOW_SEND_ROOM_ID")
    hook_http_base_url: str = Field(default="http://127.0.0.1:30001", alias="HOOK_HTTP_BASE_URL")
    hook_callback_host: str = Field(default="127.0.0.1", alias="HOOK_CALLBACK_HOST")
    hook_callback_port: int = Field(default=18080, alias="HOOK_CALLBACK_PORT")
    hook_require_login: bool = Field(default=False, alias="HOOK_REQUIRE_LOGIN")
    hook_send_fallback_to_window: bool = Field(default=True, alias="HOOK_SEND_FALLBACK_TO_WINDOW")
    codex_executable: str = Field(default="codex", alias="CODEX_EXECUTABLE")
    codex_workdir: Path = Field(default=Path("."), alias="CODEX_WORKDIR")
    codex_model: str | None = Field(default=None, alias="CODEX_MODEL")
    codex_sandbox: str = Field(default="workspace-write", alias="CODEX_SANDBOX")
    codex_timeout_seconds: int = Field(default=600, alias="CODEX_TIMEOUT_SECONDS")
    codex_extra_args: str = Field(default="", alias="CODEX_EXTRA_ARGS")
    codex_enable_search: bool = Field(default=True, alias="CODEX_ENABLE_SEARCH")
    # Root directory that holds one isolated working directory per WeChat
    # conversation. Each conversation also keeps its own Codex thread so that
    # different chats never share context or write into the bot's own source.
    codex_sessions_root: Path = Field(default=Path("data/sessions"), alias="CODEX_SESSIONS_ROOT")
    codex_isolate_sessions: bool = Field(default=True, alias="CODEX_ISOLATE_SESSIONS")
    codex_resume_threads: bool = Field(default=True, alias="CODEX_RESUME_THREADS")
    hermes_executable: str = Field(default="hermes", alias="HERMES_EXECUTABLE")
    hermes_home: Path | None = Field(default=None, alias="HERMES_HOME")
    hermes_timeout_seconds: int = Field(default=600, alias="HERMES_TIMEOUT_SECONDS")
    hermes_sessions_root: Path = Field(default=Path("data/hermes_sessions"), alias="HERMES_SESSIONS_ROOT")
    hermes_model: str | None = Field(default=None, alias="HERMES_MODEL")
    hermes_provider: str | None = Field(default=None, alias="HERMES_PROVIDER")

    @property
    def deepseek_chat_url(self) -> str:
        return self.deepseek_base_url.rstrip("/") + "/chat/completions"
