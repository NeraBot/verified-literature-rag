from __future__ import annotations

import ctypes
import os
import signal
import subprocess
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


class IsolationError(RuntimeError):
    pass


class IsolationTimeout(IsolationError):
    pass


@dataclass(frozen=True)
class IsolatedResult:
    returncode: int
    stdout: bytes
    stderr: bytes


def run_isolated_python(
    script: Path,
    arguments: Sequence[str],
    *,
    timeout_seconds: float,
    memory_bytes: int,
    max_output_bytes: int,
) -> IsolatedResult:
    command = [os.fspath(Path(os.sys.executable).resolve()), os.fspath(script), *arguments]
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
        preexec_fn=preexec_fn,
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
        return IsolatedResult(process.returncode, stdout, stderr)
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
