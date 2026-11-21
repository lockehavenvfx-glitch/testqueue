"""Resource guard: wait in the lane slot until RAM (and VRAM on gpu) is free."""

from __future__ import annotations

import ctypes
import subprocess
import time
from typing import Callable, TypedDict

from testqueue.config import LANES, Config

_NVIDIA_SMI_TIMEOUT_SECONDS = 5.0
_CREATE_NO_WINDOW = 0x08000000
_BYTES_PER_MB = 1024 * 1024


class GuardOutcome(TypedDict):
    ok: bool
    waited_seconds: float
    free_ram_mb: int
    free_vram_mb: int | None
    reason: str


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def free_ram_mb() -> int:
    """Available physical memory in MB (GlobalMemoryStatusEx)."""
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("GlobalMemoryStatusEx failed; cannot read free RAM")
    return int(status.ullAvailPhys // _BYTES_PER_MB)


def free_vram_mb() -> int | None:
    """Free VRAM in MB, minimum across GPUs, from nvidia-smi; None if unavailable."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=_NVIDIA_SMI_TIMEOUT_SECONDS,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    text = proc.stdout.decode("utf-8", errors="replace")
    try:
        values = [int(float(line.strip())) for line in text.splitlines() if line.strip()]
    except ValueError:
        return None
    if not values:
        return None
    return max(0, min(values))


def _shortfalls(lane: str, cfg: Config, ram: int, vram: int | None) -> list[str]:
    short: list[str] = []
    if ram < cfg.min_free_ram_mb:
        short.append(
            f"RAM {ram} MB free, need {cfg.min_free_ram_mb} MB "
            f"({cfg.min_free_ram_mb - ram} MB short)"
        )
    if lane == "gpu":
        if vram is None:
            short.append("VRAM unreadable (nvidia-smi unavailable or failed)")
        elif vram < cfg.min_free_vram_mb:
            short.append(
                f"VRAM {vram} MB free, need {cfg.min_free_vram_mb} MB "
                f"({cfg.min_free_vram_mb - vram} MB short)"
            )
    return short


def wait_for_resources(
    lane: str,
    cfg: Config,
    *,
    ram_probe: Callable[[], int] = free_ram_mb,
    vram_probe: Callable[[], int | None] = free_vram_mb,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    on_wait: Callable[[str], None] | None = None,
) -> GuardOutcome:
    """Poll until the lane's resources are free or its wait timeout elapses."""
    if lane not in LANES:
        raise ValueError(f"unknown lane {lane!r}; expected one of {LANES}")
    timeout = cfg.lanes[lane].wait_timeout_seconds
    interval = cfg.poll_interval_seconds
    start = clock()
    first = True
    while True:
        ram = ram_probe()
        vram = vram_probe() if lane == "gpu" else None
        short = _shortfalls(lane, cfg, ram, vram)
        waited = 0.0 if first else clock() - start
        if not short:
            return GuardOutcome(
                ok=True, waited_seconds=waited, free_ram_mb=ram, free_vram_mb=vram, reason=""
            )
        detail = "; ".join(short)
        if waited >= timeout:
            return GuardOutcome(
                ok=False,
                waited_seconds=waited,
                free_ram_mb=ram,
                free_vram_mb=vram,
                reason=f"resources never freed after {waited:.0f}s on the {lane} lane: {detail}",
            )
        if on_wait is not None:
            on_wait(f"waiting for resources on the {lane} lane: {detail}")
        sleep(interval)
        first = False
