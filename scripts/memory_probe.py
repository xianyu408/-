from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import time
import uuid
from dataclasses import dataclass

import psutil

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010

MEM_COMMIT = 0x1000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class MEMORY_BASIC_INFORMATION64(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_ulonglong),
        ("AllocationBase", ctypes.c_ulonglong),
        ("AllocationProtect", wt.DWORD),
        ("__alignment1", wt.DWORD),
        ("RegionSize", ctypes.c_ulonglong),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
        ("__alignment2", wt.DWORD),
    ]


kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL
kernel32.ReadProcessMemory.argtypes = [
    wt.HANDLE,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
kernel32.ReadProcessMemory.restype = wt.BOOL
kernel32.VirtualQueryEx.argtypes = [
    wt.HANDLE,
    ctypes.c_void_p,
    ctypes.POINTER(MEMORY_BASIC_INFORMATION64),
    ctypes.c_size_t,
]
kernel32.VirtualQueryEx.restype = ctypes.c_size_t


@dataclass
class Region:
    base: int
    size: int


def iter_readable_regions(handle):
    info = MEMORY_BASIC_INFORMATION64()
    addr = 0
    out = []
    while addr < (1 << 47):
        rc = kernel32.VirtualQueryEx(handle, ctypes.c_void_p(addr), ctypes.byref(info), ctypes.sizeof(info))
        if rc == 0:
            break
        next_addr = info.BaseAddress + info.RegionSize
        if (
            info.State == MEM_COMMIT
            and info.Protect != 0
            and not (info.Protect & PAGE_NOACCESS)
            and not (info.Protect & PAGE_GUARD)
        ):
            out.append(Region(base=info.BaseAddress, size=info.RegionSize))
        if next_addr <= addr:
            break
        addr = next_addr
    return out


def read_chunk(handle, address, size):
    buffer = (ctypes.c_ubyte * size)()
    read = ctypes.c_size_t()
    ok = kernel32.ReadProcessMemory(handle, ctypes.c_void_p(address), buffer, size, ctypes.byref(read))
    if not ok:
        return None
    return bytes(buffer[: read.value])


def scan_process(pid, needles, chunk_size=4 * 1024 * 1024):
    handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not handle:
        print(f"[pid={pid}] OpenProcess failed err={ctypes.get_last_error()}")
        return []
    hits = []
    try:
        regions = iter_readable_regions(handle)
        scanned_bytes = 0
        for region in regions:
            offset = 0
            while offset < region.size:
                want = min(chunk_size, region.size - offset)
                data = read_chunk(handle, region.base + offset, want)
                if data is None:
                    break
                scanned_bytes += len(data)
                for needle in needles:
                    pos = 0
                    while True:
                        found = data.find(needle, pos)
                        if found < 0:
                            break
                        hits.append((region.base + offset + found, len(needle), needle))
                        pos = found + 1
                offset += want
        print(f"[pid={pid}] regions={len(regions)} bytes={scanned_bytes/1_000_000:.1f}MB hits={len(hits)}")
    finally:
        kernel32.CloseHandle(handle)
    return hits


def weixin_pids():
    out = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        info = proc.info
        name = (info.get("name") or "").lower()
        if name == "weixin.exe":
            cmdline = info.get("cmdline") or []
            kind = "main" if not any(arg.startswith("--type=") for arg in cmdline) else "child"
            out.append((info["pid"], kind))
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe", default=f"codex-probe-{uuid.uuid4().hex[:12]}")
    parser.add_argument("--wait", type=float, default=20.0)
    args = parser.parse_args()

    probe = args.probe
    print(f"probe = {probe!r}")
    print(f"Send a Weixin message containing this probe within {args.wait:.0f}s.")
    time.sleep(args.wait)

    needles = [probe.encode("utf-8"), probe.encode("utf-16-le")]
    pids = weixin_pids()
    main_pids = [p for p, kind in pids if kind == "main"]
    targets = main_pids or [p for p, _ in pids]
    print(f"weixin pids: {pids} -> targets={targets}")

    total_hits = 0
    for pid in targets:
        hits = scan_process(pid, needles)
        for addr, _, needle in hits[:5]:
            print(f"  hit pid={pid} addr=0x{addr:x} bytes={needle[:40]!r}")
        total_hits += len(hits)
    print(f"total hits: {total_hits}")
    return 0 if total_hits else 2


if __name__ == "__main__":
    raise SystemExit(main())
