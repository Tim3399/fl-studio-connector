"""How much an effect (Maximus, a compressor, a limiter) changes the level, when, and in which band.

FL's script API reports no gain reduction of any plug-in (none in FL-Studio-API-Stubs 37), so FLLink measures it from
the sound: it records the same bars with the effect and without it, lines both passes up and compares short windows
per band.

What the numbers mean:
- change_db: everything the effect does to the band's level: compression, gain, saturation.
- reduction_db: how far the band sits below its resting change, the level change where the effect acts least (95th
  percentile). Output gain drops out. An effect that never lets go reduces more than this shows, so read it as
  "at least".
- With off={parameter: value} the second pass keeps the effect and only switches those parameters, e.g. Maximus' COMP
  OFF of each band, which leaves gain and saturation on (FL manual). The change is then the compression itself and the
  resting change counts as 0. off="compression" finds Maximus' switches by the names FL gives them (fx/maximus.py).

Effects behind the measured one would react to its output (a limiter after Maximus evens the difference out), so they
are at mix 0 in both passes and set back afterwards. [Live untested.]
"""
from __future__ import annotations

import csv
import json
import time
from contextlib import contextmanager
from itertools import pairwise
from pathlib import Path

import numpy as np
from scipy.signal import butter, correlate, sosfiltfilt

from . import putback
from .bridge import FLError

CROSSOVERS = (200.0, 4000.0)                                   # FLLink's own; used when the plug-in's are unknown
WINDOW = 0.05                                                  # seconds per row
FLOOR = -60.0                                                  # quieter windows say nothing about the effect
CHUNK = 30.0                                                   # seconds filtered at once: a whole song is large
MATCH = 0.5                                                    # below this correlation the passes differ too much


def split(bands=None) -> dict[str, tuple[float, float]]:
    """Bands as {"name": (low Hz, high Hz)}. (120, 5000) are crossovers: low, mid and high; one or more than two
    crossovers give bands named by their range. "total" (20 Hz-20 kHz) always comes along."""
    if isinstance(bands, dict):
        found = {str(k): (float(lo), float(hi)) for k, (lo, hi) in bands.items()}
    else:
        edges = [20.0, *(float(b) for b in (CROSSOVERS if bands is None else bands)), 20000.0]
        names = ["low", "mid", "high"] if len(edges) == 4 else [f"{a:g}-{b:g}Hz" for a, b in pairwise(edges)]
        found = dict(zip(names, pairwise(edges)))
    if not found or any(not 20 <= lo < hi <= 20000 for lo, hi in found.values()):
        raise ValueError("Bands lie between 20 and 20000 Hz, each from low to high; crossovers in rising order.")
    return {**found, "total": (20.0, 20000.0)}


def _filter(rate: int, lo: float, hi: float) -> np.ndarray | None:
    parts = []
    if lo > 20:
        parts.append(butter(4, lo, "high", fs=rate, output="sos"))
    if hi < 20000:
        parts.append(butter(4, hi, "low", fs=rate, output="sos"))
    return np.vstack(parts) if parts else None


def _levels(x: np.ndarray, rate: int, lo: float, hi: float) -> np.ndarray:
    """Level of the band in dBFS per WINDOW. Left and right are added as power, so side signals count too."""
    x = x[:, None] if x.ndim == 1 else x
    n = int(WINDOW * rate)
    total, step, pad = len(x) // n * n, int(CHUNK / WINDOW) * n, rate // 2
    sos, out = _filter(rate, lo, hi), []
    for i in range(0, total, step):
        lead, end = min(i, pad), min(i + step, total)
        y = x[i - lead: end + pad]
        if sos is not None:
            y = sosfiltfilt(sos, y, axis=0)
        out.append((y[lead: lead + end - i] ** 2).mean(axis=1).reshape(-1, n).mean(axis=1))
    power = np.concatenate(out) if out else np.zeros(0)
    return 10 * np.log10(np.maximum(power, 1e-18))


def align(dry: np.ndarray, wet: np.ndarray, rate: int, most: float = 0.1) -> tuple[np.ndarray, np.ndarray, float]:
    """Cut both passes to the same start; they may lie up to `most` seconds apart (the plug-in's look-ahead).
    Also returns the correlation of the two: near 1 the same music, near 0 two different performances."""
    a, b = (x if x.ndim == 1 else x.mean(axis=1) for x in (dry, wet))
    n = min(len(a), len(b))
    size = min(n, 10 * rate)
    loud = max(range(0, n - size + 1, rate), key=lambda i: float((a[i: i + size] ** 2).sum()))
    a, b = a[loud: loud + size], b[loud: loud + size]
    lag = min(int(most * rate), size - 1)
    c = correlate(a, b, "full", "fft")[size - 1 - lag: size + lag]     # index lag: no shift; above: wet runs early
    near = np.flatnonzero(c >= 0.98 * c.max()) if c.max() > 0 else np.array([lag])
    shift = int(near[np.argmin(abs(near - lag))]) - lag            # a steady tone fits at many shifts: the smallest
    norm = float(np.sqrt((a ** 2).sum() * (b ** 2).sum()))
    match = float(c.max()) / norm if norm > 0 else 0.0
    dry, wet = (dry[shift:], wet) if shift >= 0 else (dry, wet[-shift:])
    m = min(len(dry), len(wet))
    return dry[:m], wet[:m], match


