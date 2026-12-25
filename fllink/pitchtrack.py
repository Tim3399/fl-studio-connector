"""Measure the pitch of a monophonic recording (a voice, a bass, a lead): which notes it sings and how far off they are.

YIN (de Cheveigne and Kawahara 2002, "YIN, a fundamental frequency estimator for speech and music") on 64 ms frames
every 10 ms, then runs of steady pitch become notes. Pure functions on audio, nothing here talks to FL. Chords and
full mixes have no single pitch: their frames mostly count as unvoiced or give nonsense, so use single tracks.
"""
from __future__ import annotations

import math

import numpy as np

from .audio import to_rate
from .notetools import NAMES, estimate_key, key_of

RATE = 16000
HOP = 160                                       # 10 ms
WINDOW = 1024                                   # 64 ms: the lowest pitch is about 60 Hz
LOWEST, HIGHEST = 60.0, 1200.0                  # Hz
CLARITY = 0.2                                   # YIN's aperiodicity above this: no clear pitch
QUIET = 45.0                                    # dB below the loudest frame: silence
SPLIT = 0.6                                     # semitones away from the running note that start a new one
SHORTEST = 8                                    # frames a note lasts at least
STEADY = 0.7                                    # semitones a note may glide from start to end and still count as held
WIDE = 60                                       # +- cents of vibrato or drift above which a note has no one pitch


def name(midi: float) -> str:
    """60 -> "C5", as FL names it."""
    n = round(midi)
    return f"{NAMES[n % 12]}{n // 12}"


def track(audio: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray]:
    """(times in seconds, pitch as MIDI number with fractions; NaN where there is no clear pitch)."""
    x = np.asarray(audio, dtype=np.float64)
    x = x.mean(axis=1) if x.ndim == 2 else x
    if rate != RATE:
        x = to_rate(x[:, None], rate, RATE)[:, 0]
    longest = int(RATE / LOWEST) + 2
    span = WINDOW + longest
    if len(x) < span:
        return np.zeros(0), np.zeros(0)
    starts = np.arange(0, len(x) - span + 1, HOP)
    size = 1 << (span + WINDOW - 1).bit_length()
    lags = np.arange(longest)
    shortest = int(RATE / HIGHEST)
    out, power = np.full(len(starts), np.nan), np.zeros(len(starts))
    for at in range(0, len(starts), 2000):
        rows = x[starts[at: at + 2000, None] + np.arange(span)]
        head = rows[:, :WINDOW]
        cross = np.fft.irfft(np.conj(np.fft.rfft(head, size)) * np.fft.rfft(rows, size), size)[:, :longest]
        energy = np.concatenate([np.zeros((len(rows), 1)), np.cumsum(rows ** 2, axis=1)], axis=1)
        shifted = energy[:, lags + WINDOW] - energy[:, lags]
        diff = np.maximum(shifted[:, :1] + shifted - 2 * cross, 0)
        total = np.cumsum(diff[:, 1:], axis=1)
        d = np.ones_like(diff)
        d[:, 1:] = diff[:, 1:] * lags[1:] / np.maximum(total, 1e-12)
        power[at: at + len(rows)] = shifted[:, 0] / WINDOW
        for i, row in enumerate(d):
            low = np.flatnonzero(row[shortest:-1] < CLARITY)
            if not len(low):
                continue
            lag = shortest + int(low[0])
            while lag + 2 < longest and row[lag + 1] < row[lag]:
                lag += 1
            a, b, c = diff[i, lag - 1: lag + 2]       # the plain difference: less biased than the normalised one
            bend = a - 2 * b + c
            exact = lag + (0.5 * (a - c) / bend if bend > 1e-12 else 0.0)
            out[at + i] = 69 + 12 * math.log2(RATE / exact / 440)
    out[power <= max(power.max(), 1e-10) * 10 ** (-QUIET / 10)] = np.nan
    return (starts + WINDOW / 2) / RATE, out


def _center(p: np.ndarray) -> float:
    """The pitch a note is heard at: the mean without the outer tenths (a median jumps about under vibrato)."""
    low, high = np.percentile(p, (10, 90))
    return float(p[(p >= low) & (p <= high)].mean())


