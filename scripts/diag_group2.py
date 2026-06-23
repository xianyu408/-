import io, sys
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
from wechat_bot.memory_hook import WeixinMemoryReader, _find_group, _read, _readable_regions
from wechat_bot.wechat_adapter import _find_weixin_main_pid, _looks_like_user_text
pid=_find_weixin_main_pid()
r=WeixinMemoryReader(pid)
grp=set()
for region in _readable_regions(r.handle):
    off=0
    while off<region.size:
        want=min(4*1024*1024, region.size-off)
        d=_read(r.handle, region.base+off, want)
        if d is None: break
        for e in _find_group(d):
            grp.add((e.peer, e.sender, e.text))
        off+=want
print("group envelopes:", len(grp))
for x in sorted(grp, key=lambda t:t[2])[:30]:
    print("  ", x)
