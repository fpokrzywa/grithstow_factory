import ctypes
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import cast


class _IoCounters(ctypes.Structure):
    _fields_ = tuple(
        (name, ctypes.c_uint64)
        for name in (
            "read_ops",
            "write_ops",
            "other_ops",
            "read_bytes",
            "write_bytes",
            "other_bytes",
        )
    )


class _BasicLimits(ctypes.Structure):
    _fields_ = (
        ("process_time", ctypes.c_int64),
        ("job_time", ctypes.c_int64),
        ("flags", ctypes.c_uint32),
        ("min_working_set", ctypes.c_size_t),
        ("max_working_set", ctypes.c_size_t),
        ("active_processes", ctypes.c_uint32),
        ("affinity", ctypes.c_size_t),
        ("priority", ctypes.c_uint32),
        ("scheduling", ctypes.c_uint32),
    )


class _ExtendedLimits(ctypes.Structure):
    _fields_ = (
        ("basic", _BasicLimits),
        ("io", _IoCounters),
        ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t),
        ("peak_job_memory", ctypes.c_size_t),
    )


def _library(name: str) -> ctypes.CDLL:
    windll = cast("type[ctypes.CDLL]", vars(ctypes)["WinDLL"])
    return windll(name, use_last_error=True)


_Scalar = type[
    ctypes.c_void_p | ctypes.c_uint32 | ctypes.c_int | ctypes.c_long | ctypes.c_wchar_p
]


def _function(
    library: ctypes.CDLL, name: str, result: _Scalar, *args: _Scalar
) -> Callable[..., int | None]:
    function = library[name]
    function.restype = result
    function.argtypes = list(args)
    return function


@contextmanager
def _process(pid: int, access: int) -> Generator[int | None]:
    kernel = _library("kernel32")
    pointer = ctypes.c_void_p
    number = ctypes.c_uint32
    open_process = _function(
        kernel, "OpenProcess", pointer, number, ctypes.c_int, number
    )
    close = _function(kernel, "CloseHandle", ctypes.c_int, pointer)
    handle = open_process(access, 0, pid)
    try:
        yield handle
    finally:
        if handle:
            close(handle)


def _start_time(handle: int) -> str | None:
    pointer = ctypes.c_void_p
    query = _function(
        _library("kernel32"), "GetProcessTimes", ctypes.c_int, *([pointer] * 5)
    )
    times = (ctypes.c_uint64 * 4)()
    if query(handle, *(ctypes.byref(times, offset * 8) for offset in range(4))):
        return f"windows:{times[0]}"
    return None


def start_time(pid: int) -> str | None:
    with _process(pid, 0x1000) as handle:
        return _start_time(handle) if handle else None


def stop_orphan(pid: int, stamp: str) -> None:
    pointer = ctypes.c_void_p
    number = ctypes.c_uint32
    kernel = _library("kernel32")
    terminate = _function(kernel, "TerminateProcess", ctypes.c_int, pointer, number)
    wait = _function(kernel, "WaitForSingleObject", number, pointer, number)
    with _process(pid, 0x101001) as handle:
        if handle and _start_time(handle) == stamp and wait(handle, 0) != 0:
            terminate(handle, 1)
            if wait(handle, 5000) != 0:
                raise OSError("Could not stop the recorded agent.")


@contextmanager
def job(pid: int, record: Callable[[], None]) -> Generator[None]:
    kernel = _library("kernel32")
    pointer = ctypes.c_void_p
    number = ctypes.c_uint32
    boolean = ctypes.c_int
    create = _function(kernel, "CreateJobObjectW", pointer, pointer, ctypes.c_wchar_p)
    configure = _function(
        kernel, "SetInformationJobObject", boolean, pointer, number, pointer, number
    )
    assign = _function(kernel, "AssignProcessToJobObject", boolean, pointer, pointer)
    close = _function(kernel, "CloseHandle", boolean, pointer)
    resume = _function(_library("ntdll"), "NtResumeProcess", ctypes.c_long, pointer)
    handle = create(None, None)
    if not handle:
        raise OSError("Could not create an agent job.")
    try:
        limits = _ExtendedLimits()
        basic = cast("_BasicLimits", limits.basic)
        basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        with _process(pid, 0x0901) as child:
            if (
                not child
                or not configure(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
                or not assign(handle, child)
            ):
                raise OSError("Could not attach the agent to a Windows job.")
            record()
            if resume(child):
                raise OSError("Could not resume the Windows agent.")
        yield
    finally:
        close(handle)