def _glide(p: np.ndarray) -> float:
    """Semitones from the note's first quarter to its last: a slide moves, vibrato does not."""
    n = max(1, len(p) // 4)
    return float(np.median(p[-n:]) - np.median(p[:n]))


def steady(note: dict) -> bool:
    """Is this a held note with one pitch? Slides and very wide vibrato are not."""
    return abs(note["glide"]) <= STEADY and note["spread"] <= WIDE


def notes(times: np.ndarray, pitch: np.ndarray) -> list[dict]:
    """Runs of steady pitch: [{"start", "length" (seconds), "midi" (its centre, with fractions), "spread" (+- cents), "glide" (semitones
    from its start to its end)}].
    A new note starts after a gap, or once the pitch stays more than SPLIT semitones away for 50 ms."""
    out, run, away = [], [], []

    def close():
        if len(run) >= SHORTEST:
            p = pitch[run]
            out.append({"start": round(float(times[run[0]]), 3), "length": round((run[-1] - run[0] + 1) * HOP / RATE, 3),
                        "midi": round(_center(p), 3),
                        "spread": round(float(np.percentile(p, 90) - np.percentile(p, 10)) * 50),
                        "glide": round(_glide(p), 2)})
    gap = 0
    for i, p in enumerate(pitch):
        if np.isnan(p):
            gap += 1
            if gap > 3:
                close()
                run, away = [], []
            continue
        gap = 0
        if run and abs(p - np.median(pitch[run[-30:]])) > SPLIT:
            away.append(i)
            if len(away) >= 5:
                close()
                run, away = away, []
            continue
        away = []
        run.append(i)
    close()
    return out


def target(midi: float, key: str | None = None) -> int:
    """The nearest semitone, or with a key the nearest note of that scale."""
    if key is None:
        return round(midi)
    root, steps, _ = key_of(key)
    allowed = {(root + s) % 12 for s in steps}
    return min((n for n in range(round(midi) - 6, round(midi) + 7) if n % 12 in allowed), key=lambda n: abs(n - midi))


def _weighted_median(values: list[float], weights: list[float]) -> float:
    order = np.argsort(values)
    total = np.cumsum(np.asarray(weights, dtype=float)[order])
    return float(np.asarray(values)[order][np.searchsorted(total, total[-1] / 2)])


def tuning(audio: np.ndarray, rate: int, key: str | None = None) -> dict:
    """{"notes": [{"start", "length", "note", "cents", "target", "spread", "steady"}], "off_cents", "worst", "voiced", "keys"}.
    steady: False for a slide or very wide vibrato, which have no single pitch to correct.
    spread: how far the pitch moves within the note, +- cents (vibrato, drift). cents: distance of the sung pitch from "note", the nearest semitone. target: where it belongs (the nearest note
    of `key`, else "note"). off_cents: median distance from the targets, weighted by length. voiced: share of the
    time with a clear pitch. keys: the most likely keys."""
    times, pitch = track(audio, rate)
    rows = []
    for n in notes(times, pitch):
        goal = target(n["midi"], key)
        rows.append({"start": n["start"], "length": n["length"], "note": name(n["midi"]),
                     "cents": round((n["midi"] - round(n["midi"])) * 100), "target": name(goal), "spread": n["spread"],
                     "midi": n["midi"], "target_midi": goal, "glide": n["glide"], "steady": steady(n)})
    if not rows:
        return {"notes": [], "off_cents": None, "worst": [], "voiced": 0.0, "keys": []}

    def off(r):
        return abs(r["midi"] - r["target_midi"]) * 100
    return {"notes": rows, "off_cents": round(_weighted_median([off(r) for r in rows], [r["length"] for r in rows]), 1),
            "worst": sorted(rows, key=off, reverse=True)[:5],
            "voiced": round(float((~np.isnan(pitch)).mean()), 2),
            "keys": estimate_key([{"pitch": round(r["midi"]), "length": r["length"]} for r in rows])}


def against(audio: np.ndarray, rate: int, wanted: list[dict]) -> dict:
    """How well a corrected recording hits the targets of an earlier tuning(): each of its notes is measured again in
    the middle 80 % of its time. {"off_cents", "missed": [{"start", "target", "is"}]}; missed: more than half a
    semitone off, or no clear pitch there any more ("is": None)."""
    times, pitch = track(audio, rate)
    offs, weights, missed = [], [], []
    for r in wanted:
        edge = r["length"] * 0.1
        part = pitch[(times >= r["start"] + edge) & (times <= r["start"] + r["length"] - edge)] if len(times) else pitch
        part = part[~np.isnan(part)]
        now = _center(part) if len(part) else None
        if now is None or abs(now - r["target_midi"]) > 0.5:
            missed.append({"start": r["start"], "target": r["target"], "is": None if now is None else name(now)})
        if now is not None:
            offs.append(abs(now - r["target_midi"]) * 100)
            weights.append(r["length"])
    return {"off_cents": round(_weighted_median(offs, weights), 1) if offs else None, "missed": missed}
