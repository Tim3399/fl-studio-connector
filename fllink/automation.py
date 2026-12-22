"""Automation curves without an API for automation points. EXPERIMENTAL until a feasibility test in FL has run.

FL's script API cannot write automation points, and FLLink keeps recording into the project out of the script's
reach (transport.record and general.processRECEvent stay blocked). So the user arms FL's recording through an
FLLink Tap card, FLLink plays the bars and moves the control along the curve in real time, and FL records the
movement like a hand on a knob. Afterwards FLLink asks the user to disarm, then checks the result: it puts the song
position at each point, reads the control there and compares. A mismatch is reported with what FL plays.

Unknown until tested in FL: whether FL records a script's parameter changes (setParamValue) as automation at all,
whether it makes an automation clip or pattern events (both play back, the readback checks either), and whether
the control follows the recording when the song position moves while stopped.
"""
from __future__ import annotations

import itertools
import time

from .bridge import FLError


def curve(points: dict, bar: float) -> float:
    """Linear between the points {bar: value}, held before the first and after the last."""
    xs = sorted(points)
    if bar <= xs[0]:
        return points[xs[0]]
    for a, b in itertools.pairwise(xs):
        if bar <= b:
            return points[a] + (points[b] - points[a]) * (bar - a) / (b - a)
    return points[xs[-1]]


def _raw_points(fx, name: str, points: dict) -> dict[float, float]:
    """Text values ("2 kHz") become the raw value FL shows them at; the control is put back afterwards."""
    i = fx._index(name)
    if all(isinstance(v, (int, float)) for v in points.values()):
        if not all(0 <= v <= 1 for v in points.values()):
            raise ValueError("Raw values are 0..1; real units as text, e.g. {17: '200 Hz', 25: '8 kHz'}")
        return {float(k): float(v) for k, v in points.items()}
    start = fx._read(i)["value"]
    try:
        return {float(k): (float(v) if not isinstance(v, str) else fx.set(name, v)["value"]) for k, v in points.items()}
    finally:
        fx._write(i, start)


def param_at(fl, fx, name: str, bar: float) -> float:
    """The control's raw value where the song position is `bar` (stopped), position put back afterwards."""
    b = fl.bridge
    was = b.call("transport.getSongPos", 2)
    try:
        b.call("transport.setSongPos", fl._ticks(bar), 2)
        time.sleep(fl.tempo_wait)
        return fx._read(fx._index(name))["value"]
    finally:
        b.call("transport.setSongPos", was, 2)


def record(fl, fx, name: str, points: dict, rate: float = 25, tolerance: float = 0.03,
           timeout: float | None = None) -> dict:
    """Record a curve for control `name` of an effect (fl.track("Bass").fx[0]) or instrument (ch.instrument()):
    points={17: 0.2, 25: 0.9} or {17: "200 Hz", 25: "8 kHz"}. {"points", "read_back", "ok"}."""
    from . import tap
    if len(points) < 2:
        raise ValueError("At least two points {bar: value}")
    b = fl.bridge
    if b.call("transport.isPlaying"):
        raise FLError("FL is playing. Stop it first (fl.stop()).")
    want = _raw_points(fx, name, points)
    i = fx._index(name)
    first, last = min(want), max(want)
    resting = fx._read(i)["value"]
    tap.ask_until(fl, f"Arm recording in FL for '{name}' of {fx.plugin}: click FL's Record button and choose "
                      "'Automation' (not audio, not notes). Do not press Play: FLLink plays bars "
                      f"{first:g} to {last:g} itself and moves the control.",
                  lambda: b.call("transport.isRecording"), timeout or fl.ask_timeout, every=0.5,
                  what="arming automation recording")
    ppb = fl.info()["ppb"]
    try:
        fx._write(i, want[first])
        fl.play(first)
        end = time.monotonic() + (last - first + 2) * fl.info()["ppb"] / fl.info()["ppq"] * 60 / fl.info()["tempo"]
        sent = None
        while time.monotonic() < end:
            bar = b.call("transport.getSongPos", 2) / ppb + 1
            if bar >= last:
                break
            v = round(curve(want, bar), 4)
            if v != sent:
                b.call("plugins.setParamValue", v, i, fx.track.index, fx.slot, 0, fx.slot == -1)
                sent = v
            time.sleep(1 / rate)
        fx._write(i, want[last])
        time.sleep(0.1)
    finally:
        b.call("transport.stop")
    tap.ask_until(fl, "Switch FL's recording off: click the Record button once more.",
                  lambda: not b.call("transport.isRecording"), timeout or fl.ask_timeout, every=0.5,
                  what="switching recording off")
    fx._write(i, resting)                                  # what FL plays now comes from the recording only
    got = {bar: round(param_at(fl, fx, name, bar), 4) for bar in sorted(want)}
    off = {bar: v for bar, v in got.items() if abs(v - want[bar]) > tolerance}
    out = {"points": want, "read_back": got, "ok": not off, "experimental": True}
    if off:
        out["note"] = ("FL does not play the curve at bars " + ", ".join(f"{k:g}" for k in off) + ". FL may not "
                       "record a script's changes, or the control does not follow the song position while stopped. "
                       "FL's undo (Ctrl+Z) removes the recording.")
    return out
