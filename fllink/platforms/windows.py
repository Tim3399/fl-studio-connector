"""Windows: loopMIDI/teVirtualMIDI for MIDI, user32 for shortcuts and windows, the registry for FL's folders."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

NAME = "windows"

KEYSTROKE_HINT = ""

_CTRL, _ALT, _Y, _LEFT, _RIGHT = 0x11, 0x12, 0x59, 0x25, 0x27          # virtual keys
_C, _F, _SHIFT, _ENTER, _F3, _ESC = 0x43, 0x46, 0x10, 0x0D, 0x72, 0x1B
_B, _V, _DELETE, _END, _BACKSPACE = 0x42, 0x56, 0x2E, 0x23, 0x08


class MidiPort:
    """The wake-up port. An existing one (loopMIDI's "FLLink") is opened with winmm. If there is none, FLLink creates
    "FLLink" itself with teVirtualMIDI, the driver loopMIDI installs (System32\\teVirtualMIDI64.dll); the loopMIDI app
    need not run. The port lives while this process holds it and echoes what other processes send into it, like a
    loopMIDI port, so a second FLLink process can wake FL through it too."""

    def __init__(self, pick, name: str = "FLLink"):
        import ctypes
        import ctypes.wintypes as wintypes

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
        found = pick(names)
        self.created = found is None
        if self.created:
            self._create(name)
            return
        self.name = found
        self.handle = ctypes.c_void_p()
        code = self.mm.midiOutOpen(ctypes.byref(self.handle), names.index(self.name), None, None, 0)
        if code:
            raise RuntimeError(f"MIDI port '{self.name}' cannot be opened (winmm code {code}).")

    def _create(self, name: str) -> None:
        import ctypes
        import ctypes.wintypes as wintypes
        try:
            dll = ctypes.WinDLL("teVirtualMIDI64.dll" if ctypes.sizeof(ctypes.c_void_p) == 8 else "teVirtualMIDI.dll")
        except OSError:
            raise RuntimeError(f"No MIDI port '{name}' and no teVirtualMIDI driver to create one. Install loopMIDI once "
                               "(https://www.tobias-erichsen.de/software/loopmidi.html); FLLink then creates and "
                               "keeps the port itself, the loopMIDI app need not run.") from None
        callback = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte), wintypes.DWORD,
                                      ctypes.c_size_t)
        dll.virtualMIDICreatePortEx2.restype = ctypes.c_void_p
        dll.virtualMIDICreatePortEx2.argtypes = [wintypes.LPCWSTR, callback, ctypes.c_size_t, wintypes.DWORD,
                                                 wintypes.DWORD]
        dll.virtualMIDISendData.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte), wintypes.DWORD]
        dll.virtualMIDISendData.restype = wintypes.BOOL
        dll.virtualMIDIClosePort.argtypes = [ctypes.c_void_p]

        def echo(port, data, length, _instance):             # another process wrote into the port: pass it on
            if port and data and length:
                dll.virtualMIDISendData(port, data, length)

        self._echo = callback(echo)                          # keep a reference, or ctypes frees the callback
        PARSE_RX = 1                                         # deliver whole MIDI messages to the callback
        self._port = dll.virtualMIDICreatePortEx2(name, self._echo, 0, 65535, PARSE_RX)
        if not self._port:
            raise RuntimeError(f"teVirtualMIDI could not create the MIDI port '{name}' (Windows error "
                               f"{ctypes.GetLastError()}).")
        self._dll, self.name = dll, name
        import atexit
        atexit.register(self.close)

    def send(self, status: int, control: int, value: int) -> None:
        if self.created:
            import ctypes
            data = (ctypes.c_ubyte * 3)(status, control, value)
            self._dll.virtualMIDISendData(self._port, data, 3)
        else:
            self.mm.midiOutShortMsg(self.handle, status | control << 8 | value << 16)

    def close(self) -> None:
        if self.created and getattr(self, "_port", None):
            self._dll.virtualMIDIClosePort(self._port)
            self._port = None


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
    import ctypes.wintypes as wintypes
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


def press_clone_channel() -> bool:
    return _keys([(_ALT, 0), (_C, 0), (_C, 2), (_ALT, 2)])                                     # Alt+C


def press_edit(action: str) -> bool:
    """FL's edit keys in the focused window: duplicate (Ctrl+B), copy (Ctrl+C), paste (Ctrl+V), delete (Delete)."""
    key = {"duplicate": _B, "copy": _C, "paste": _V}.get(action)
    if action == "delete":
        return _keys([(_DELETE, 0), (_DELETE, 2)])
    if key is None:
        raise ValueError(f"unknown edit action {action!r}")
    return _keys([(_CTRL, 0), (key, 0), (key, 2), (_CTRL, 2)])


def press_browser_search(text: str, enter: bool = True) -> bool:
    """Ctrl+F in FL's focused browser (search all folders), the old text removed (TR: "3x Osc" stayed in the field,
    and typing added to it), the text, Enter. An empty text clears the search, so the browser lists everything
    again. Characters without a key on this keyboard layout are left out."""
    import ctypes
    keys = [(_CTRL, 0), (_F, 0), (_F, 2), (_CTRL, 2), (_END, 0), (_END, 2)] + [(_BACKSPACE, 0), (_BACKSPACE, 2)] * 64
    for ch in text:
        code = ctypes.windll.user32.VkKeyScanW(ord(ch))
        if code == -1 or code & 0xFFFF == 0xFFFF:
            continue
        vk, mods = code & 0xFF, (code >> 8) & 0xFF
        held = [k for bit, k in ((1, _SHIFT), (2, _CTRL), (4, _ALT)) if mods & bit]
        keys += [(k, 0) for k in held] + [(vk, 0), (vk, 2)] + [(k, 2) for k in reversed(held)]
    # TR: FL selects the first hit by itself within about 2 s; Enter then moves the selection away (to "Fruity")
    return _keys([*keys, (_ENTER, 0), (_ENTER, 2)] if enter else keys)


def press_next_search_hit() -> bool:
    return _keys([(_F3, 0), (_F3, 2)])                                                        # F3


def press_escape() -> bool:
    return _keys([(_ESC, 0), (_ESC, 2)])


def bring_fl_to_front() -> bool:
    return _keys([])


def press_move_mixer_track(left: bool, times: int) -> bool:
    arrow, ext = _LEFT if left else _RIGHT, 1                        # arrows are extended keys
    return _keys([(_ALT, 0)] + [(arrow, ext), (arrow, ext | 2)] * times + [(_ALT, 2)])


def _keys(keys: list[tuple[int, int]]) -> bool:
    import ctypes
    import ctypes.wintypes as wintypes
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
    user.GetForegroundWindow.restype = wintypes.HWND
    if process(user.GetForegroundWindow()) != process(found[0]) and not _bring_to_front(user, found[0]):
        return False
    for key, flags in keys:
        user.keybd_event(key, 0, flags, 0)
        time.sleep(0.02)
    return True


def _bring_to_front(user, hwnd) -> bool:
    """Windows lets a background program take the focus only in some cases. Try, in this order: a tap on Alt, then
    attaching to the input of the window in front (the usual way for tools); True if FL is in front afterwards."""
    import ctypes
    import ctypes.wintypes as wintypes
    kernel = ctypes.windll.kernel32
    target = wintypes.HWND(hwnd)

    def front() -> bool:
        pid_a, pid_b = wintypes.DWORD(), wintypes.DWORD()
        user.GetWindowThreadProcessId(user.GetForegroundWindow(), ctypes.byref(pid_a))
        user.GetWindowThreadProcessId(target, ctypes.byref(pid_b))
        return pid_a.value == pid_b.value

    if user.IsIconic(target):
        user.ShowWindow(target, 9)                                  # SW_RESTORE
    user.keybd_event(0x12, 0, 0, 0)                                 # a tap on Alt
    user.keybd_event(0x12, 0, 2, 0)
    user.SetForegroundWindow(target)
    time.sleep(0.15)
    if front():
        return True
    mine = kernel.GetCurrentThreadId()
    theirs = user.GetWindowThreadProcessId(user.GetForegroundWindow(), None)
    attached = theirs and theirs != mine and user.AttachThreadInput(mine, theirs, True)
    try:
        user.BringWindowToTop(target)
        user.SetForegroundWindow(target)
        user.SetFocus(target)
    finally:
        if attached:
            user.AttachThreadInput(mine, theirs, False)
    time.sleep(0.15)
    return front()


def fl_windows() -> list[dict]:
    """FL's visible windows and the windows inside them: {"id", "title", "kind", "box": (left, top, right, bottom)}."""
    import ctypes
    import ctypes.wintypes as wintypes
    user, out = ctypes.windll.user32, []
    owner, wanted = wintypes.DWORD(), wintypes.DWORD()
    title_of = ctypes.create_unicode_buffer(200)
    kind_of = ctypes.create_unicode_buffer(80)

    def row(hwnd) -> dict:
        box = wintypes.RECT()
        user.GetWindowTextW(wintypes.HWND(hwnd), title_of, 200)
        user.GetClassNameW(wintypes.HWND(hwnd), kind_of, 80)
        user.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(box))
        return {"id": hwnd, "title": title_of.value, "kind": kind_of.value,
                "box": (box.left, box.top, box.right, box.bottom)}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def inner(hwnd, _):
        if user.IsWindowVisible(wintypes.HWND(hwnd)):
            out.append(row(hwnd))
        return True

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def outer(hwnd, _):
        user.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(owner))
        if owner.value == wanted.value and user.IsWindowVisible(wintypes.HWND(hwnd)):
            out.append(row(hwnd))
            user.EnumChildWindows(wintypes.HWND(hwnd), inner, 0)
        return True

    if not _keys([]):                                               # brings FL to the front, presses nothing
        return []
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId(wintypes.HWND(user.GetForegroundWindow()), ctypes.byref(wanted))
    user.EnumWindows(outer, 0)
    return out


