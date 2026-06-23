from __future__ import annotations
"""Probe the Weixin main process memory for a UTF-8/UTF-16 needle."""
import argparse, ctypes, ctypes.wintypes as wt, json, os, sys, time
from dataclasses import dataclass, asdict

import psutil

PROCESS_QUERY_INFORMATION=0x400
PROCESS_VM_READ=0x10
MEM_COMMIT=0x1000
PAGE_NOACCESS=0x01
PAGE_GUARD=0x100

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

class MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_ulonglong),
        ("AllocationBase", ctypes.c_ulonglong),
        ("AllocationProtect", wt.DWORD),
        ("__a1", wt.DWORD),
        ("RegionSize", ctypes.c_ulonglong),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
        ("__a2", wt.DWORD),
    ]

k32.OpenProcess.argtypes=[wt.DWORD, wt.BOOL, wt.DWORD]; k32.OpenProcess.restype=wt.HANDLE
k32.CloseHandle.argtypes=[wt.HANDLE]; k32.CloseHandle.restype=wt.BOOL
k32.ReadProcessMemory.argtypes=[wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]; k32.ReadProcessMemory.restype=wt.BOOL
k32.VirtualQueryEx.argtypes=[wt.HANDLE, ctypes.c_void_p, ctypes.POINTER(MBI), ctypes.c_size_t]; k32.VirtualQueryEx.restype=ctypes.c_size_t

def regions(h):
    info=MBI(); addr=0; out=[]
    while addr < (1<<47):
        rc=k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(info), ctypes.sizeof(info))
        if rc==0: break
        nxt=info.BaseAddress+info.RegionSize
        if (info.State==MEM_COMMIT and info.Protect!=0
            and not (info.Protect&PAGE_NOACCESS) and not (info.Protect&PAGE_GUARD)):
            out.append((info.BaseAddress, info.RegionSize, info.Protect))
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
            cmd = p.info.get("cmdline") or []
            if not any(a.startswith("--type=") for a in cmd):
                return p.info["pid"]
    return None

def scan(pid, needles, out_path):
    h = k32.OpenProcess(PROCESS_QUERY_INFORMATION|PROCESS_VM_READ, False, pid)
    err = ctypes.get_last_error()
    out = {"pid": pid, "open_err": err, "handle": int(h or 0), "needles": [n.hex() for n in needles], "regions": 0, "scanned_mb": 0.0, "hits": []}
    if not h:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f); return
    try:
        regs = regions(h); out["regions"] = len(regs)
        scanned = 0
        for base, size, _prot in regs:
            offset = 0
            while offset < size:
                want = min(4*1024*1024, size-offset)
                data = read(h, base+offset, want)
                if data is None: break
                scanned += len(data)
                for needle in needles:
                    pos=0
                    while True:
                        f = data.find(needle, pos)
                        if f<0: break
                        sample = data[max(0,f-32):f+len(needle)+32].hex()
                        out["hits"].append({"addr": base+offset+f, "len": len(needle), "needle": needle.hex(), "around": sample})
                        if len(out["hits"])>200: break
                        pos = f+1
                    if len(out["hits"])>200: break
                offset += want
                if len(out["hits"])>200: break
            if len(out["hits"])>200: break
        out["scanned_mb"] = scanned / 1_000_000
    finally:
        k32.CloseHandle(h)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    pid = main_pid()
    if pid is None:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"error": "no Weixin main process"}, f)
        sys.exit(2)
    needles = [args.probe.encode("utf-8"), args.probe.encode("utf-16-le")]
    scan(pid, needles, args.out)
