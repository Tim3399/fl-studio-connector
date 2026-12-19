"""Press FL's "run last script again" shortcut, and only when FL really has the keyboard."""
from __future__ import annotations

import subprocess
import sys
import time


def run_last_script() -> bool:
    if sys.platform == "win32":
        return _windows()
    return sys.platform == "darwin" and _mac()


def _windows() -> bool:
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
    for key, up in ((0x11, 0), (0x12, 0), (0x59, 0), (0x59, 2), (0x12, 2), (0x11, 2)):      # Ctrl+Alt+Y
        user.keybd_event(key, 0, up, 0)
    return True


def _mac() -> bool:
    script = '''tell application "System Events"
set fl to first process whose name contains "FL Studio" or name contains "OsxFL"
set frontmost of fl to true
delay 0.3
if frontmost of fl then
tell fl to keystroke "y" using {command down, option down}
return "ok"
end if
end tell'''
    done = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=10)
    return done.stdout.strip() == "ok"