def _round(v) -> float | None:
    return None if np.isnan(v) else round(float(v), 2) + 0.0


def timeline(dry: np.ndarray, wet: np.ndarray, rate: int, bands=None, start_bar: float = 1,
             seconds_per_bar: float = 2.0, resting: bool = True) -> dict:
    """Compare two passes. "rows": one per 50 ms with time, bar and per band level_db (without the effect), change_db
    and reduction_db; "summary" per band; "per_bar"; "moments": the strongest reductions of each band.
    resting=False takes the change as it is, for passes that differ only in the compression."""
    bands = split(bands)
    dry, wet, match = align(dry, wet, rate)
    count = len(dry) // int(WINDOW * rate)
    times = np.arange(count) * WINDOW
    at = start_bar + times / seconds_per_bar
    rows = [{"time": round(float(t), 3), "bar": round(float(b), 3)} for t, b in zip(times, at)]
    bar_no = np.floor(at + 1e-6).astype(int)
    per_bar = [{"bar": int(n)} for n in dict.fromkeys(bar_no.tolist())]
    summary, moments = {}, {}
    for name, (lo, hi) in bands.items():
        level, after = _levels(dry, rate, lo, hi), _levels(wet, rate, lo, hi)
        change = np.where(level > FLOOR, after - level, np.nan)
        heard = ~np.isnan(change)
        rest = float(np.percentile(change[heard], 95)) if resting and heard.any() else 0.0
        cut = np.where(heard, np.minimum(change - rest, 0), np.nan)
        for row, lv, c, r in zip(rows, level, change, cut):
            row[f"{name}_level_db"], row[f"{name}_change_db"], row[f"{name}_reduction_db"] = (
                round(float(lv), 1), _round(c), _round(r))
        for row in per_bar:
            part = cut[(bar_no == row["bar"]) & heard]
            row[f"{name}_mean_db"] = _round(part.mean()) if len(part) else None
            row[f"{name}_max_db"] = _round(part.min()) if len(part) else None
        found: list[int] = []
        for i in np.argsort(np.where(heard, cut, 0)):              # strongest first, at least half a second apart
            if len(found) == 5 or not heard[i] or cut[i] > -0.5:
                break
            if all(abs(i - j) * WINDOW >= 0.5 for j in found):
                found.append(int(i))
        moments[name] = [{"bar": rows[i]["bar"], "reduction_db": _round(cut[i])} for i in found]
        got = cut[heard]
        summary[name] = {
            "hz": [lo, hi], "resting_change_db": round(rest, 2) if resting else None,
            "mean_change_db": _round(change[heard].mean()) if len(got) else None,
            "mean_reduction_db": _round(got.mean()) if len(got) else None,
            "max_reduction_db": _round(got.min()) if len(got) else None,
            "max_at_bar": rows[int(np.nanargmin(cut))]["bar"] if len(got) else None,
            "time_reduced_over_1db": round(float((got < -1).mean()), 3) if len(got) else None}
    return {"summary": summary, "moments": moments, "per_bar": per_bar, "rows": rows, "match": round(match, 2)}


COLORS = {"low": "#ff453a", "mid": "#ff9f0a", "high": "#ffd60a", "total": "#30d158"}      # Maximus' own band colours
OTHERS = ("#64d2ff", "#bf5af2", "#ff375f", "#ac8e68")


