"""Press FL shortcuts, and only when FL really has the keyboard: "run last script again" and moving mixer tracks."""
from __future__ import annotations

import subprocess
import sys
import time


CTRL, ALT, Y, LEFT, RIGHT = 0x11, 0x12, 0x59, 0x25, 0x27          # Windows virtual keys
_MAC_ARROW = {LEFT: 123, RIGHT: 124}                                # macOS key codes


def run_last_script() -> bool:
    if sys.platform == "win32":
        return _windows([(CTRL, 0), (ALT, 0), (Y, 0), (Y, 2), (ALT, 2), (CTRL, 2)])         # Ctrl+Alt+Y
    return sys.platform == "darwin" and _mac('keystroke "y" using {command down, option down}')


def move_mixer_track(steps: int) -> bool:
    """Alt/Opt+Left (steps < 0) or Right (steps > 0), |steps| times: FL moves the selected mixer track/s by one each
    time (FL manual, Basics > Shortcuts > Mixer). The caller selects the track and focuses the mixer first."""
    if not steps:
        return True
    arrow, n = (LEFT, -steps) if steps < 0 else (RIGHT, steps)
    if sys.platform == "win32":
        ext = 1                                                    # arrows are extended keys
        return _windows([(ALT, 0)] + [(arrow, ext), (arrow, ext | 2)] * n + [(ALT, 2)])
    return sys.platform == "darwin" and _mac(
        f"repeat {n} times\nkey code {_MAC_ARROW[arrow]} using {{option down}}\ndelay 0.05\nend repeat")


def _windows(keys: list[tuple[int, int]]) -> bool:
    import ctypes
    from ctypes import wintypes
    user = ctypes.windll.user32

    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = wintypes.HANDLE

    def process(hwnd):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        return pid.value

    def is_fl(hwnd):
        handle = kernel.OpenProcess(0x1000, False, process(hwnd))        # query limited information
        if not handle:
            return False
        path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        ok = kernel.QueryFullProcessImageNameW(wintypes.HANDLE(handle), 0, path, ctypes.byref(size))
        kernel.CloseHandle(wintypes.HANDLE(handle))
        return bool(ok) and path.value.rsplit("\\", 1)[-1].lower().startswith(("fl64", "fl.exe"))

    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        if user.IsWindowVisible(wintypes.HWND(hwnd)) and user.GetWindowTextLengthW(wintypes.HWND(hwnd)) and is_fl(hwnd):
            name = ctypes.create_unicode_buffer(64)
            user.GetClassNameW(wintypes.HWND(hwnd), name, 64)
            found.insert(0 if "MainForm" in name.value else len(found), hwnd)
        return True

    user.EnumWindows(visit, 0)
    if not found:
        return False
    user.keybd_event(0x12, 0, 0, 0)              # a tap on Alt lets a background program change the focus
    user.keybd_event(0x12, 0, 2, 0)
    user.SetForegroundWindow(wintypes.HWND(found[0]))
    time.sleep(0.2)
    user.GetForegroundWindow.restype = wintypes.HWND
    if process(user.GetForegroundWindow()) != process(found[0]):
        return False
    for key, flags in keys:
        user.keybd_event(key, 0, flags, 0)
        time.sleep(0.02)
    return True


def _mac(keys: str) -> bool:
    script = '''tell application "System Events"
set fl to first process whose name contains "FL Studio" or name contains "OsxFL"
set frontmost of fl to true
delay 0.3
if frontmost of fl then
tell fl
%s
end tell
return "ok"
end if
end tell'''
    done = subprocess.run(["/usr/bin/osascript", "-e", script % keys], capture_output=True, text=True, timeout=30)
    return done.stdout.strip() == "ok"
