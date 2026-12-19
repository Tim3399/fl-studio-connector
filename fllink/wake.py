"""Send the one MIDI message that wakes the script inside FL."""
from __future__ import annotations

import os

from .platforms import current as platform

STATUS, CC = 0xBF, 119


def _pick(names: list[str]) -> str:
    wanted = os.environ.get("FLLINK_MIDI_PORT", "FLLink")
    for name in names:
        if wanted.lower() in name.lower():
            return name
    raise RuntimeError(f"Kein MIDI-Port '{wanted}' gefunden. Vorhanden: {names or 'keine'}. "
                       "Windows: in loopMIDI einen Port 'FLLink' anlegen. "
                       "Mac: im Audio-MIDI-Setup den IAC-Treiber aktivieren und einen Port 'FLLink' anlegen.")


class _Port:
    """Calling it sends the wake-up message through this system's MIDI port."""

    def __init__(self):
        self.port = platform.MidiPort(_pick)
        self.name = self.port.name

    def __call__(self):
        self.port.send(STATUS, CC, 127)


def sandboxed() -> bool:
    """Inside the sandbox of Codex or the ChatGPT desktop app (they set CODEX_SANDBOX). There is no MIDI there, and on
    macOS even trying to open CoreMIDI aborts the process, so commands go to `fllink connect` instead."""
    return bool(os.environ.get("CODEX_SANDBOX"))


def open_port():
    if sandboxed():
        raise RuntimeError("In dieser Sandbox gibt es kein MIDI. FLLink-Befehle laufen hier über `fllink connect`.")
    return _Port()
