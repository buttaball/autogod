"""Done ping: when a long turn ends (or AUTOGOD waits on a permission prompt) and the terminal is not the window
you are looking at, flash its taskbar entry and play one short sound. Windows only; everywhere else, and on any
failure, it quietly does nothing. When it cannot tell whether the window is focused, it stays silent."""
from __future__ import annotations

import os
import sys

from . import problems

WIN = sys.platform.startswith("win")

# SHQueryUserNotificationState values that mean a game, a presentation or another full-screen app
_BUSY_STATES = (2, 3, 4)   # QUNS_BUSY, QUNS_RUNNING_D3D_FULL_SCREEN, QUNS_PRESENTATION_MODE
_DESKTOP_CLASSES = ("Progman", "WorkerW", "Shell_TrayWnd")


def should_ping(cfg, elapsed: float, focused: bool | None, fullscreen: bool) -> bool:
    """The whole decision. focused None = could not tell, which counts as 'do not ping'."""
    if not getattr(cfg, "done_ping", True):
        return False
    if elapsed < float(getattr(cfg, "done_ping_after_s", 20)):
        return False
    if focused is not False:
        return False
    if fullscreen and not getattr(cfg, "done_ping_in_games", False):
        return False
    return True


# -- Windows probes (each one returns a safe answer on any error) -------------------------------------------------

def _ancestors() -> dict[int, str]:
    """pid -> exe name for this process and every parent above it."""
    import ctypes
    from ctypes import wintypes

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k = ctypes.windll.kernel32
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k.CreateToolhelp32Snapshot(2, 0)   # TH32CS_SNAPPROCESS
    table: dict[int, tuple[int, str]] = {}
    try:
        pe = PE()
        pe.dwSize = ctypes.sizeof(PE)
        ok = k.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            table[pe.th32ProcessID] = (pe.th32ParentProcessID, pe.szExeFile)
            ok = k.Process32NextW(snap, ctypes.byref(pe))
    finally:
        k.CloseHandle(snap)
    out: dict[int, str] = {}
    pid = os.getpid()
    while pid in table and pid not in out:
        out[pid] = table[pid][1]
        pid = table[pid][0]
    return out


def _failed(what: str, e: BaseException) -> None:
    """One notice "done ping failed: why" per kind of failure; the ping itself is a nicety and never stops a turn."""
    problems.warn(f"done ping failed ({what}): {str(e) or type(e).__name__}", f"done ping {what}")


def host_window() -> int:
    """The top-level window that hosts this terminal, or 0 when unsure."""
    import ctypes
    from ctypes import wintypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.GetAncestor.restype = wintypes.HWND
    u.GetForegroundWindow.restype = wintypes.HWND
    k.GetConsoleWindow.restype = wintypes.HWND
    con = k.GetConsoleWindow()
    if con:
        root = u.GetAncestor(con, 3)   # GA_ROOTOWNER: under Windows Terminal this is the terminal window
        if root and u.IsWindowVisible(root):
            return int(root)
    # fall back: the one visible top-level window of a Windows Terminal process above us
    anc = _ancestors()
    pids = {p for p, n in anc.items() if n.lower() in ("windowsterminal.exe", "wt.exe")}
    found: list[int] = []
    cb_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(h, _):
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids and u.IsWindowVisible(h) and not u.GetWindow(h, 4):   # GW_OWNER
            found.append(int(h))
        return True

    u.EnumWindows(cb_t(cb), 0)
    return found[0] if len(found) == 1 else 0


def is_focused() -> bool | None:
    """True if the terminal hosting AUTOGOD is the foreground window, False if not, None if unsure."""
    if not WIN:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.GetAncestor.restype = wintypes.HWND
        u.GetForegroundWindow.restype = wintypes.HWND
        host = host_window()
        if not host:
            return None
        fg = u.GetForegroundWindow()
        if not fg:
            return None
        return int(fg) == host or int(u.GetAncestor(fg, 3) or 0) == host
    except Exception as e:
        _failed("window check", e)
        return None


def in_fullscreen() -> bool:
    """A game or other full-screen app is in front: the shell says so, or the foreground window covers its monitor."""
    if not WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        state = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in _BUSY_STATES:
            return True
        u.GetForegroundWindow.restype = wintypes.HWND
        fg = u.GetForegroundWindow()
        if not fg:
            return False
        cls = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(fg, cls, 64)
        if cls.value in _DESKTOP_CLASSES:
            return False

        class MI(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]
        u.MonitorFromWindow.restype = wintypes.HANDLE
        mon = u.MonitorFromWindow(fg, 2)   # MONITOR_DEFAULTTONEAREST
        mi = MI()
        mi.cbSize = ctypes.sizeof(MI)
        r = wintypes.RECT()
        if not u.GetMonitorInfoW(mon, ctypes.byref(mi)) or not u.GetWindowRect(fg, ctypes.byref(r)):
            return False
        m = mi.rcMonitor
        return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
    except Exception as e:
        _failed("full-screen check", e)
        return False


def flash() -> None:
    """Flash the terminal's taskbar button until it is brought to the front. Never takes focus."""
    if not WIN:
        return
    try:
        import ctypes
        from ctypes import wintypes

        class FW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                        ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]
        host = host_window()
        if not host:
            return
        fw = FW(ctypes.sizeof(FW), host, 2 | 12, 0, 0)   # FLASHW_TRAY | FLASHW_TIMERNOFG
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(fw))
    except Exception as e:
        _failed("flash", e)


def sound(spec: str = "SystemNotification") -> None:
    """One short sound: a system alias, or the path of a .wav."""
    if not WIN:
        return
    try:
        import winsound
        spec = (spec or "SystemNotification").strip()
        if spec.lower().endswith(".wav") and os.path.isfile(os.path.expanduser(spec)):
            winsound.PlaySound(os.path.expanduser(spec), winsound.SND_FILENAME | winsound.SND_ASYNC)
        else:
            winsound.PlaySound(spec, winsound.SND_ALIAS | winsound.SND_ASYNC)
    except Exception as e:
        _failed("sound", e)


def done_ping(cfg, elapsed: float, *, focused=is_focused, fullscreen=in_fullscreen, do_flash=flash,
              do_sound=sound) -> bool:
    """Decide, then flash and sound. The probes and actions are arguments so tests can stub them."""
    try:
        if not getattr(cfg, "done_ping", True) or elapsed < float(getattr(cfg, "done_ping_after_s", 20)):
            return False                      # cheap exits first: no window calls for short turns
        if not should_ping(cfg, elapsed, focused(), fullscreen()):
            return False
        do_flash()
        do_sound(getattr(cfg, "done_sound", "SystemNotification"))
        return True
    except Exception as e:
        _failed("decision", e)
        return False