def window_at(x: int, y: int) -> list[int]:
    """The window a user would hit at this screen point and the windows around it, innermost first."""
    import ctypes
    import ctypes.wintypes as wintypes
    user = ctypes.windll.user32
    user.WindowFromPoint.argtypes, user.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
    user.GetParent.argtypes, user.GetParent.restype = [wintypes.HWND], wintypes.HWND
    chain, hwnd = [], user.WindowFromPoint(wintypes.POINT(x, y))
    while hwnd and len(chain) < 20:
        chain.append(hwnd)
        hwnd = user.GetParent(hwnd)
    return chain


def drop_file(path: str, x: int, y: int, let_go: bool) -> dict:
    """Drop a file at a screen point as if dragged from Explorer; let_go=False only asks whether it would be taken."""
    from .windows_drop import drop
    return drop(path, x, y, let_go, seconds=1.0)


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
        raise PermissionError(f"Copying to {target} failed (robocopy {code}). Run as administrator "
                              "or set FLLINK_VST3_DIR to a folder that FL scans for VST3.")
    return True


def ninja_finds_compiler() -> bool:
    return bool(os.environ.get("VSCMD_VER"))               # only inside a Visual Studio developer shell


def write_launcher(folder: Path, python: Path) -> Path:
    """connect.cmd, with python.exe so that the connector gets a console window."""
    console = python.with_name("python.exe") if python.name.lower() == "pythonw.exe" else python
    path = folder / "connect.cmd"
    path.write_text(f'@title FLLink connector\r\n@"{console}" -m fllink connect\r\n'
                    f'@if errorlevel 1 pause\r\n', encoding="utf-8")
    # FLLink Tap starts this one with its window hidden (Tim: no terminal); it ends when no tap is left.
    log = folder / "connector.log"
    (folder / "connect-hidden.cmd").write_text(f'@"{console}" -m fllink connect --with-tap > "{log}" 2>&1\r\n',
                                               encoding="utf-8")
    return path
