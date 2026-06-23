from __future__ import annotations

from wechat_bot.wechat_adapter import list_wechat_windows


def main() -> None:
    for index, window in enumerate(list_wechat_windows(), start=1):
        title = window.window_text()
        visible = window.is_visible()
        print(f"[{index}] title={title!r} handle={window.handle} visible={visible}")
        try:
            texts = [
                control.window_text().strip()
                for control in window.descendants(control_type="Text")
                if control.window_text().strip()
            ]
            print("    texts:", texts[-10:])
        except Exception as exc:
            print("    texts unavailable:", exc)


if __name__ == "__main__":
    main()
