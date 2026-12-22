"""What an effect does to the level over time, per band: record the same bars with the effect on and with its mix
at 0, line both up and compare short windows. FL's script API reports no gain reduction of any plug-in (Maximus
included; none in FL-Studio-API-Stubs 37), so FLLink measures it from the sound.

The difference holds everything the effect changes: compression, its output gain and saturation. "reduction_db" is
the difference minus the effect's resting change (the 95th percentile, where it acts least), which is close to the
pure gain reduction a meter shows.
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfiltfilt

BANDS = {"low": (20, 200), "mid": (200, 4000), "high": (4000, 20000)}
WINDOW = 0.05                                                  # seconds per row
FLOOR = -60.0                                                  # quieter windows say nothing about the effect


def _band(x: np.ndarray, rate: int, lo: float, hi: float) -> np.ndarray:
    mono = x.mean(axis=1) if x.ndim == 2 else x
    if lo <= 20 and hi >= rate / 2 - 1:
        return mono
    if lo <= 20:
        sos = butter(4, hi, "low", fs=rate, output="sos")
    elif hi >= rate / 2 - 1:
        sos = butter(4, lo, "high", fs=rate, output="sos")
    else:
        sos = butter(4, [lo, min(hi, rate / 2 - 1)], "band", fs=rate, output="sos")
    return sosfiltfilt(sos, mono)


def _levels(y: np.ndarray, rate: int) -> np.ndarray:
    n = int(WINDOW * rate)
    k = len(y) // n
    rms = np.sqrt((y[: k * n].reshape(k, n) ** 2).mean(axis=1))
    return 20 * np.log10(np.maximum(rms, 1e-9))


def align(dry: np.ndarray, wet: np.ndarray, rate: int, most: float = 0.1) -> tuple[np.ndarray, np.ndarray]:
    """Cut both to the same start: the two passes may start a few milliseconds apart."""
    a, b = dry.mean(axis=1), wet.mean(axis=1)
    n = min(len(a), len(b), int(4 * rate))
    lag = int(most * rate)
    best, shift = -1.0, 0
    for s in range(-lag, lag + 1, max(1, rate // 4000)):
        x, y = (a[s:n], b[: n - s]) if s >= 0 else (a[: n + s], b[-s:n])
        c = float(np.dot(x, y))
        if c > best:
            best, shift = c, s
    dry, wet = (dry[shift:], wet) if shift >= 0 else (dry, wet[-shift:])
    m = min(len(dry), len(wet))
    return dry[:m], wet[:m]


def timeline(dry: np.ndarray, wet: np.ndarray, rate: int, bands: dict | None = None, start_bar: float = 1,
             seconds_per_bar: float | None = None) -> dict:
    """Rows of {"time", "bar", <band>_change_db, <band>_reduction_db} and a summary per band."""
    bands = bands or BANDS
    dry, wet = align(dry, wet, rate)
    rows: list[dict] = []
    summary = {}
    for name, (lo, hi) in bands.items():
        d, w = _levels(_band(dry, rate, lo, hi), rate), _levels(_band(wet, rate, lo, hi), rate)
        change = np.where(d > FLOOR, w - d, np.nan)
        valid = change[~np.isnan(change)]
        rest = float(np.percentile(valid, 95)) if len(valid) else 0.0
        reduction = np.minimum(change - rest, 0)
        for i, (c, r) in enumerate(zip(change, reduction)):
            if len(rows) <= i:
                t = i * WINDOW
                rows.append({"time": round(t, 3),
                             "bar": round(start_bar + t / seconds_per_bar, 3) if seconds_per_bar else None})
            rows[i][f"{name}_change_db"] = None if math.isnan(c) else round(float(c), 2)
            rows[i][f"{name}_reduction_db"] = None if math.isnan(r) else round(float(r), 2)
        red = reduction[~np.isnan(reduction)]
        worst = int(np.nanargmin(reduction)) if len(red) else None
        summary[name] = {
            "hz": [lo, hi], "resting_change_db": round(rest, 2),
            "mean_reduction_db": round(float(red.mean()), 2) if len(red) else None,
            "max_reduction_db": round(float(red.min()), 2) if len(red) else None,
            "max_at_bar": rows[worst]["bar"] if worst is not None else None,
            "time_reduced_over_1db": round(float((red < -1).mean()), 3) if len(red) else None}
    return {"summary": summary, "rows": rows}


def save(result: dict, path: Path) -> dict:
    """The timeline as CSV (one row per 50 ms) and the summary as JSON next to it."""
    path = Path(path).with_suffix(".csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(result["rows"][0]) if result["rows"] else ["time"])
        w.writeheader()
        w.writerows(result["rows"])
    path.with_suffix(".json").write_text(json.dumps(result["summary"], indent=1), encoding="utf-8")
    return {"csv": str(path), "json": str(path.with_suffix(".json"))}


def measure(fl, track, slot: int, bars: tuple[float, float], bands: dict | None = None, file=None) -> dict:
    """Record `bars` twice in real time: as it is, then with the slot's mix at 0 (put back afterwards).
    A track other than the master plays solo. {"summary", "files", "rows": count}."""
    import soundfile as sf

    from . import paths
    t = fl.track(track)
    fx = [e for e in t.fx if e.slot == slot]
    if not fx:
        raise ValueError(f"Slot {slot} of {t.name!r} is empty. t.fx lists the effects.")
    fx = fx[0]
    mix = fl.bridge.call("mixer.getPluginMixLevel", t.index, slot)
    solo = None if t.index == 0 else t.index
    wet_clip = fl.listen(bars, solo=solo, hear=False, label=f"{fx.plugin} on")
    try:
        fx.mix(0)
        dry_clip = fl.listen(bars, solo=solo, hear=False, label=f"{fx.plugin} off")
    finally:
        fl.bridge.call("mixer.setPluginMixLevel", t.index, slot, mix)
    wet, rate = sf.read(str(wet_clip.path), always_2d=True)
    dry, _ = sf.read(str(dry_clip.path), always_2d=True)
    i = fl.info()
    per_bar = i["ppb"] / i["ppq"] * 60 / i["tempo"]
    result = timeline(dry, wet, rate, bands, bars[0], per_bar)
    name = file or paths.session_dir() / f"dynamics_{fx.plugin.replace(' ', '_')}_{bars[0]:g}-{bars[1]:g}"
    return {"plugin": fx.plugin, "track": t.name, "bars": list(bars), "summary": result["summary"],
            "files": save(result, name), "rows": len(result["rows"])}
