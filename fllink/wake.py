"""Send the one MIDI message that wakes the script inside FL."""
from __future__ import annotations

import os
import sys

STATUS, CC = 0xBF, 119


def _pick(names: list[str]) -> str:
    wanted = os.environ.get("FLLINK_MIDI_PORT", "FLLink")
    for name in names:
        if wanted.lower() in name.lower():
            return name
    raise RuntimeError(f"Kein MIDI-Port '{wanted}' gefunden. Vorhanden: {names or 'keine'}. "
                       "Windows: in loopMIDI einen Port 'FLLink' anlegen. "
                       "Mac: im Audio-MIDI-Setup den IAC-Treiber aktivieren und einen Port 'FLLink' anlegen.")


class _WinPort:
    def __init__(self):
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
        self.name = _pick(names)
        self.handle = ctypes.c_void_p()
        code = self.mm.midiOutOpen(ctypes.byref(self.handle), names.index(self.name), None, None, 0)
        if code:
            raise RuntimeError(f"MIDI-Port '{self.name}' lässt sich nicht öffnen (winmm-Code {code}).")

    def __call__(self):
        self.mm.midiOutShortMsg(self.handle, STATUS | CC << 8 | 127 << 16)


class _MidoPort:
    def __init__(self):
        import mido
        self.mido = mido
        self.name = _pick(mido.get_output_names())
        self.port = mido.open_output(self.name)

    def __call__(self):
        self.port.send(self.mido.Message("control_change", channel=15, control=CC, value=127))


def sandboxed() -> bool:
    """Inside a sandbox without MIDI (Codex sets CODEX_SANDBOX), or when the user says another process wakes FL.
    Opening CoreMIDI there aborts the whole process, so it must not even be tried."""
    return bool(os.environ.get("CODEX_SANDBOX")) or os.environ.get("FLLINK_WAKE") == "waker"


def open_port():
    if sandboxed():
        return lambda: None                     # `fllink waker` outside the sandbox sends the wake-up
    return _WinPort() if sys.platform == "win32" else _MidoPort()


def waker(folder, interval: float = 0.02, repeat: float = 0.25) -> None:
    """Run outside any sandbox: wake FL whenever command.json holds an id that response.json has not answered yet.
    Lets sandboxed agents (Codex, ChatGPT desktop) drive FL with file access only."""
    import json
    import time
    from pathlib import Path
    folder, wake, last = Path(folder), (_WinPort() if sys.platform == "win32" else _MidoPort()), 0.0

    def read(name):
        try:
            return json.loads((folder / name).read_text(encoding="utf-8")).get("id")
        except (OSError, ValueError, AttributeError):
            return None

    print(f"FLLink waker: watching {folder}", flush=True)
    while True:
        asked = read("command.json")
        if asked and asked != read("response.json") and time.monotonic() - last >= repeat:
            wake()
            last = time.monotonic()
        time.sleep(interval)