def picture(result: dict, title: str = "") -> str:
    """The timeline as SVG: one lane per band, reduction downwards from 0 dB, bars along the bottom."""
    from xml.sax.saxutils import escape
    rows, names = result["rows"], list(result["summary"])
    left, width, lane, gap, top = 110, 1200, 110, 18, 56
    first = rows[0]["bar"] if rows else 1
    last = rows[-1]["bar"] + (rows[1]["bar"] - rows[0]["bar"] if len(rows) > 1 else 1) if rows else 2
    deepest = min([s["max_reduction_db"] or 0 for s in result["summary"].values()], default=0)
    scale = next((s for s in (3, 6, 12, 24, 48) if -deepest <= s), 96)
    height = top + len(names) * (lane + gap) + 34

    def x(bar):
        return left + (bar - first) / (last - first) * width
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {left + width + 30} {height}" '
           'font-family="system-ui, sans-serif" font-size="13" fill="#ebebf5">',
           '<rect width="100%" height="100%" fill="#1c1c1e"/>',
           f'<text x="{left}" y="30" font-size="17" font-weight="600">{escape(title)}</text>']
    bars = range(int(np.ceil(first - 1e-6)), int(np.floor(last + 1e-6)) + 1)
    every = next(s for s in (1, 2, 4, 8, 16, 32, 64, 128, 256, 512) if len(bars) / s <= 24)
    bottom, grid = height - 34, []
    for n in bars:
        if (n - bars[0]) % every == 0:
            out.append(f'<text x="{x(n):.1f}" y="{bottom + 4}" text-anchor="middle">{n}</text>')
            grid.append(f'<line x1="{x(n):.1f}" x2="{x(n):.1f}" y1="{top}" y2="{bottom - gap}" stroke="#48484a"/>')
    out.append(f'<text x="{left - 12}" y="{bottom + 4}" text-anchor="end">Bar</text>')
    step = max(1, int(np.ceil(len(rows) / width)))                 # long songs: the deepest window per pixel
    other = 0
    out += [f'<rect x="{left}" y="{top + k * (lane + gap)}" width="{width}" height="{lane}" fill="#2c2c2e"/>'
            for k in range(len(names))] + grid
    for k, name in enumerate(names):
        y0, color = top + k * (lane + gap), COLORS.get(name)
        if color is None:
            color, other = OTHERS[other % len(OTHERS)], other + 1
        s = result["summary"][name]
        points = [f"{left},{y0}"]
        for i in range(0, len(rows), step):
            part = rows[i: i + step]
            deep = min(r[f"{name}_reduction_db"] or 0 for r in part)
            y = y0 - deep / scale * lane
            end = part[-1]["bar"] + (last - rows[-1]["bar"])
            points += [f"{x(part[0]['bar']):.1f},{y:.1f}", f"{x(end):.1f},{y:.1f}"]
        points.append(f"{left + width},{y0}")
        most = s["max_reduction_db"]
        out += [f'<polygon points="{" ".join(points)}" fill="{color}" fill-opacity="0.75"/>',
                f'<text x="{left - 12}" y="{y0 + 40}" text-anchor="end" font-weight="600">{escape(name)}</text>',
                f'<text x="{left - 12}" y="{y0 + 58}" text-anchor="end" font-size="11">'
                f'{"silent" if most is None else f"max {most:.1f} dB"}</text>',
                f'<text x="{left - 12}" y="{y0 + 10}" text-anchor="end" font-size="11">0 dB</text>',
                f'<text x="{left - 12}" y="{y0 + lane}" text-anchor="end" font-size="11">-{scale} dB</text>']
    return "\n".join([*out, "</svg>"])


def save(result: dict, path: str | Path, title: str = "") -> dict:
    """The timeline as CSV (one row per 50 ms), as a picture (SVG) and the rest as JSON next to it."""
    path = Path(path).expanduser()
    if path.suffix.lower() in (".csv", ".json", ".svg"):
        path = path.with_suffix("")
    csv_, json_, svg = (path.with_name(path.name + end) for end in (".csv", ".json", ".svg"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with csv_.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(result["rows"][0]) if result["rows"] else ["time", "bar"])
        w.writeheader()
        w.writerows(result["rows"])
    json_.write_text(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=1, ensure_ascii=False),
                     encoding="utf-8")
    svg.write_text(picture(result, title), encoding="utf-8")
    return {"csv": str(csv_), "json": str(json_), "svg": str(svg)}


def _find(t, slot: int | None):
    """The effect to measure: the slot, else the track's only Maximus."""
    from .tap import TAPS
    rack = [e for e in t.fx if e.plugin not in TAPS]
    hits = [e for e in rack if (e.plugin.lower() == "maximus" if slot is None else e.slot == slot)]
    if len(hits) != 1:
        what = f"{len(hits)} times Maximus" if slot is None else f"no effect in slot {slot}"
        raise ValueError(f"{t.name!r} has {what}. Pass slot=, counted from 0: {[(e.slot, e.plugin) for e in rack]}")
    return hits[0]


def behind(rows: list[dict], track: int, slot: int) -> list[tuple[int, int, float]]:
    """(track, slot, mix) of every active effect the sound passes after this slot: later slots of the track, then the
    tracks it is routed to, up to the master. Routes with level 0 (sidechain links) carry no sound."""
    from .tap import TAPS
    by, seen, todo = {r["index"]: r for r in rows}, {track}, [track]
    while todo:
        for d, level in by.get(todo.pop(), {}).get("sends", []):
            if d not in seen and level != 0:
                seen.add(d)
                todo.append(d)
    if track != 0:
        seen.add(0)
    return [(n, f["slot"], float(f["mix"])) for n in sorted(seen) for f in by.get(n, {}).get("fx", [])
            if f["plugin"] not in TAPS and (f.get("mix") or 0) > 0 and (n != track or f["slot"] > slot)]


