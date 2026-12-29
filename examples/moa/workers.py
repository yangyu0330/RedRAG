"""Windows lifetime guard for the two local workers created by this process."""

import os
from contextlib import contextmanager


@contextmanager
def ownership(directory):
    """Lock before either port check or token write. The OS releases the lock on exit."""
    if os.name != "nt":
        raise OSError("Windows x64 required")
    import msvcrt

    with (directory / "workers.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            with job() as assign:
                yield assign
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def job():
    """Close only our workers even when the console exits without unwinding Python."""
    import ctypes as c
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID

    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, with the basic and IO fields inlined.
    class Limits(c.Structure):
        _fields_ = [
            ("process_user_time", c.c_int64),
            ("job_user_time", c.c_int64),
            ("limit_flags", DWORD),
            ("min_working_set", c.c_size_t),
            ("max_working_set", c.c_size_t),
            ("active_process_limit", DWORD),
            ("affinity", c.c_size_t),
            ("priority", DWORD),
            ("scheduling", DWORD),
            ("io_counters", c.c_uint64 * 6),
            ("memory_limits_and_peaks", c.c_size_t * 4),
        ]

    api = c.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.argtypes = [LPVOID, LPCWSTR]
    api.CreateJobObjectW.restype = HANDLE
    api.SetInformationJobObject.argtypes = [HANDLE, c.c_int, LPVOID, DWORD]
    api.SetInformationJobObject.restype = BOOL
    api.AssignProcessToJobObject.argtypes = [HANDLE, HANDLE]
    api.AssignProcessToJobObject.restype = BOOL
    api.OpenProcess.argtypes = [DWORD, BOOL, DWORD]
    api.OpenProcess.restype = HANDLE
    api.CloseHandle.argtypes = [HANDLE]
    api.CloseHandle.restype = BOOL
    handle = api.CreateJobObjectW(None, None)
    if not handle:
        raise c.WinError(c.get_last_error())
    try:
        limits = Limits(limit_flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not api.SetInformationJobObject(handle, 9, c.byref(limits), c.sizeof(limits)):
            raise c.WinError(c.get_last_error())

        def attach(process):
            child = api.OpenProcess(0x0101, False, process.pid)  # SET_QUOTA | TERMINATE
            if not child:
                raise c.WinError(c.get_last_error())
            try:
                if not api.AssignProcessToJobObject(handle, child):
                    raise c.WinError(c.get_last_error())
            finally:
                api.CloseHandle(child)

        yield attach
    finally:
        api.CloseHandle(handle)
