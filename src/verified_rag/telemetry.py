from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any


def _process_io() -> tuple[int | None, int | None]:
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class IoCounters(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_ulonglong),
                    ("WriteOperationCount", ctypes.c_ulonglong),
                    ("OtherOperationCount", ctypes.c_ulonglong),
                    ("ReadTransferCount", ctypes.c_ulonglong),
                    ("WriteTransferCount", ctypes.c_ulonglong),
                    ("OtherTransferCount", ctypes.c_ulonglong),
                ]

            counters = IoCounters()
            process = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.kernel32.GetProcessIoCounters(
                wintypes.HANDLE(process), ctypes.byref(counters)
            ):
                return (
                    int(counters.ReadTransferCount),
                    int(counters.WriteTransferCount),
                )
        except (AttributeError, OSError, ValueError):
            return None, None
    path = "/proc/self/io"
    try:
        values = {}
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                key, value = line.split(":", 1)
                values[key.strip()] = int(value.strip())
        return values.get("read_bytes"), values.get("write_bytes")
    except (OSError, ValueError):
        return None, None


def _peak_memory_bytes() -> int | None:
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class ProcessMemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            process = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(
                wintypes.HANDLE(process),
                ctypes.byref(counters),
                counters.cb,
            ):
                return int(counters.PeakWorkingSetSize)
        except (AttributeError, OSError, ValueError):
            return None
    try:
        import resource

        value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return value if os.name == "nt" else value * 1024
    except (ImportError, OSError, ValueError):
        return None


@dataclass
class StageMeasurement:
    started_wall: float
    started_times: os.times_result
    started_read: int | None
    started_write: int | None

    @classmethod
    def start(cls) -> "StageMeasurement":
        read_bytes, write_bytes = _process_io()
        return cls(time.perf_counter(), os.times(), read_bytes, write_bytes)

    def finish(self) -> dict[str, Any]:
        ended_times = os.times()
        read_bytes, write_bytes = _process_io()

        def delta(end: int | None, start: int | None) -> int | None:
            if end is None or start is None:
                return None
            return max(0, end - start)

        return {
            "wall_seconds": max(0.0, time.perf_counter() - self.started_wall),
            "cpu_user_seconds": max(
                0.0, ended_times.user - self.started_times.user
            ),
            "cpu_kernel_seconds": max(
                0.0, ended_times.system - self.started_times.system
            ),
            "peak_memory_bytes": _peak_memory_bytes(),
            "read_bytes": delta(read_bytes, self.started_read),
            "write_bytes": delta(write_bytes, self.started_write),
        }
