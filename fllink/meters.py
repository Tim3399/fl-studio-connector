"""FL's own mixer meters, read for every track while a section plays.

These are FL's DISPLAY values, not sample peaks: on Windows (FL 26.1) they read 4 to 11 dB above the true peak of the
same track recorded by FLLink Tap, more for quieter tracks. Hence the keys meter_peak_db and meter_typical_db.
Use them to see which tracks play and when, and the recordings for levels, until the scale is calibrated.

The scripting interface offers peak levels only. Loudness, spectrum and stereo image are computed
from the recording in audio.py.
"""
from __future__ import annotations

import math
import statistics
import threading

from .bridge import FLError

INTERVAL = 0.15            # one request per sweep; polling much faster can stall FL
FLOOR = 1e-3               # -60 dBFS: below this a track counts as silent


def _db(x: float) -> float:
    return round(20 * math.log10(max(x, 1e-5)), 1)


class MeterWatch:
    """with MeterWatch(...) as m: play; m.result() afterwards."""

    def __init__(self, bridge, tracks: dict[int, str], ticks_per_bar: float, start: int = 0, end: int | None = None):
        """start/end: song positions in ticks of the range; sweeps outside (preroll, tail) are left out."""
        self.bridge, self.tracks, self.ppb, self.lo, self.hi = bridge, tracks, ticks_per_bar, start, end
        self.sweeps: list = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.ident:
            self._thread.join()

    def _run(self) -> None:
        while not self._stop.wait(INTERVAL):
            try:
                self.sweeps.append(self.bridge.call("link.peaks", list(self.tracks), timeout=2))
            except FLError:
                return                         # meters are a bonus: never spoil a recording

    def result(self) -> dict:
        """Per track: highest and typical (median) meter reading in dB while it sounds, share of time it sounds,
        left minus right in dB, and the bar of the highest peak."""
        out = {}
        for n, (index, name) in enumerate(self.tracks.items()):
            rows = [(pos, *levels[n]) for pos, levels in self.sweeps
                    if pos >= self.lo and (self.hi is None or pos < self.hi)]
            if not rows:
                continue
            loud = [(max(left, right), pos) for pos, left, right in rows if max(left, right) > FLOOR]
            if not loud:
                continue
            top, where = max(loud)
            left, right = (statistics.fmean(r[c] for r in rows) for c in (1, 2))
            out[name if list(self.tracks.values()).count(name) == 1 else f"{name} ({index})"] = {
                "meter_peak_db": _db(top), "meter_typical_db": _db(statistics.median(v for v, _ in loud)),
                "active": round(len(loud) / len(rows), 2), "left_minus_right_db": round(_db(left) - _db(right), 1),
                "loudest_bar": int(where // self.ppb) + 1}
        return out
