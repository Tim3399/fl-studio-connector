"""Which way a recording is made. Decided here from numbers, never by the model (HANDOFF rule 14).

live     FL plays the range and FLLink Tap records it: no click, takes as long as the range.
offline  FL renders with its own export (the user presses Ctrl+R and Start), FLLink Tap records the render:
         faster than real time, one click.
"""
from __future__ import annotations

LIVE_SECONDS = 16.0                  # up to here live is quicker than any click (Tim)
MAX_WAIT = 30.0                      # how long the automatic way waits for the user before it records live


def choose(seconds: float, offline: bool | None, tap: bool, solo: bool = False, stems: bool = False) -> tuple[str, str]:
    """("live" or "offline", why). offline=True/False is an explicit choice and always wins."""
    if offline is not None:
        return ("offline" if offline else "live"), f"offline={offline} was asked for"
    if stems or solo:
        return "live", "soloed tracks need one pass each, and every offline render needs a click"
    if seconds <= LIVE_SECONDS:
        return "live", f"{seconds:.0f} s is within the {LIVE_SECONDS:g} s recorded live"
    if not tap:
        return "live", "only FLLink Tap can record an offline render"
    return "offline", f"{seconds:.0f} s is longer than the {LIVE_SECONDS:g} s recorded live"


def patience(seconds: float) -> float:
    """How long to wait for the click: never longer than the live recording itself would take."""
    return min(MAX_WAIT, seconds)
