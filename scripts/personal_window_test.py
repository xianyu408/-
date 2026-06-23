from __future__ import annotations

from datetime import datetime
from pathlib import Path

import httpx
from wechat_bot.window_capture import capture_window
from wechat_bot.wechat_adapter import list_wechat_windows


TITLE = "水中之鱼"
SEND_TO = "xianyu248624"
HOOK_URL = "http://127.0.0.1:30001/SendTextMsg"


def main() -> None:
    windows = [window for window in list_wechat_windows() if TITLE in window.window_text()]
    if not windows:
        raise SystemExit(f"window not found: {TITLE}")
    window = windows[0]
    window.set_focus()

    out_dir = Path("data/personal_test")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{window.handle}.png"
    capture_window(window.handle, path)
    print(f"captured={path}")

    message = f"个人窗口测试启动：{datetime.now().strftime('%H:%M:%S')}"
    response = httpx.post(HOOK_URL, json={"wxidorgid": SEND_TO, "msg": message}, timeout=10)
    print(f"send_status={response.status_code} body={response.text}")


if __name__ == "__main__":
    main()
