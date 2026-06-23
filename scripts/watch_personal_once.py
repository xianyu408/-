from __future__ import annotations

from datetime import datetime
from pathlib import Path
import time

import httpx

from wechat_bot.ui_recognition import bottom_region_score, capture_snapshot, changed_score
from wechat_bot.wechat_adapter import list_wechat_windows


TITLE = "水中之鱼"
SEND_TO = "xianyu248624"


def main() -> None:
    windows = [window for window in list_wechat_windows() if TITLE in window.window_text()]
    if not windows:
        raise SystemExit(f"window not found: {TITLE}")
    window = windows[0]
    out_dir = Path("data/watch_personal_once")
    out_dir.mkdir(parents=True, exist_ok=True)
    baseline = out_dir / "baseline.png"
    capture_snapshot(window.handle, baseline)
    print(f"baseline={baseline}")
    print("Watching for UI changes for 90 seconds...")
    deadline = time.time() + 90
    index = 0
    while time.time() < deadline:
        index += 1
        current = out_dir / f"current_{index:03d}.png"
        capture_snapshot(window.handle, current)
        score = changed_score(baseline, current)
        bottom = bottom_region_score(baseline, current)
        print(f"tick={index} score={score:.3f} bottom={bottom:.3f}", flush=True)
        if score > 0.25 or bottom > 0.25:
            msg = f"已通过UI识别到你的新消息，Hook自动回复：{datetime.now().strftime('%H:%M:%S')}"
            response = httpx.post(
                "http://127.0.0.1:30001/SendTextMsg",
                json={"wxidorgid": SEND_TO, "msg": msg},
                timeout=10,
            )
            print(f"sent={response.status_code} {response.text}")
            return
        time.sleep(3)
    print("No UI change detected.")


if __name__ == "__main__":
    main()
