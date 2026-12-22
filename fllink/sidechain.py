"""Sidechain ducking (the bass ducks under the kick), set up and checked by measurement.

FLLink routes the source track into the target with level 0 (a sidechain link that adds no sound) and sets up
Fruity Limiter's compressor on the target. FL's script API cannot pick the limiter's SIDECHAIN input [no such
parameter in its list, unverified live], so FLLink Tap asks the user to pick it and click "Done". FLLink then records
both tracks and measures how far the target drops right after each hit of the source; too little ducking is
reported, never assumed. [Live untested.]
"""
from __future__ import annotations

import numpy as np

from .bridge import FLError

WINDOW = 0.03                                    # seconds per level reading


def _levels(x: np.ndarray, rate: int) -> np.ndarray:
    mono = np.abs(x).mean(axis=1) if x.ndim == 2 else np.abs(x)
    n = max(1, int(WINDOW * rate))
    cut = len(mono) // n * n
    rms = np.sqrt((mono[:cut].reshape(-1, n) ** 2).mean(axis=1))
    return 20 * np.log10(np.maximum(rms, 1e-9))


def onsets(source: np.ndarray, rate: int, rise_db: float = 9.0, floor_db: float = -30.0) -> list[int]:
    """Indices (in WINDOW steps) where the source jumps by `rise_db` within one step and is louder than `floor_db`
    below its peak: its hits. At least 0.12 s apart."""
    lv = _levels(source, rate)
    if not len(lv):
        return []
    top = lv.max()
    out: list[int] = []
    for i in range(1, len(lv)):
        if lv[i] - lv[i - 1] >= rise_db and lv[i] > top + floor_db and (not out or i - out[-1] >= 4):
            out.append(i)
    return out


def ducking_db(source: np.ndarray, target: np.ndarray, rate: int) -> dict:
    """How far the target drops after each hit of the source: median over hits of (level 60-150 ms before the hit)
    minus (lowest level in the 150 ms after it). {"hits", "ducking_db"}; ducking_db is None without hits."""
    hits = onsets(source, rate)
    lv = _levels(target, rate)
    drops = []
    for i in hits:
        before, after = lv[max(0, i - 5): max(0, i - 2)], lv[i: i + 5]
        if len(before) and len(after):
            drops.append(float(np.median(before) - after.min()))
    return {"hits": len(hits), "ducking_db": round(float(np.median(drops)), 1) if drops else None}


def sidechain(fl, source, target, bars=(1, 5), threshold: float = -24, ratio: float = 4, attack: float = 1,
              release: float = 120, min_db: float = 1.5, timeout: float | None = None) -> dict:
    """`target` ducks under `source` ("Kick", "Bass"). Returns {"source", "target", "slot", "ducking_db", "hits",
    "ok"}; FLError if the measured ducking stays below `min_db` after asking the user twice."""
    from . import tap
    s, t = fl.track(source), fl.track(target)
    if s.index == t.index:
        raise ValueError("source and target are the same track")
    b = fl.bridge
    if not b.call("mixer.getRouteSendActive", s.index, t.index):
        level = None
        try:
            s.send(t.index, 0.0)                                   # a sidechain link adds no sound
            level = b.call("mixer.getRouteToLevel", s.index, t.index)
        finally:
            if level is None or level > 1e-3:                      # FL opens a route at 0 dB: the kick would double
                b.batch([("mixer.setRouteTo", [s.index, t.index, False, False]), ("mixer.afterRoutingChanged", [])])
        if level > 1e-3:
            raise FLError(f"FL keeps the new route {s.name!r} -> {t.name!r} at level {level:g} instead of 0, so FLLink "
                          "removed it. Nothing else was changed.")
    lim = t.limiter(comp_threshold=threshold, comp_ratio=ratio, comp_attack=attack, comp_release=release)
    names = [n for n in lim.names() if "side" in n.lower()]
    result = {"source": s.name, "target": t.name, "slot": lim.slot, "sidechain_params": names}
    for attempt in (1, 2):
        b.call("mixer.focusEditor", t.index, lim.slot)
        hint = "" if attempt == 1 else f" FLLink measured only {result['ducking_db']} dB of ducking: check it."
        tap.ask_until(fl, f"In Fruity Limiter on mixer track {t.index} ('{t.name}', slot {lim.slot + 1}), set "
                          f"SIDECHAIN (bottom left) to the input from '{s.name}' (FLLink routed it there), then click "
                          f"Done.{hint}", lambda: None, timeout or fl.ask_timeout, every=0.5,
                      what=f"choosing the sidechain input of {t.name!r}", confirm="Done")
        result.update(measure(fl, s, t, bars))
        result["ok"] = result["ducking_db"] is not None and result["ducking_db"] >= min_db
        if result["ok"]:
            return result
        if result["hits"] == 0:
            raise FLError(f"{s.name!r} plays no hits in bars {bars[0]:g}-{bars[1]:g}, so FLLink cannot check the "
                          "ducking. Run fl.sidechain again with bars= where it plays. The route and the limiter stay.")
    raise FLError(f"{t.name!r} ducks only {result['ducking_db']} dB under {s.name!r} (want at least {min_db:g} dB). "
                  "Check the limiter's SIDECHAIN input and its COMP threshold; the route and the limiter stay.")


def measure(fl, s, t, bars) -> dict:
    """Record both tracks in `bars` and measure the ducking."""
    import soundfile as sf
    clips = fl.multitrack(bars, tracks=[s.index, t.index], hear=False).stems
    found = [clips.get(f"{x.name} ({x.index})") or clips.get(x.name) for x in (s, t)]      # names may occur twice
    if None in found:
        return {"hits": 0, "ducking_db": None}
    a, rate = sf.read(str(found[0].path), always_2d=True)
    c, _ = sf.read(str(found[1].path), always_2d=True)
    return ducking_db(a, c, rate)
