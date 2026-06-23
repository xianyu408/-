from __future__ import annotations
import argparse, ctypes, ctypes.wintypes as wt, sys
import psutil

PROCESS_QUERY_INFORMATION=0x400
PROCESS_VM_READ=0x10
MEM_COMMIT=0x1000
PAGE_NOACCESS=0x01
PAGE_GUARD=0x100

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
        if info.State==MEM_COMMIT and info.Protect!=0 and not (info.Protect&PAGE_NOACCESS) and not (info.Protect&PAGE_GUARD):
            out.append((info.BaseAddress, info.RegionSize, info.Protect, info.Type))
        if nxt<=addr: break
        addr=nxt
    return out

def read(h, addr, size):
    buf=(ctypes.c_ubyte*size)(); n=ctypes.c_size_t()
    if not k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, size, ctypes.byref(n)): return None
    return bytes(buf[:n.value])

def weixin_procs():
    out=[]
    for p in psutil.process_iter(["pid","name","cmdline"]):
        if (p.info.get("name") or "").lower()=="weixin.exe":
            cmd=p.info.get("cmdline") or []
            kind="main" if not any(a.startswith("--type=") for a in cmd) else next((a for a in cmd if a.startswith("--type=")), "child")
            out.append((p.info["pid"], kind))
    return out

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--probe", required=True)
    args=ap.parse_args()
    needles=[("utf8", args.probe.encode("utf-8")), ("utf16", args.probe.encode("utf-16-le"))]
    for pid, kind in weixin_procs():
        h=k32.OpenProcess(PROCESS_QUERY_INFORMATION|PROCESS_VM_READ, False, pid)
        if not h:
            print(f"[pid={pid} {kind}] open err={ctypes.get_last_error()}"); continue
        hits=0; scanned=0
        try:
            for base,size,prot,typ in regions(h):
                off=0
                while off<size:
                    want=min(4*1024*1024, size-off)
                    d=read(h, base+off, want)
                    if d is None: break
                    scanned+=len(d)
                    for label,nd in needles:
                        pos=0
                        while True:
                            f=d.find(nd,pos)
                            if f<0: break
                            ctx=d[max(0,f-48):f+len(nd)+48]
                            print(f"[pid={pid} {kind}] HIT {label} addr=0x{base+off+f:x} prot=0x{prot:x} type=0x{typ:x}")
                            print(f"    ctx={ctx.hex()}")
                            hits+=1
                            pos=f+1
                    off+=want
        finally:
            k32.CloseHandle(h)
        print(f"[pid={pid} {kind}] scanned={scanned/1_000_000:.0f}MB hits={hits}")

if __name__=="__main__":
    main()
