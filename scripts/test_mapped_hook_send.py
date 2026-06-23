from __future__ import annotations

from datetime import datetime
from pathlib import Path

import httpx
import yaml


def main() -> None:
    data = yaml.safe_load(Path("windows.yaml").read_text(encoding="utf-8"))
    for item in data.get("windows", []):
        send_to = item.get("send_to")
        title = item.get("title_contains")
        if not send_to:
            print(f"skip {title}: send_to is empty")
            continue
        msg = f"映射发送测试[{title}] {datetime.now().strftime('%H:%M:%S')}"
        response = httpx.post(
            "http://127.0.0.1:30001/SendTextMsg",
            json={"wxidorgid": send_to, "msg": msg},
            timeout=10,
        )
        print(f"{title}: {response.status_code} {response.text}")


if __name__ == "__main__":
    main()
