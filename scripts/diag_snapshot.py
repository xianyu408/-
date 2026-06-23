import time
from wechat_bot.memory_hook import WeixinMemoryReader, find_envelopes
from wechat_bot.wechat_adapter import _find_weixin_main_pid, _looks_like_user_peer
pid = _find_weixin_main_pid()
print("pid=", pid)
r = WeixinMemoryReader(pid)
t0 = time.time()
env = r.snapshot()
print(f"snapshot: {len(env)} envelopes in {time.time()-t0:.1f}s")
for e in env[:80]:
    print(f"  user={_looks_like_user_peer(e.peer)} peer={e.peer!r} text={e.text[:160]!r}")
