import time
from wechat_bot.memory_hook import WeixinMemoryReader
from wechat_bot.wechat_adapter import _find_weixin_main_pid
pid = _find_weixin_main_pid()
r = WeixinMemoryReader(pid)
for k in range(4):
    t0 = time.time()
    env = r.snapshot()
    found = [e for e in env if "memhookLIVE-21cd2d06" in e.text]
    print(f"snapshot k={k} envs={len(env)} match={len(found)} dt={time.time()-t0:.1f}s")
    for e in env[:5]:
        print("  ", e.peer, "|", e.text[:120])
    time.sleep(1)
