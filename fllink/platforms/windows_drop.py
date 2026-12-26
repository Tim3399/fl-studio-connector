"""Drop a file onto a window at a screen point, as if dragged there from Windows Explorer (OLE drag and drop).

FL's manual names this way for samples: "drag and drop the sample from the Browser or Windows Explorer onto Channel
Rack". FLLink is the drop source and decides when to let go, so no mouse button is pressed. Windows only.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import threading
import time

S_OK, S_FALSE = 0, 1
DROP, CANCEL, DEFAULT_CURSORS = 0x00040100, 0x00040101, 0x00040102
E_NOINTERFACE = -2147467262
COPY, MOVE, LINK = 1, 2, 4
LRESULT = ctypes.c_long                                          # HRESULT
_THUNK = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)        # importable on other systems, for the tests
_QI = _THUNK(LRESULT, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
_REF = _THUNK(ctypes.c_ulong, ctypes.c_void_p)
_CONTINUE = _THUNK(LRESULT, ctypes.c_void_p, wt.BOOL, wt.DWORD)
_FEEDBACK = _THUNK(LRESULT, ctypes.c_void_p, wt.DWORD)
IID_UNKNOWN = "{00000000-0000-0000-C000-000000000046}"
IID_DROPSOURCE = "{00000121-0000-0000-C000-000000000046}"
IID_SHELLFOLDER = "{000214E6-0000-0000-C000-000000000046}"
IID_DATAOBJECT = "{0000010E-0000-0000-C000-000000000046}"


def _method(thing, index: int, result, *args):
    """Method `index` of a COM object's table, callable with the object first."""
    table = ctypes.cast(thing, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return _THUNK(result, ctypes.c_void_p, *args)(table[index])


class _GUID(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]


class _VTable(ctypes.Structure):
    _fields_ = [("qi", _QI), ("add", _REF), ("release", _REF), ("go_on", _CONTINUE), ("feedback", _FEEDBACK)]


class _Object(ctypes.Structure):
    _fields_ = [("vtable", ctypes.POINTER(_VTable))]


def _guid(text: str) -> _GUID:
    import uuid
    return _GUID((ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le))


class _Source:
    """IDropSource: lets go once the target accepted the file on three looks in a row; else gives up in time."""

    def __init__(self, let_go: bool, seconds: float):
        self.effects: list[int] = []
        self.let_go, self.end = let_go, time.monotonic() + seconds
        self.table = _VTable(_QI(self._qi), _REF(lambda _: 2), _REF(lambda _: 1), _CONTINUE(self._go_on),
                             _FEEDBACK(self._feedback))
        self.object = _Object(ctypes.pointer(self.table))

    def _qi(self, this, iid, out):
        wanted = ctypes.string_at(iid, 16)
        if wanted in (bytes(_guid(IID_UNKNOWN).bytes), bytes(_guid(IID_DROPSOURCE).bytes)):
            out[0] = this
            return S_OK
        out[0] = None
        return E_NOINTERFACE

    def _go_on(self, _this, escape, _keys):
        if escape or time.monotonic() > self.end:
            return CANCEL
        last = self.effects[-3:]
        if len(last) == 3 and all(e & 7 for e in last):
            return DROP if self.let_go else CANCEL
        return S_OK

    def _feedback(self, _this, effect):
        self.effects.append(effect)
        return DEFAULT_CURSORS


def drop(path: str, x: int, y: int, let_go: bool = True, seconds: float = 2.0) -> dict:
    """{"accepted": did the window under (x, y) take this file, "dropped": was it let go there}. let_go=False only
    asks: the target sees the file pass over it and nothing is dropped. The mouse pointer is put back afterwards."""
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    out: dict = {}
    worker = threading.Thread(target=_run, args=(os.path.abspath(path), x, y, let_go, seconds, out), daemon=True)
    worker.start()                                               # its own thread: OLE needs an STA thread
    worker.join(seconds + 30)                                    # FL loads the file inside the drop
    if worker.is_alive():
        return {"accepted": True, "dropped": None, "error": "the target is still busy with the drop"}
    if "error" in out:
        raise OSError(out["error"])
    return out


def _run(path, x, y, let_go, seconds, out) -> None:
    try:
        out.update(_drag(path, x, y, let_go, seconds))
    except Exception as e:                                       # handed to the caller's thread
        out["error"] = f"{type(e).__name__}: {e}"


def _drag(path, x, y, let_go, seconds) -> dict:
    ole, shell, user = ctypes.OleDLL("ole32"), ctypes.OleDLL("shell32"), ctypes.WinDLL("user32")
    ole.OleInitialize(None)
    was = wt.POINT()
    user.GetCursorPos(ctypes.byref(was))
    pidl, folder, child, data = (ctypes.c_void_p() for _ in range(4))
    shell.SHBindToParent.argtypes = [ctypes.c_void_p] * 4
    iid, done = _guid(IID_DATAOBJECT), threading.Event()
    try:
        shell.SHParseDisplayName(ctypes.c_wchar_p(path), None, ctypes.byref(pidl), 0, None)
        shell.SHBindToParent(pidl, ctypes.byref(_guid(IID_SHELLFOLDER)), ctypes.byref(folder), ctypes.byref(child))
        code = _method(folder, 10, LRESULT, wt.HWND, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p)(folder, None, 1, ctypes.addressof(child), ctypes.addressof(iid), None,
                                        ctypes.addressof(data))               # IShellFolder::GetUIObjectOf
        if code < 0 or not data:
            raise OSError(f"Windows made no drag object for {path} (code {code & 0xFFFFFFFF:#x})")
        source, effect = _Source(let_go, seconds), wt.DWORD()
        user.SetCursorPos(x, y)

        def nudge() -> None:                                     # OLE looks again only when the mouse moves
            k = 0
            while not done.wait(0.03):
                k += 1
                user.mouse_event(1, 1 if k % 2 else -1, 0, 0, 0)

        threading.Thread(target=nudge, daemon=True).start()
        run = ctypes.WinDLL("ole32").DoDragDrop
        run.restype = LRESULT
        run.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p]
        code = run(data, ctypes.addressof(source.object), COPY | LINK, ctypes.addressof(effect))
        return {"accepted": any(e & 7 for e in source.effects), "dropped": code == DROP, "effect": effect.value,
                "code": code & 0xFFFFFFFF, "effects": source.effects[-5:]}
    finally:
        done.set()
        user.SetCursorPos(was.x, was.y)
        for thing in (data, folder):
            if thing:
                _method(thing, 2, ctypes.c_ulong)(thing)         # Release
        free = ctypes.WinDLL("ole32").CoTaskMemFree
        free.argtypes = [ctypes.c_void_p]
        free(pidl)                                               # None is fine; child points into pidl
        ole.OleUninitialize()
