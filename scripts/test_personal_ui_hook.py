from __future__ import annotations

from datetime import datetime
from pathlib import Path
import time

import httpx

from wechat_bot.ui_recognition import bottom_region_score, capture_snapshot, changed_score, try_ocr
from wechat_bot.wechat_adapter import list_wechat_windows


TITLE = "水中之鱼"
SEND_TO = "xianyu248624"


def main() -> None:
    windows = [window for window in list_wechat_windows() if TITLE in window.window_text()]
    if not windows:
        raise SystemExit(f"window not found: {TITLE}")
    window = windows[0]
    out_dir = Path("data/personal_ui_hook")
    out_dir.mkdir(parents=True, exist_ok=True)

    before = out_dir / "before.png"
    after = out_dir / "after.png"
    capture_snapshot(window.handle, before)
    print(f"before={before}")
    print("Send a message to this personal chat within 30 seconds...")
    time.sleep(30)
    capture_snapshot(window.handle, after)
    print(f"after={after}")
    score = changed_score(before, after)
    bottom_score = bottom_region_score(before, after)
    print(f"changed_score={score:.3f}")
    print(f"bottom_region_score={bottom_score:.3f}")
    lines = try_ocr(after)
    print("ocr_lines=", lines)

    if score > 0.25 or bottom_score > 0.25:
        msg = f"UI识别到窗口变化，Hook回复测试：{datetime.now().strftime('%H:%M:%S')}"
    else:
        msg = f"UI暂未识别到明显新消息，Hook仍可回复：{datetime.now().strftime('%H:%M:%S')}"
    response = httpx.post(
        "http://127.0.0.1:30001/SendTextMsg",
        json={"wxidorgid": SEND_TO, "msg": msg},
        timeout=10,
    )
    print(f"send_status={response.status_code} body={response.text}")


if __name__ == "__main__":
    main()
