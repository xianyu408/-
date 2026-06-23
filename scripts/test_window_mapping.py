from __future__ import annotations

from pathlib import Path

import yaml

from wechat_bot.wechat_adapter import list_wechat_windows


def load_mapping(path: Path = Path("windows.yaml")) -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8")).get("windows", [])


def main() -> None:
    windows = list_wechat_windows()
    mappings = load_mapping()
    for mapping in mappings:
        title_contains = mapping["title_contains"]
        matched = [window for window in windows if title_contains in window.window_text()]
        status = "matched" if matched else "missing"
        handles = [window.handle for window in matched]
        print(
            f"{status}: title_contains={title_contains!r} send_to={mapping.get('send_to')!r} "
            f"kind={mapping.get('kind')!r} handles={handles} sandbox={mapping.get('sandbox')!r}"
        )


if __name__ == "__main__":
    main()
