import io, sys
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
from wechat_bot.memory_hook import WeixinMemoryReader, _find_outgoing, _find_inbound, _find_group
from wechat_bot.wechat_adapter import _find_weixin_main_pid
pid=_find_weixin_main_pid()
r=WeixinMemoryReader(pid)
out=set(); inn=set(); grp=set()
for region in __import__("wechat_bot.memory_hook", fromlist=["_readable_regions"])._readable_regions(r.handle):
    off=0
    from wechat_bot.memory_hook import _read
    while off<region.size:
        want=min(4*1024*1024, region.size-off)
        d=_read(r.handle, region.base+off, want)
        if d is None: break
        for e in _find_inbound(d):
            if "chatroom" in e.peer or e.peer=="chatroom": inn.add((e.peer, e.text[:40]))
        for e in _find_group(d):
            grp.add((e.peer, e.sender, e.text[:40]))
        off+=want
print("INBOUND with chatroom-ish peer:")
for x in list(inn)[:20]: print("  ", x)
print("GROUP:")
for x in list(grp)[:20]: print("  ", x)
