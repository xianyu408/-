import sys, os
sys.path.insert(0, 'src')
from wechat_bot.memory_hook import WeixinMemoryReader
import psutil, time, traceback

# Find WeChat PID
pid = None
for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
    try:
        info = proc.info
        if (info.get('name') or '').lower() != 'weixin.exe':
            continue
        cmdline = info.get('cmdline') or []
        if any(arg.startswith('--type=') for arg in cmdline):
            continue
        pid = int(info['pid'])
        break
    except Exception:
        continue

if not pid:
    print('WeChat not found')
    sys.exit(1)

print(f'WeChat PID: {pid}')
try:
    reader = WeixinMemoryReader(pid)
    for attempt in range(3):
        envs = reader.snapshot()
        print(f'Snapshot {attempt+1}: {len(envs)} envelopes found')
        for e in envs[:15]:
            print(f'  peer={e.peer[:50]} | text={e.text[:80]}')
        print()
        time.sleep(2)
except Exception:
    traceback.print_exc()
