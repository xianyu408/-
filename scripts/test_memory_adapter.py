from __future__ import annotations
import logging, threading, time
from dotenv import load_dotenv
from wechat_bot.config import Settings
from wechat_bot.models import IncomingMessage
from wechat_bot.wechat_adapter import MemoryHookAdapter

def main():
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings()
    adapter = MemoryHookAdapter(settings)
    adapter.ensure_login()
    received = []
    def handler(msg):
        received.append(msg)
        print(f">> CAPTURED room={msg.room_id} sender={msg.sender} group={msg.is_group} text={msg.content!r}", flush=True)
    def runner():
        try:
            adapter.listen_forever(handler)
        except Exception as exc:
            print("listen_forever exited:", exc, flush=True)
    threading.Thread(target=runner, daemon=True).start()
    deadline = time.time() + 120
    while time.time() < deadline:
        time.sleep(0.5)
    print(f"done. captured={len(received)}", flush=True)
    return 0 if received else 2

if __name__ == "__main__":
    raise SystemExit(main())
