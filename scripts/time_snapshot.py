import time
from wechat_bot.memory_hook import WeixinMemoryReader
from wechat_bot.wechat_adapter import _find_weixin_main_pid
pid = _find_weixin_main_pid()
r = WeixinMemoryReader(pid)
for _ in range(3):
    t0 = time.time(); env = r.snapshot(); t1 = time.time()
    print(f"snapshot: {len(env)} env in {t1-t0:.2f}s", flush=True)
