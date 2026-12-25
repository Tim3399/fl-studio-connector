"""fl.compare_effect: the same bars with one effect and without it, at equal loudness, with the numbers a loudness
effect (Emphasis, Maximus, a clipper) trades against each other: true peak, short-term loudness, transients, bass."""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import soundfile as sf

from .. import audio, paths

BASS = ("sub 20-60", "bass 60-120")
QUIET = -50.0                                    # dBFS; windows below say nothing about transients


def transients(x: np.ndarray, rate: int) -> float | None:
    """How far the attacks stick out, in dB: the loudest 5 ms of each half second over the level in the 200 ms around
    them, the median of all half seconds. A limiter lowers it. None if everything is silent."""
    x = x if x.ndim == 2 else x[:, None]
    n, wide = max(1, int(0.005 * rate)), 40
    count = len(x) // n
    if count < wide:
        return None
    power = (x[: count * n] ** 2).mean(axis=1).reshape(count, n).mean(axis=1)
    around = np.convolve(power, np.ones(wide) / wide, "same")
    heard = around > 10 ** (QUIET / 10)
    over = np.where(heard, 10 * np.log10(np.maximum(power, 1e-12) / np.maximum(around, 1e-12)), np.nan)
    best = [np.nanmax(part) for part in np.split(over, range(100, count, 100)) if not np.isnan(part).all()]
    return round(float(np.median(best)), 1) if best else None


def numbers(file: Path) -> dict:
    """The measurements that matter for a loudness decision."""
    x, rate = sf.read(str(file), always_2d=True)
    m = audio.measure(x, rate)
    share = sum(10 ** (m["bands_db"][b] / 10) for b in BASS) if "bands_db" in m else None
    return {"lufs": m["lufs"], "lufs_short_max": m.get("lufs_short_max"), "true_peak_db": m["true_peak_db"],
            "peak_to_loudness": m.get("peak_to_loudness"), "transients_db": transients(x, rate),
            "bass_share_percent": None if share is None else round(100 * share, 1)}


def compare_effect(fl, track, slot: int, bars, solo: bool = False, hear: bool = True) -> dict:
    """See EffectCommands.compare_effect."""
    from ..dynamics import _mixes, behind
    t = fl.track(track)
    rack = t.fx
    fx = next((e for e in rack if e.slot == slot), None)
    if fx is None:
        raise ValueError(f"{t.name!r} has no effect in slot {slot}, counted from 0: {[(e.slot, e.plugin) for e in rack]}")
    mix = float(fl.bridge.call("mixer.getPluginMixLevel", t.index, slot))
    if mix <= 0:
        raise ValueError(f"{fx.plugin} on {t.name!r} is at mix 0, so both takes would be the same.")
    takes = {}
    with fl._section(bars, 1) as (record, _seconds, rows, _i):
        alone = t.index if solo and t.index else None
        later = behind(rows, t.index, slot)
        takes["with"], _, found = record(alone)
        fl._check(takes["with"])
        fx.check_place()
        with _mixes(fl, [(t.index, slot, mix)]):
            time.sleep(fl.pause)                                   # let the tails of the first take die away
            takes["without"], _, _ = record(alone, found)
    fl._check(takes["without"])
    clips = []
    stem = paths.session_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-{fl._count:03d}-{fx.plugin.replace(' ', '_')}"
    for name in ("without", "with"):
        file = stem.with_name(f"{stem.name}-{name}.wav")
        sf.write(file, takes[name], audio.RATE, subtype="FLOAT")
        clips.append(audio.Clip(file, f"{name} {fx.plugin}", len(takes[name]) / audio.RATE, audio.measure(file)))
    matched = audio.level_matched(clips)
    if hear:
        fl.outbox += matched
    before, after = (numbers(c.path) for c in clips)
    equal = [numbers(c.path) for c in matched]
    names = {r["index"]: {f["slot"]: f["plugin"] for f in r["fx"]} for r in rows}
    return {"plugin": fx.plugin, "track": t.name, "slot": slot, "slot_mix": round(mix, 3),
            "bars": bars if bars == "full" else list(bars), "recorded": "solo" if alone else "in the mix",
            "without": before, "with": after, "difference": audio.difference(before, after),
            "at_equal_loudness": {"without": equal[0], "with": equal[1], "difference": audio.difference(*equal)},
            "still_active_behind_it": [f"{names[n][s]} (track {n}, slot {s})" for n, s, _ in later],
            "files": {"without": str(matched[0].path), "with": str(matched[1].path)},
            "note": "Louder is not better: judge the two files at equal loudness, and the change in transients, bass and "
                    "true peak together."}


class EffectCommands:
    def compare_effect(self, track, slot: int, bars: tuple[float, float] | str, solo: bool = False,
                       hear: bool = True) -> dict:
        """One effect on and off (slot counted from 0) over the same bars, in the mix or solo=True. For Emphasis, Maximus,
        a clipper or any other plug-in; its slot mix is put back and checked. {"without", "with", "difference",
        "at_equal_loudness"}, each with integrated and short-term loudness, true peak, "transients_db" (how far attacks
        stick out) and "bass_share_percent" (below 120 Hz), and "files" at equal loudness, which you also hear. Changes no
        setting. Do not choose by one loudness number."""
        return compare_effect(self, track, slot, bars, solo, hear)