@contextmanager
def _mixes(fl, was: list[tuple[int, int, float]]):
    """These slots at mix 0, then back to what they were: only in the same project, on the same effects, checked."""
    if not was:
        yield
        return
    guard, before = putback.Guard(fl), putback.racks(fl, [t for t, _, _ in was])
    try:
        fl.bridge.batch([("mixer.setPluginMixLevel", [t, s, 0.0]) for t, s, _ in was])
        yield
    finally:
        putback.put_mixes_back(fl, guard, was, before)


@contextmanager
def _switched(fx, off: dict):
    """The effect's parameters in `off` set, then back to their raw values."""
    was, guard = {n: fx._raw(fx._index(n)) for n in off}, putback.Guard(fx.fl)
    try:
        for n, v in off.items():
            fx.set(n, v)
        yield
    finally:
        failed = []
        guard.run(guard.check, f"the parameters of {fx.plugin}")   # never into another project
        for n, v in was.items():                                   # one failure must not keep the others from it
            try:
                fx.set(n, v)
            except (FLError, ValueError) as e:
                failed.append(f"{n} = {v:g}: {e}")
        if failed:
            raise FLError(f"FL did not take these parameters of {fx.plugin} back: {failed}")


def measure(fl, track, slot: int | None = None, bars="full", bands=None, file=None, off: dict | str | None = None,
            preroll: float = 1) -> dict:
    """Record `bars` with the effect and without it, compare, write the files. See FL.dynamics."""
    from . import paths
    from .audio import RATE
    split(bands)                                                   # a wrong band must not cost two recordings
    t = fl.track(track)
    fx = _find(t, slot)
    mix = float(fl.bridge.call("mixer.getPluginMixLevel", t.index, fx.slot))
    if mix <= 0:
        raise ValueError(f"{fx.plugin} on {t.name!r} is at mix 0, so it does nothing. Set fx.mix(1) first.")
    if isinstance(off, str):
        if off != "compression" or not hasattr(fx, "compression_off"):
            raise ValueError('off is {"<parameter>": value}, or "compression" for a Maximus')
        off = fx.compression_off()
        if not off:
            raise ValueError("No band of this Maximus compresses (COMP OFF, muted or off). Nothing to measure.")
    source = "as passed" if bands is not None else "FLLink's default, not the plug-in's crossovers"
    if bands is None and hasattr(fx, "crossovers"):
        bands = fx.crossovers()
        if bands:
            source = "the plug-in's crossovers, read from FL"
    for n in off or {}:
        fx.get(n)                                                  # an unknown name fails before the recording too
    with fl._section(bars, preroll) as (record, _seconds, rows, i):
        others, solo = behind(rows, t.index, fx.slot), t.index or None
        with _mixes(fl, others):
            time.sleep(fl.pause)
            wet, _, found = record(solo)
            fl._check(wet)
            fx.check_place()                                       # the first pass took a while: still the same slot?
            with _switched(fx, off) if off else _mixes(fl, [(t.index, fx.slot, mix)]):
                time.sleep(fl.pause)                               # let tails of the first pass die away
                dry, _, _ = record(solo, found)
    fl._check(dry)
    first = 1 if bars == "full" else bars[0]
    per_bar = i["ppb"] / i["ppq"] * 60 / i["tempo"]
    result = timeline(dry, wet, RATE, bands, first, per_bar, resting=not off)
    where = "whole song" if bars == "full" else f"bars {bars[0]:g}-{bars[1]:g}"
    names = {r["index"]: {f["slot"]: f["plugin"] for f in r["fx"]} for r in rows}
    head = {"plugin": fx.plugin, "track": t.name, "slot": fx.slot, "bars": bars if bars == "full" else list(bars),
            "compared_with": {"parameters": off} if off else "mix 0",
            "bands": source,
            "bypassed_meanwhile": [f"{names[n][s]} (track {n}, slot {s})" for n, s, _ in others]}
    if result["match"] < MATCH:
        head["warning"] = (f"The two passes are not alike (correlation {result['match']}). The song may play differently "
                           "each time (random or free-running synths), or the effect shifts phase or distorts strongly. "
                           "Do not trust single moments.")
    path = file or paths.session_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-dynamics-{fx.plugin.replace(' ', '_')}"
    files = save({**head, **result}, path, f"{fx.plugin} on {t.name}, {where}: level reduction per band")
    answer = {**head, "summary": result["summary"], "moments": result["moments"], "match": result["match"]}
    if len(result["per_bar"]) <= 16:                               # longer ranges: in the JSON file
        answer["per_bar"] = result["per_bar"]
    return {**answer, "files": files}
