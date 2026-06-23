import json, sys, argparse, ctypes, ctypes.wintypes as wt, time
import psutil

PROCESS_QUERY_INFORMATION=0x400
PROCESS_VM_READ=0x10
MEM_COMMIT=0x1000
PAGE_NOACCESS=0x01
PAGE_GUARD=0x100
PAGE_EXECUTE=0x10
PAGE_EXECUTE_READ=0x20
PAGE_EXECUTE_READWRITE=0x40
PAGE_EXECUTE_WRITECOPY=0x80

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
class MBI(ctypes.Structure):
    _fields_=[("BaseAddress",ctypes.c_ulonglong),("AllocationBase",ctypes.c_ulonglong),("AllocationProtect",wt.DWORD),("__a1",wt.DWORD),("RegionSize",ctypes.c_ulonglong),("State",wt.DWORD),("Protect",wt.DWORD),("Type",wt.DWORD),("__a2",wt.DWORD)]
k32.OpenProcess.argtypes=[wt.DWORD,wt.BOOL,wt.DWORD]; k32.OpenProcess.restype=wt.HANDLE
k32.CloseHandle.argtypes=[wt.HANDLE]; k32.CloseHandle.restype=wt.BOOL
k32.ReadProcessMemory.argtypes=[wt.HANDLE,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_size_t,ctypes.POINTER(ctypes.c_size_t)]; k32.ReadProcessMemory.restype=wt.BOOL
k32.VirtualQueryEx.argtypes=[wt.HANDLE,ctypes.c_void_p,ctypes.POINTER(MBI),ctypes.c_size_t]; k32.VirtualQueryEx.restype=ctypes.c_size_t

def regions(h):
    info=MBI(); addr=0; out=[]
    while addr<(1<<47):
        rc=k32.VirtualQueryEx(h,ctypes.c_void_p(addr),ctypes.byref(info),ctypes.sizeof(info))
        if rc==0: break
        nxt=info.BaseAddress+info.RegionSize
        if (info.State==MEM_COMMIT and info.Protect!=0
            and not (info.Protect&PAGE_NOACCESS) and not (info.Protect&PAGE_GUARD)
            and not (info.Protect & (PAGE_EXECUTE|PAGE_EXECUTE_READ|PAGE_EXECUTE_READWRITE|PAGE_EXECUTE_WRITECOPY))):
            out.append((info.BaseAddress, info.RegionSize))
        if nxt<=addr: break
        addr=nxt
    return out

def read(h, addr, size):
    buf=(ctypes.c_ubyte*size)(); n=ctypes.c_size_t()
    if not k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, size, ctypes.byref(n)):
        return None
    return bytes(buf[:n.value])

def main_pid():
    for p in psutil.process_iter(["pid","name","cmdline"]):
        if (p.info.get("name") or "").lower()=="weixin.exe":
            cmd=p.info.get("cmdline") or []
            if not any(a.startswith("--type=") for a in cmd):
                return p.info["pid"]
    return None

def parse_varint(buf, i):
    shift=0; result=0
    while i < len(buf):
        b = buf[i]; i += 1
        result |= (b & 0x7f) << shift
        if not (b & 0x80): return result, i
        shift += 7
        if shift > 35: return None, i
    return None, i

WXID_OK = set(range(0x30, 0x3a)) | set(range(0x41, 0x5b)) | set(range(0x61, 0x7b)) | {ord('_'), ord('-'), ord('.'), ord('@')}

def find_envelopes(buf):
    out = []
    n = len(buf)
    i = 0
    while i < n - 6:
        if buf[i] != 0x0a:
            i += 1; continue
        outer_len, j = parse_varint(buf, i+1)
        if outer_len is None or outer_len < 4 or outer_len > 256:
            i += 1; continue
        if j + outer_len > n:
            i += 1; continue
        # inner: 0a <wlen> <wxid>
        if buf[j] != 0x0a:
            i += 1; continue
        wlen, k = parse_varint(buf, j+1)
        if wlen is None or wlen < 4 or wlen > 64:
            i += 1; continue
        if k + wlen != j + outer_len:
            i += 1; continue
        wxid = buf[k:k+wlen]
        if not all(b in WXID_OK for b in wxid):
            i += 1; continue
        # next field at outer level: 0x12 <tlen> <text>
        m = k + wlen
        if m >= n or buf[m] != 0x12:
            i += 1; continue
        tlen, t = parse_varint(buf, m+1)
        if tlen is None or tlen < 1 or tlen > 4096:
            i += 1; continue
        if t + tlen > n:
            break
        text = buf[t:t+tlen]
        try:
            txt = text.decode("utf-8")
        except UnicodeDecodeError:
            i += 1; continue
        if any(ord(c) < 0x20 and c not in "\n\r\t" for c in txt):
            i += 1; continue
        out.append((wxid.decode("ascii"), txt))
        i = t + tlen
    return out

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--limit", type=int, default=200)
    args = ap.parse_args()

    pid = main_pid()
    print("pid=", pid)
    h = k32.OpenProcess(PROCESS_QUERY_INFORMATION|PROCESS_VM_READ, False, pid)
    print("handle=", h, "err=", ctypes.get_last_error())
    if not h:
        sys.exit(1)
    seen = []
    seen_set = set()
    for base, size in regions(h):
        offset = 0
        while offset < size:
            want = min(2*1024*1024, size-offset)
            data = read(h, base+offset, want)
            if data is None: break
            for wxid, txt in find_envelopes(data):
                key = (wxid, txt)
                if key in seen_set: continue
                seen_set.add(key); seen.append(key)
            offset += want
    k32.CloseHandle(h)
    out_lines = [f"envelopes={len(seen)}"]
    for wxid, txt in seen[:args.limit]:
        safe = txt.replace("\n", "\\n")
        if len(safe) > 200: safe = safe[:200] + "..."
        out_lines.append(f"{wxid} | {safe}")
    text = "\n".join(out_lines)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text)
