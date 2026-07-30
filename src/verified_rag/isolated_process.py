from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path


class IsolationError(RuntimeError):
    pass


class IsolationTimeout(IsolationError):
    pass


@dataclass(frozen=True)
class IsolatedResult:
    returncode: int
    stdout: bytes
    stderr: bytes
    resource_usage: dict[str, int | float | str] = field(default_factory=dict)


def _isolated_command(script: Path, arguments: Sequence[str]) -> list[str]:
    executable = os.fspath(Path(sys.executable).resolve())
    if getattr(sys, "frozen", False):
        return [
            executable,
            "--internal-helper",
            script.stem,
            *arguments,
        ]
    return [executable, os.fspath(script), *arguments]


def run_isolated_python(
    script: Path,
    arguments: Sequence[str],
    *,
    timeout_seconds: float,
    memory_bytes: int,
    max_output_bytes: int,
) -> IsolatedResult:
    started = time.perf_counter()
    command = _isolated_command(script, arguments)
    preexec_fn = None
    start_new_session = os.name != "nt"
    if os.name != "nt":
        preexec_fn = _unix_limits(memory_bytes, timeout_seconds, max_output_bytes)
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        close_fds=True,
        start_new_session=start_new_session,
        preexec_fn=preexec_fn,  # noqa: PLW1509 - POSIX resource limits require it
        creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
    )
    job_handle = None
    try:
        if os.name == "nt":
            job_handle = _assign_windows_job(process, memory_bytes)
        try:
            stdout, stderr = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            _terminate_process_tree(process, job_handle)
            stdout, stderr = process.communicate()
            raise IsolationTimeout(
                f"Isolated PDF inspection exceeded {timeout_seconds:g} seconds"
            ) from exc
        if len(stdout) + len(stderr) > max_output_bytes:
            raise IsolationError("Isolated PDF inspection exceeded its output limit")
        usage: dict[str, int | float | str] = {
            "wall_seconds": round(time.perf_counter() - started, 6),
            "measurement_platform": os.name,
        }
        if os.name == "nt" and job_handle is not None:
            usage.update(_windows_job_usage(job_handle))
        return IsolatedResult(process.returncode, stdout, stderr, usage)
    finally:
        if job_handle is not None:
            ctypes.windll.kernel32.CloseHandle(job_handle)


def _terminate_process_tree(process: subprocess.Popen[bytes], job_handle: int | None) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt" and job_handle is not None:
        ctypes.windll.kernel32.TerminateJobObject(job_handle, 1)
    elif os.name != "nt":
        os.killpg(process.pid, signal.SIGKILL)
    else:
        process.kill()


def _unix_limits(memory_bytes: int, timeout_seconds: float, max_output_bytes: int):
    def apply() -> None:
        import resource

        cpu_seconds = max(1, int(timeout_seconds) + 1)
        resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        resource.setrlimit(resource.RLIMIT_FSIZE, (max_output_bytes, max_output_bytes))
        if hasattr(resource, "RLIMIT_NPROC"):
            resource.setrlimit(resource.RLIMIT_NPROC, (8, 8))

    return apply


def _assign_windows_job(process: subprocess.Popen[bytes], memory_bytes: int) -> int:
    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        process.kill()
        raise IsolationError("Windows could not create a PDF inspection Job Object")
    limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    limits.BasicLimitInformation.LimitFlags = 0x2000 | 0x0200 | 0x0008
    limits.BasicLimitInformation.ActiveProcessLimit = 8
    limits.JobMemoryLimit = memory_bytes
    configured = kernel32.SetInformationJobObject(
        handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)
    )
    assigned = configured and kernel32.AssignProcessToJobObject(
        handle, wintypes.HANDLE(process._handle)  # type: ignore[attr-defined]
    )
    if not assigned:
        process.kill()
        kernel32.CloseHandle(handle)
        raise IsolationError("Windows could not constrain the PDF inspection process")
    return int(handle)


def _windows_job_usage(job_handle: int) -> dict[str, int | float]:
    """Read final Windows Job Object accounting before its handle is closed."""

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_longlong),
            ("TotalKernelTime", ctypes.c_longlong),
            ("ThisPeriodTotalUserTime", ctypes.c_longlong),
            ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    extended = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    accounting = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    extended_ok = kernel32.QueryInformationJobObject(
        wintypes.HANDLE(job_handle),
        9,
        ctypes.byref(extended),
        ctypes.sizeof(extended),
        None,
    )
    accounting_ok = kernel32.QueryInformationJobObject(
        wintypes.HANDLE(job_handle),
        1,
        ctypes.byref(accounting),
        ctypes.sizeof(accounting),
        None,
    )
    usage: dict[str, int | float] = {}
    if extended_ok:
        usage.update(
            {
                "peak_process_memory_bytes": int(extended.PeakProcessMemoryUsed),
                "peak_job_memory_bytes": int(extended.PeakJobMemoryUsed),
                "read_bytes": int(extended.IoInfo.ReadTransferCount),
                "write_bytes": int(extended.IoInfo.WriteTransferCount),
            }
        )
    if accounting_ok:
        usage.update(
            {
                "cpu_user_seconds": round(accounting.TotalUserTime / 10_000_000, 6),
                "cpu_kernel_seconds": round(accounting.TotalKernelTime / 10_000_000, 6),
                "process_count": int(accounting.TotalProcesses),
                "page_fault_count": int(accounting.TotalPageFaultCount),
            }
        )
    return usage
