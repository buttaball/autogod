"""Windows Job Objects: stop a command and everything it started, without guessing by PID.

Each spawned command is created suspended, put in a kill-on-close job, then resumed, so nothing it starts can
escape the job. Killing the job kills exactly its members; a reused PID can never hit an unrelated program.
Stdlib (ctypes) only. Every function is a harmless no-op off Windows."""
import sys

WIN = sys.platform.startswith("win")
CREATE_SUSPENDED = 0x00000004

if WIN:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _nt = ctypes.WinDLL("ntdll")
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.c_void_p]
    _nt.NtResumeProcess.argtypes = [wintypes.HANDLE]

    class _Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _Counters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("ro", "wo", "oo", "rb", "wb", "ob")]

    class _Extended(ctypes.Structure):
        _fields_ = [("Basic", _Basic), ("Io", _Counters), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class _Accounting(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                    ("ThisPeriodUserTime", ctypes.c_int64), ("ThisPeriodKernelTime", ctypes.c_int64),
                    ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]

    _ACCESS = 0x0100 | 0x0001 | 0x0800   # SET_QUOTA | TERMINATE | SUSPEND_RESUME


def suspended_flag() -> int:
    """creationflags bit to add when spawning; 0 off Windows."""
    return CREATE_SUSPENDED if WIN else 0


def adopt(proc):
    """Put a process that was spawned with CREATE_SUSPENDED into a new kill-on-close job, then resume it.
    Always resumes (even if the job could not be made) so the command never hangs. Returns the job handle or None;
    the handle is kept on proc so terminate()/release() can find it."""
    if not WIN:
        return None
    job = None
    try:
        ph = _k32.OpenProcess(_ACCESS, False, int(proc.pid))
    except (TypeError, ValueError, ctypes.ArgumentError):
        return None   # no usable pid: nothing to adopt or resume
    try:
        h = _k32.CreateJobObjectW(None, None)
        if h:
            info = _Extended()
            info.Basic.LimitFlags = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if (_k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info))
                    and ph and _k32.AssignProcessToJobObject(h, ph)):
                job = h
            else:
                _k32.CloseHandle(h)
    finally:
        if ph:
            _nt.NtResumeProcess(ph)
            _k32.CloseHandle(ph)
    proc._ag_job = job
    return job


def terminate(proc) -> bool:
    """Kill every process in proc's job. False if it has no job (caller falls back to taskkill)."""
    job = getattr(proc, "_ag_job", None)
    if not WIN or not job:
        return False
    ok = bool(_k32.TerminateJobObject(job, 1))
    _k32.CloseHandle(job)
    proc._ag_job = None
    return ok


def release(proc) -> None:
    """The command ended by itself: free the job handle, unless it left background processes running
    (closing the handle would kill them; they then live until the job is stopped or AUTOGOD exits)."""
    job = getattr(proc, "_ag_job", None)
    if not WIN or not job:
        return
    acc = _Accounting()
    if _k32.QueryInformationJobObject(job, 1, ctypes.byref(acc), ctypes.sizeof(acc), None) and acc.ActiveProcesses == 0:
        _k32.CloseHandle(job)
        proc._ag_job = None
