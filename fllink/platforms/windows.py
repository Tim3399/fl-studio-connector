"""Windows: loopMIDI through winmm for MIDI, user32 for shortcuts and windows, the registry for FL's folders."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

NAME = "windows"

KEYSTROKE_HINT = ""

_CTRL, _ALT, _Y, _LEFT, _RIGHT = 0x11, 0x12, 0x59, 0x25, 0x27          # virtual keys


class MidiPort:
    """A loopMIDI port, opened with winmm (python-rtmidi is not needed on Windows)."""

    def __init__(self, pick):
        import ctypes
        from ctypes import wintypes

        class Caps(ctypes.Structure):
            _fields_ = [("mid", wintypes.WORD), ("pid", wintypes.WORD), ("version", wintypes.UINT),
                        ("name", wintypes.WCHAR * 32), ("technology", wintypes.WORD), ("voices", wintypes.WORD),
                        ("notes", wintypes.WORD), ("mask", wintypes.WORD), ("support", wintypes.DWORD)]

        self.mm = ctypes.windll.winmm
        names = []
        for i in range(self.mm.midiOutGetNumDevs()):
            caps = Caps()
            self.mm.midiOutGetDevCapsW(ctypes.c_size_t(i), ctypes.byref(caps), ctypes.sizeof(caps))
            names.append(caps.name)
        self.name = pick(names)
        self.handle = ctypes.c_void_p()
        code = self.mm.midiOutOpen(ctypes.byref(self.handle), names.index(self.name), None, None, 0)
        if code:
            raise RuntimeError(f"MIDI-Port '{self.name}' lässt sich nicht öffnen (winmm-Code {code}).")

    def send(self, status: int, control: int, value: int) -> None:
        self.mm.midiOutShortMsg(self.handle, status | control << 8 | value << 16)


def fl_user_data() -> Path | None:
    """The folder chosen in FL's File settings, else the user's Documents\\Image-Line (Documents can be moved)."""
    import winreg
    for key, value, suffix in (
        (r"Software\Image-Line\Shared\Paths", "Shared data", ""),
        (r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders", "Personal", "Image-Line"),
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                found = os.path.expandvars(winreg.QueryValueEx(k, value)[0]).strip()
        except OSError:
            continue
        if found:
            return Path(found) / suffix
    return None


def fl_install_dirs() -> list[Path]:
    base = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Image-Line"
    return sorted(base.glob("FL Studio*"), reverse=True)


def fl_window_title() -> str:
    """Such as "Song.flp - FL Studio 2026", which names the project."""
    import ctypes
    import re
    from ctypes import wintypes
    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if re.search(r"\.flp - FL Studio", buf.value):
                found.append(buf.value)
        return True

    try:
        user32.EnumWindows(visit, 0)
    except OSError:
        return ""
    return found[0] if found else ""


def press_run_last_script() -> bool:
    return _keys([(_CTRL, 0), (_ALT, 0), (_Y, 0), (_Y, 2), (_ALT, 2), (_CTRL, 2)])                # Ctrl+Alt+Y


def press_move_mixer_track(left: bool, times: int) -> bool:
    arrow, ext = _LEFT if left else _RIGHT, 1                        # arrows are extended keys
    return _keys([(_ALT, 0)] + [(arrow, ext), (arrow, ext | 2)] * times + [(_ALT, 2)])


def _keys(keys: list[tuple[int, int]]) -> bool:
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


def vst3_dir() -> Path:
    # FL 2026 (26.1.6) scans VST3 only in the system folder; extra search paths are scanned as VST2 only, so the
    # per-user folder %LOCALAPPDATA%\Programs\Common\VST3 is never found. Writing here needs admin rights.
    return Path(os.environ.get("COMMONPROGRAMFILES", r"C:\Program Files\Common Files")) / "VST3"


def copy_as_admin(source: Path, target: Path) -> bool:
    """Copy the bundle with admin rights; Windows shows its UAC prompt. robocopy /MIR replaces an older copy."""
    args = f'"{source}" "{target}" /MIR /NFL /NDL /NJH /NJS'
    ps = (f"$p = Start-Process robocopy.exe -ArgumentList '{args}' -Verb RunAs -Wait -PassThru; "
          "exit $p.ExitCode")
    code = subprocess.run(["powershell", "-NoProfile", "-Command", ps]).returncode
    if code >= 8 or not (target / "Contents").is_dir():    # robocopy: 0-7 is success
        raise PermissionError(f"Kopieren nach {target} fehlgeschlagen (robocopy {code}). Als Administrator "
                              "ausführen oder FLLINK_VST3_DIR auf einen Ordner setzen, den FL als VST3 durchsucht.")
    return True


def ninja_finds_compiler() -> bool:
    return bool(os.environ.get("VSCMD_VER"))               # only inside a Visual Studio developer shell


def write_launcher(folder: Path, python: Path) -> Path:
    """connect.cmd, with python.exe so that the connector gets a console window."""
    console = python.with_name("python.exe") if python.name.lower() == "pythonw.exe" else python
    path = folder / "connect.cmd"
    path.write_text(f'@title FLLink connector\r\n@"{console}" -m fllink connect\r\n'
                    f'@if errorlevel 1 pause\r\n', encoding="utf-8")
    return path
