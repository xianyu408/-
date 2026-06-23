from __future__ import annotations

from pathlib import Path
import sys
import time

import pyperclip
from pywinauto.keyboard import send_keys

from wechat_bot.wechat_adapter import list_wechat_windows
from wechat_bot.window_capture import capture_window


def main() -> None:
    query = sys.argv[1] if len(sys.argv) > 1 else "投资有道"
    windows = list_wechat_windows()
    main_windows = [window for window in windows if window.window_text() == "微信"]
    if not main_windows:
        raise SystemExit("main Weixin window not found")
    window = main_windows[0]
    window.set_focus()
    time.sleep(0.5)
    send_keys("^f")
    time.sleep(0.2)
    pyperclip.copy(query)
    send_keys("^v")
    time.sleep(1.0)
    out = Path("data/search_ui") / f"{query}_{window.handle}.png"
    capture_window(window.handle, out)
    print(out)


if __name__ == "__main__":
    main()
