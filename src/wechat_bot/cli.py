from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
import ctypes
from pathlib import Path

from dotenv import load_dotenv

from .config import Settings
from .codex_service import CodexBotService
from .deepseek import DeepSeekClient
from .hermes_service import HermesBotService
from .service import BotService
from .storage import Storage
from .wechat_adapter import (
    HybridWindowHookAdapter,
    HookHttpAdapter,
    MemoryHookAdapter,
    WindowAdapter,
    WcferryAdapter,
    list_wechat_windows,
)


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="WeChat @ reply automation bot")
    parser.add_argument("--check", action="store_true", help="Check configuration and WeChat login, then exit")
    parser.add_argument("--list-windows", action="store_true", help="List detected Weixin/WeChat windows, then exit")
    return parser


def _acquire_single_instance_lock(settings: Settings):
    if sys.platform == "win32":
        return _acquire_windows_mutex(settings)
    lock_path = Path(settings.sqlite_path).with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        handle.seek(0)
        handle.truncate()
        handle.write(str(Path.cwd()).encode("utf-8", errors="replace"))
        handle.flush()
        return handle
    except OSError as exc:
        try:
            handle.close()
        except OSError:
            pass
        raise RuntimeError("Another wechat_bot.cli process is already running.") from exc


class _WindowsMutex:
    def __init__(self, handle: int):
        self.handle = handle

    def close(self) -> None:
        if self.handle:
            ctypes.windll.kernel32.CloseHandle(self.handle)
            self.handle = 0


def _acquire_windows_mutex(settings: Settings):
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.GetLastError.restype = ctypes.c_ulong
    suffix = str(Path(settings.sqlite_path).resolve()).lower().replace("\\", "_").replace(":", "")
    handle = kernel32.CreateMutexW(None, True, f"Local\\wechat_bot_cli_single_instance_{suffix}")
    if not handle:
        raise RuntimeError("Failed to create wechat_bot single-instance mutex.")
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        raise RuntimeError("Another wechat_bot.cli process is already running.")
    return _WindowsMutex(handle)


def _validate_backend_config(settings: Settings) -> None:
    backend = settings.bot_backend.lower()
    if backend in {"deepseek", "hermes"}:
        if not settings.deepseek_api_key:
            raise ValueError(f"DEEPSEEK_API_KEY is required when BOT_BACKEND={backend}")
        return
    if backend == "codex":
        return
    raise ValueError("BOT_BACKEND must be 'deepseek', 'codex', or 'hermes'")


def main(argv: list[str] | None = None) -> int:
    load_dotenv(override=True)
    args = build_parser().parse_args(argv)
    settings = Settings()
    configure_logging(settings.log_level)
    logger = logging.getLogger(__name__)
    instance_lock = None

    try:
        _validate_backend_config(settings)
        if args.list_windows:
            for window in list_wechat_windows():
                element_info = getattr(window, "element_info", None)
                logger.info(
                    "window title=%r handle=%s visible=%s class=%s",
                    window.window_text(),
                    window.handle,
                    window.is_visible(),
                    getattr(element_info, "class_name", window.__class__.__name__),
                )
            return 0
        if not args.check:
            instance_lock = _acquire_single_instance_lock(settings)
        storage = Storage(settings.sqlite_path)
        adapter_name = settings.wechat_adapter.lower()
        if adapter_name == "window":
            messenger = WindowAdapter(settings)
        elif adapter_name == "wcferry":
            messenger = WcferryAdapter()
        elif adapter_name == "hook_http":
            messenger = HookHttpAdapter(settings)
        elif adapter_name == "hybrid":
            messenger = HybridWindowHookAdapter(settings)
        elif adapter_name in {"memory", "memory_hook"}:
            messenger = MemoryHookAdapter(settings)
        else:
            raise ValueError(
                "WECHAT_ADAPTER must be 'wcferry', 'window', 'hook_http', 'hybrid', or 'memory'"
            )
        messenger.ensure_login()
        if args.check:
            logger.info("Configuration, SQLite, and WeChat login check passed")
            return 0
        if settings.bot_backend.lower() == "codex":
            service = CodexBotService(settings, storage, messenger)
        elif settings.bot_backend.lower() == "hermes":
            service = HermesBotService(settings, storage, messenger)
        elif settings.bot_backend.lower() == "deepseek":
            deepseek = DeepSeekClient(settings)
            service = BotService(settings, storage, deepseek, messenger)
        stop_event = threading.Event()

        def stop(_signum=None, _frame=None):
            stop_event.set()

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        service.start()
        logger.info("Bot started. Group messages require @%s; private messages are handled directly.", settings.bot_display_name)

        listener = threading.Thread(target=messenger.listen_forever, args=(service.handle_message,), daemon=True)
        listener.start()
        while not stop_event.is_set():
            time.sleep(0.5)
        service.stop()
        logger.info("Bot stopped")
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        logger.exception("Startup failed: %s", exc)
        return 1
    finally:
        if instance_lock is not None:
            instance_lock.close()


if __name__ == "__main__":
    sys.exit(main())
