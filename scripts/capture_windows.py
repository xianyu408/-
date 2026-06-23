from __future__ import annotations

from pathlib import Path
import time

from wechat_bot.window_capture import capture_window
from wechat_bot.wechat_adapter import list_wechat_windows


def main() -> None:
    out_dir = Path("data/window_captures")
    out_dir.mkdir(parents=True, exist_ok=True)
    for index, window in enumerate(list_wechat_windows(), start=1):
        try:
            window.set_focus()
            time.sleep(0.2)
            safe_title = "".join(ch if ch.isalnum() else "_" for ch in window.window_text()) or f"window_{index}"
            path = out_dir / f"{index}_{safe_title}_{window.handle}.png"
            capture_window(window.handle, path)
            print(path)
        except Exception as exc:
            print(f"failed handle={window.handle}: {exc}")


if __name__ == "__main__":
    main()
