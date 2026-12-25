"""The level of a single voice over time: phrases that are louder or quieter than the rest, word endings that drop,
breaths that stick out. Pure audio, no FL. The limits are FLLink's own choice, not a standard."""
from __future__ import annotations

import numpy as np

from . import pitchtrack, sibilance
from .unison import _levels

PAUSE = 0.3                                     # seconds of near silence that end a phrase
SILENCE = 30.0                                  # dB below the voice's usual level
UNEVEN = 3.0                                    # dB a phrase may differ from the usual level
DROP = 8.0                                      # dB a phrase's last note may lie below the phrase
BREATH = 20.0                                   # dB below the voice; a breath above that is heard in a mix


def _runs(mask: np.ndarray, hole: int) -> list[tuple[int, int]]:
    """(first, end) of every run of True, holes of up to `hole` frames closed."""
    edge = np.flatnonzero(np.diff(np.concatenate([[False], mask, [False]]).astype(int)))
    out: list[list[int]] = []
    for a, b in zip(edge[::2].tolist(), edge[1::2].tolist()):
        if out and a - out[-1][1] <= hole:
            out[-1][1] = b
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def find(audio: np.ndarray, rate: int) -> dict:
    """{"level_db" (the voice's usual level), "phrases": [{"time", "length", "level_db", "vs_voice_db"}], "uneven":
    phrases more than 3 dB off with "gain_db" that evens them, "endings": [{"time", "drop_db"}], "breaths": [{"time",
    "length", "vs_voice_db"}]}. Times in seconds."""
    db, usual = _levels(audio, rate)
    times, pitch = pitchtrack.track(audio, rate)
    voiced = np.zeros(len(db), bool)
    at = np.minimum((times[~np.isnan(pitch)] * 100).astype(int), len(db) - 1)
    voiced[at] = True
    held = pitchtrack.notes(times, pitch)
    phrases, endings = [], []
    for a, b in _runs(db > usual - SILENCE, int(PAUSE * 100)):
        inside = voiced[a:b]
        if inside.sum() < 15:                                   # no sung or spoken tone: a breath or noise
            continue
        level = float(np.median(db[a:b][inside]))
        phrases.append({"time": round(a / 100, 2), "length": round((b - a) / 100, 2), "level_db": round(level, 1)})
        notes = [n for n in held if a / 100 - 0.1 <= n["start"] < b / 100]
        if len(notes) > 1:
            n = notes[-1]
            part = db[int(n["start"] * 100): int((n["start"] + n["length"]) * 100)]
            drop = level - float(np.median(part)) if len(part) else 0.0
            if drop > DROP:
                endings.append({"time": n["start"], "length": n["length"], "drop_db": round(drop, 1)})
    middle = float(np.median([p["level_db"] for p in phrases])) if phrases else usual
    for p in phrases:
        p["vs_voice_db"] = round(p["level_db"] - middle, 1)
    uneven = [{**p, "gain_db": round(-p["vs_voice_db"], 1)} for p in phrases if abs(p["vs_voice_db"]) > UNEVEN]

    spec = sibilance.spectrum(audio, rate)
    n = min(len(spec), len(db))
    hiss = np.zeros(len(db), bool)
    if n:
        hiss[:n] = sibilance.band(spec[:n], *sibilance.SHARP) > sibilance.band(spec[:n], *sibilance.BODY)
    breaths = []
    for a, b in _runs((db > usual - BREATH) & ~voiced & ~hiss, 3):
        before, after = voiced[max(0, a - 12): a].any(), voiced[b: b + 40].any()
        if 0.15 <= (b - a) / 100 <= 1.2 and after and not before:      # air taken before a phrase, not a consonant
            breaths.append({"time": round(a / 100, 2), "length": round((b - a) / 100, 2),
                            "vs_voice_db": round(float(np.median(db[a:b])) - usual, 1)})
    return {"level_db": round(usual, 1), "phrases": phrases, "uneven": uneven, "endings": endings, "breaths": breaths}


def noisy(audio: np.ndarray, rate: int, shortest: float = 0.25) -> list[dict]:
    """Loud stretches without a clear pitch that are no sibilants: rough, whispered or doubled voice, room, bleed. A
    pitch corrector guesses there. [{"time", "length"}]"""
    db, usual = _levels(audio, rate)
    times, pitch = pitchtrack.track(audio, rate)
    clear = np.ones(len(db), bool)
    at = np.minimum((times * 100).astype(int), len(db) - 1)
    clear[at] = ~np.isnan(pitch)
    spec = sibilance.spectrum(audio, rate)
    n = min(len(spec), len(db))
    if n:
        clear[:n] |= sibilance.band(spec[:n], *sibilance.SHARP) > sibilance.band(spec[:n], *sibilance.BODY)
    return [{"time": round(a / 100, 2), "length": round((b - a) / 100, 2)}
            for a, b in _runs((db > usual - 15) & ~clear, 2) if (b - a) / 100 >= shortest]
