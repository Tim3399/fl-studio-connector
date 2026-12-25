"""Automation curves without an API for automation points. EXPERIMENTAL until a feasibility test in FL has run.

FL's script API cannot write automation points, and FLLink keeps recording into the project out of the script's
reach (transport.record and general.processRECEvent stay blocked). So the user arms FL's recording through an
FLLink Tap card, FLLink plays the bars and moves the control along the curve in real time, and FL records the
movement like a hand on a knob. Afterwards FLLink asks the user to disarm, then checks the result: it puts the song
position at each point, reads the control there and compares. A mismatch is reported with what FL plays.

FL records into the pattern that is selected meanwhile
(https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/recording_automation.htm), so the movement
must never meet one of the song's patterns: it would play wherever that one is used. FLLink makes a new, empty pattern
as long as the curve, has it placed at the curve's first bar on a track "Automation" and records into that one.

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
    start = fx._raw(i)
    try:
        return {float(k): (float(v) if not isinstance(v, str) else fx.set(name, v)["value"]) for k, v in points.items()}
    finally:
        fx._write(i, start)


def param_at(fl, fx, name: str, bar: float) -> float:
    """The control's raw value where the song position is `bar` (stopped), position put back afterwards."""
    with fl._stopped_at(bar):
        return fx._raw(fx._index(name))


def record(fl, fx, name: str, points: dict, rate: float = 25, tolerance: float = 0.03,
           timeout: float | None = None) -> dict:
    """Record a curve for control `name` of an effect (fl.track("Bass").fx[0]) or instrument (ch.instrument()):
    points={17: 0.2, 25: 0.9} or {17: "200 Hz", 25: "8 kHz"}. {"points", "read_back", "ok"}."""
    if len(points) < 2:
        raise ValueError("At least two points {bar: value}")
    b = fl.bridge
    if b.call("transport.isPlaying"):
        raise FLError("FL is playing. Stop it first (fl.stop()).")
    want = _raw_points(fx, name, points)
    i = fx._index(name)
    first, last = min(want), max(want)
    resting = fx._raw(i)
    here = b.call("patterns.patternNumber")
    try:
        home = _own_pattern(fl, name, first, last, timeout)
        return _record(fl, fx, name, i, want, resting, home, rate, tolerance, timeout or fl.ask_timeout)
    finally:
        b.call("patterns.jumpToPattern", here)


def _own_pattern(fl, name: str, first: float, last: float, timeout):
    """A new pattern for the curve only, on the playlist where the curve plays."""
    from .sections import place_pattern
    label = f"{name} {first:g}-{last:g}"
    taken = {n.lower() for _, n, _ in fl.bridge.call("link.project")["patterns"]}
    label = next(x for x in (label, *(f"{label} ({k})" for k in range(2, 1000))) if x.lower() not in taken)
    home = fl.pattern(label, create=True)
    got = home.length(last - first)
    if got["bars"] < last - first - 1e-6:
        raise FLError(f"FL's patterns hold at most {got['bars']:g} bars, the curve is {last - first:g} long. Record it in "
                      f"parts. Nothing was recorded; the empty pattern {label!r} is left.")
    place_pattern(fl, home.index, first, "Automation", timeout)
    return home


def _record(fl, fx, name: str, i: int, want: dict, resting: float, home, rate: float, tolerance: float,
            timeout: float) -> dict:
    from . import tap
    b, first, last = fl.bridge, min(want), max(want)
    tap.ask_until(fl, f"Arm recording in FL for '{name}' of {fx.plugin}: click FL's Record button and choose "
                      "'Automation' (not audio, not notes). Do not press Play: FLLink plays bars "
                      f"{first:g} to {last:g} itself and moves the control.",
                  lambda: b.call("transport.isRecording"), timeout, every=0.5,
                  what="arming automation recording")
    home._go()                                             # the user may have looked at another pattern meanwhile
    ppb = fl.info()["ppb"]
    done = False
    try:
        fx._write(i, want[first])
        fl.play(first)
        end = time.monotonic() + (last - first + 2) * fl.info()["ppb"] / fl.info()["ppq"] * 60 / fl.info()["tempo"]
        sent = None
        while time.monotonic() < end:
            pos, pattern = b.batch([("transport.getSongPos", [2]), ("patterns.patternNumber", [])])
            if pattern != home.index:
                raise FLError(f"FL switched to pattern {pattern} while recording. FLLink stopped: what was recorded since "
                              "may be in it; FL's undo (Ctrl+Z) removes it. Switch FL's recording off.")
            bar = pos / ppb + 1
            if bar >= last:
                break
            v = round(curve(want, bar), 4)
            if v != sent:
                b.call("plugins.setParamValue", v, i, fx.track.index, fx.slot, 0, fx.slot == -1)
                sent = v
            time.sleep(1 / rate)
        fx._write(i, want[last])
        time.sleep(0.1)
        done = True
    finally:
        b.call("transport.stop")
        if not done:
            fx._write(i, resting)
    tap.ask_until(fl, "Switch FL's recording off: click the Record button once more.",
                  lambda: not b.call("transport.isRecording"), timeout, every=0.5,
                  what="switching recording off")
    fx._write(i, resting)                                  # what FL plays now comes from the recording only
    got = {bar: round(param_at(fl, fx, name, bar), 4) for bar in sorted(want)}
    off = {bar: v for bar, v in got.items() if abs(v - want[bar]) > tolerance}
    out = {"points": want, "read_back": got, "ok": not off, "pattern": home.name, "experimental": True}
    if off:
        out["note"] = ("FL does not play the curve at bars " + ", ".join(f"{k:g}" for k in off) + ". FL may not "
                       "record a script's changes, or the control does not follow the song position while stopped. "
                       f"The recording is in the pattern {home.name!r} only: delete its clip to be rid of it.")
    return out
