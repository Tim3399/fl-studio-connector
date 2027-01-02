"""Sibilants (sharp S, SH, T sounds) in a recorded voice: where they are, how loud, at which frequency.

Pure audio, no FL. In a sung or spoken vowel the energy lies below about 3 kHz; in an S nearly all of it lies above
4 kHz. So a moment counts as a sibilant when its 4-12 kHz range (where FL's makers place sibilance,
https://www.image-line.com/fl-studio-news/de-essing-options-in-fl-studio) is louder than its 100-3000 Hz range. That
needs a single voice: cymbals and full mixes look the same. The limits below are FLLink's own choice, not a standard.
"""
from __future__ import annotations

import numpy as np

STEP = 0.01                                     # seconds between two readings; each covers twice that
GRID = 250.0                                    # Hz per column of the spectrum kept
BODY, SHARP = (0.0, 3000.0), (4000.0, 12000.0)
QUIET = -25.0                                   # sibilants this far below the voice are breaths and room noise
SILENT = -60.0                                  # dBFS; quieter than this is no voice at all
SHORTEST, GAP = 0.03, 0.02                      # seconds: shortest sibilant, longest hole inside one


def _db(power):
    return 10 * np.log10(np.maximum(power, 1e-18))


def spectrum(x: np.ndarray, rate: int) -> np.ndarray:
    """Power per 10 ms and per 250 Hz column, averaged over the channels (one row is a 20 ms Hann window)."""
    x = np.asarray(x, dtype=np.float64)
    x = x[:, None] if x.ndim == 1 else x
    hop = round(STEP * rate)
    n = 2 * hop
    if len(x) < n:
        return np.zeros((0, 1))
    win = np.hanning(n)
    column = (np.fft.rfftfreq(n, 1 / rate) // GRID).astype(int)
    first = np.flatnonzero(np.diff(column, prepend=-1))
    starts, out = np.arange(0, len(x) - n + 1, hop), []
    for k in range(0, len(starts), 2000):                          # in pieces: a whole song is large
        at = starts[k: k + 2000, None] + np.arange(n)
        power = sum(np.abs(np.fft.rfft(x[at, c] * win, axis=1)) ** 2 for c in range(x.shape[1])) / x.shape[1]
        out.append(np.add.reduceat(power, first, axis=1) * 2 / (n * (win ** 2).sum()))
    return np.concatenate(out)


def band(spec: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """Power per row between two frequencies, to the nearest 250 Hz."""
    return spec[:, round(lo / GRID): max(round(lo / GRID) + 1, round(hi / GRID))].sum(axis=1)


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """(first, end) of every sibilant: short holes closed, too short ones dropped."""
    edge = np.flatnonzero(np.diff(np.concatenate([[False], mask, [False]]).astype(int)))
    runs: list[list[int]] = []
    for a, b in zip(edge[::2].tolist(), edge[1::2].tolist()):
        if runs and (a - runs[-1][1]) * STEP <= GAP + 1e-9:
            runs[-1][1] = b
        else:
            runs.append([a, b])
    return [(a, b) for a, b in runs if (b - a) * STEP >= SHORTEST - 1e-9]


def _scan(spec: np.ndarray) -> tuple[list[tuple[int, int]], np.ndarray, float | None]:
    """The sibilants as row ranges, the rows in which the voice itself sounds, and the voice's level."""
    total, sharp = _db(spec.sum(axis=1)), _db(band(spec, *SHARP))
    hissing = sharp > _db(band(spec, *BODY))
    voiced = ~hissing & (total > SILENT)
    if not voiced.any():
        return [], voiced, None
    voiced &= total > np.percentile(total[voiced], 95) - 20
    voice = float(np.median(total[voiced]))
    return _runs(hissing & (sharp > max(voice + QUIET, SILENT))), voiced, voice


def find(x: np.ndarray, rate: int, start_bar: float | None = None, seconds_per_bar: float | None = None) -> dict:
    """{"found", "voice_db", "loudest_vs_voice_db", "peak_hz", "from_hz", "sibilants": [{"time", "length", "level_db",
    "vs_voice_db", "peak_hz", "bar"}]}. vs_voice_db: the sibilant's 4-12 kHz level against the median level of the
    voice. from_hz: 90 % of the sibilants' energy above 2 kHz lies above it."""
    spec = spectrum(x, rate)
    runs, _, voice = _scan(spec)
    sharp, low = _db(band(spec, *SHARP)), round(2000 / GRID)
    rows = []
    for a, b in runs:
        row = {"time": round(a * STEP, 2), "length": round((b - a) * STEP, 2), "level_db": round(float(sharp[a:b].max()), 1),
               "vs_voice_db": round(float(sharp[a:b].max()) - voice, 1),
               "peak_hz": int((low + spec[a:b, low:].sum(axis=0).argmax() + .5) * GRID)}
        if start_bar is not None and seconds_per_bar:
            row["bar"] = round(start_bar + a * STEP / seconds_per_bar, 2)
        rows.append(row)
    out = {"found": len(rows), "voice_db": None if voice is None else round(voice, 1), "loudest_vs_voice_db": None,
           "peak_hz": None, "from_hz": None, "sibilants": rows}
    if rows:
        energy = np.sum([spec[a:b, low:].sum(axis=0) for a, b in runs], axis=0)
        out.update(loudest_vs_voice_db=max(r["vs_voice_db"] for r in rows), peak_hz=int((low + energy.argmax() + .5) * GRID),
                   from_hz=int((low + np.searchsorted(np.cumsum(energy), .1 * energy.sum())) * GRID))
    return out


def level(x: np.ndarray, rate: int, lo: float, hi: float) -> float | None:
    """Level (dBFS) between two frequencies that the louder sibilants reach: what a compressor there has to catch."""
    spec = spectrum(x, rate)
    power = _db(band(spec, lo, hi))
    tops = [float(power[a:b].max()) for a, b in _scan(spec)[0]]
    return float(np.percentile(tops, 75)) if tops else None


def compare(dry: np.ndarray, wet: np.ndarray, rate: int, lo: float, hi: float) -> dict:
    """What a de-esser did between lo and hi, from two aligned recordings without and with it.
    reduction_db: the louder half of the sibilants (median), against what happened to the voice as a whole.
    voice_change_db: level of the voice outside sibilants. voice_highs_db: its lo-hi range against that: well below 0
    means the voice got duller, not only its sibilants."""
    a, b = spectrum(dry, rate), spectrum(wet, rate)
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    runs, voiced, _ = _scan(a)
    if not runs:
        return {"reduction_db": None, "voice_change_db": None, "voice_highs_db": None}
    was, now = band(a, lo, hi), band(b, lo, hi)
    top = [float(was[i:j].max()) for i, j in runs]
    cuts = [float(_db(now[i:j].sum()) - _db(was[i:j].sum())) for (i, j), t in zip(runs, top) if t >= np.median(top)]
    voice = float(np.median(_db(b[voiced].sum(axis=1)) - _db(a[voiced].sum(axis=1))))
    highs = float(np.median(_db(now[voiced]) - _db(was[voiced]))) - voice
    return {"reduction_db": round(voice - float(np.median(cuts)), 1), "voice_change_db": round(voice, 1) + 0.0,
            "voice_highs_db": round(highs, 1) + 0.0}
