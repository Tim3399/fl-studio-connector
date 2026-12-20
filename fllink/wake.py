"""Send the one MIDI message that wakes the script inside FL."""
from __future__ import annotations

import os

from .platforms import current as platform

STATUS, CC = 0xBF, 119


def wanted() -> str:
    return os.environ.get("FLLINK_MIDI_PORT", "FLLink")


def _pick(names: list[str]) -> str | None:
    """The existing port to use, or None: then the platform creates its own port of that name."""
    for name in names:
        if wanted().lower() in name.lower():
            return name
    return None


class _Port:
    """Calling it sends the wake-up message through this system's MIDI port. When no port named FLLink exists (loopMIDI
    not running after a restart, no IAC port), FLLink creates it itself and keeps it while this process runs:
    `fllink connect` and the MCP server do so at their start, so the user never has to."""

    def __init__(self):
        self.port = platform.MidiPort(_pick, wanted())
        self.name = self.port.name
        self.created = getattr(self.port, "created", False)

    def __call__(self):
        self.port.send(STATUS, CC, 127)


def sandboxed() -> bool:
    """Inside the sandbox of Codex or the ChatGPT desktop app (they set CODEX_SANDBOX). There is no MIDI there, and on
    macOS even trying to open CoreMIDI aborts the process, so commands go to `fllink connect` instead."""
    return bool(os.environ.get("CODEX_SANDBOX"))


def open_port():
    if sandboxed():
        raise RuntimeError("There is no MIDI in this sandbox. FLLink commands run through `fllink connect` here.")
    return _Port()
