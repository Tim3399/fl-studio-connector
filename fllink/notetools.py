"""Note tools on top of Pattern.read/write: transpose, quantize, humanize, fit to a scale, find the key.

The functions here are pure (lists of note dicts in, new lists out); Pattern's methods read the piano roll, apply
one, write the result, check it and return "before" so that p.write(channel, r["before"]) undoes it. Times are in
beats (a quarter note), start 0 = pattern start, as Pattern.read returns them.
"""
from __future__ import annotations

import math
import random
import re
from fractions import Fraction

TICK = 1 / 96                                   # FL's finest note position at PPQ 96, in beats

NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
_FLAT = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#", "Cb": "B", "Fb": "E", "E#": "F", "B#": "C"}
SCALES = {
    "major": (0, 2, 4, 5, 7, 9, 11), "minor": (0, 2, 3, 5, 7, 8, 10),
    "harmonic minor": (0, 2, 3, 5, 7, 8, 11), "melodic minor": (0, 2, 3, 5, 7, 9, 11),
    "dorian": (0, 2, 3, 5, 7, 9, 10), "phrygian": (0, 1, 3, 5, 7, 8, 10), "lydian": (0, 2, 4, 6, 7, 9, 11),
    "mixolydian": (0, 2, 4, 5, 7, 9, 10), "locrian": (0, 1, 3, 5, 6, 8, 10),
    "major pentatonic": (0, 2, 4, 7, 9), "minor pentatonic": (0, 3, 5, 7, 10), "blues": (0, 3, 5, 6, 7, 10),
}
# Krumhansl-Kessler key profiles (Krumhansl 1990, "Cognitive Foundations of Musical Pitch")
_MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
_MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)


def grid(value) -> float:
    """"1/16" -> 0.25 beats, "1/8T" (triplet) -> 1/3, "1/4." (dotted) -> 1.5; a number is beats already."""
    if isinstance(value, (int, float)):
        if value <= 0:
            raise ValueError("grid must be > 0 beats")
        return float(value)
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*([tT.]?)\s*", str(value))
    if not m:
        raise ValueError(f"grid {value!r}: expected '1/16', '1/8T', '1/4.' or beats")
    beats = Fraction(4 * int(m[1]), int(m[2]))
    beats *= {"t": Fraction(2, 3), "T": Fraction(2, 3), ".": Fraction(3, 2)}.get(m[3], 1)
    return float(beats)


def key_of(text: str) -> tuple[int, tuple[int, ...], str]:
    """"A minor", "F# dorian", "Eb major", "C" (major) -> (root pitch class, scale steps, name)."""
    m = re.fullmatch(r"\s*([A-Ga-g])([#b]?)\s*(.*?)\s*", text or "")
    if not m:
        raise ValueError(f"key {text!r}: expected e.g. 'A minor' or 'F# dorian'")
    root = m[1].upper() + m[2]
    root = _FLAT.get(root, root)
    mode = (m[3] or "major").lower().replace("moll", "minor").replace("dur", "major")
    mode = {"m": "minor", "min": "minor", "maj": "major"}.get(mode, mode)
    if mode not in SCALES:
        raise ValueError(f"scale {m[3]!r} unknown; known: {sorted(SCALES)}")
    return NAMES.index(root), SCALES[mode], f"{root} {mode}"


def _snap(x: float) -> float:
    return round(x / TICK) * TICK


def _nearest(x: float, g: float) -> float:
    """The nearest grid line; exactly half way goes later (Python's round() would go to the even one)."""
    return math.floor(x / g + 0.5 + 1e-9) * g


def transpose(notes: list[dict], semitones: int, pitches=None) -> list[dict]:
    """Every note (or only those with a pitch in `pitches`) moved by `semitones`."""
    out = []
    for n in notes:
        if pitches is None or n["pitch"] in pitches:
            p = n["pitch"] + int(semitones)
            if not 0 <= p <= 131:
                raise ValueError(f"Transposing {n['pitch']} by {semitones} leaves FL's range 0..131. Nothing written.")
            n = {**n, "pitch": p}
        out.append(n)
    return out


def quantize(notes: list[dict], step="1/16", strength: float = 1.0, ends: bool = False) -> list[dict]:
    """Starts pulled to the grid by `strength` (1 = exactly on it, 0.5 = half way). ends=True also puts each end on
    the grid (at least one step long). Step notes (length 0) stay length 0."""
    g = grid(step)
    if not 0 <= strength <= 1:
        raise ValueError("strength is 0..1")
    out = []
    for n in notes:
        start = _snap(max(0.0, n["start"] + (_nearest(n["start"], g) - n["start"]) * strength))
        length = n["length"]
        if ends and length > 0:
            length = _snap(max(g, _nearest(n["start"] + length, g) - start))
        out.append({**n, "start": start, "length": length})
    return out


def humanize(notes: list[dict], timing: float = 0.01, velocity: float = 0.05, seed: int | None = 0) -> list[dict]:
    """Small random offsets: start by up to +-`timing` beats (0.01 = about 5 ms at 120 BPM), velocity by up to
    +-`velocity`. The same seed gives the same result, so a second run with seed=0 changes nothing new."""
    rnd = random.Random(seed)  # noqa: S311 - musical timing, not security
    out = []
    for n in notes:
        start = _snap(max(0.0, n["start"] + rnd.uniform(-timing, timing)))
        vel = min(1.0, max(0.01, n.get("velocity", 0.8) + rnd.uniform(-velocity, velocity)))
        out.append({**n, "start": start, "velocity": round(vel, 3)})
    return out


def fit_scale(notes: list[dict], key: str) -> list[dict]:
    """Notes outside the scale moved to the nearest scale note (a tie goes down)."""
    root, steps, _ = key_of(key)
    allowed = {(root + s) % 12 for s in steps}
    out = []
    for n in notes:
        p = n["pitch"]
        if p % 12 not in allowed:
            p = next(q for d in range(1, 7) for q in (p - d, p + d) if q % 12 in allowed and 0 <= q <= 131)
        out.append({**n, "pitch": p})
    return out


def estimate_key(notes: list[dict], top: int = 3) -> list[dict]:
    """The most likely keys, by Krumhansl-Schmuckler: correlate the time each pitch class sounds (length, at least a
    16th) with the major and minor key profiles. [{"key": "A minor", "score": 0.83}, ...]; score is -1..1."""
    weight = [0.0] * 12
    for n in notes:
        weight[n["pitch"] % 12] += max(n.get("length", 0), 0.25) * n.get("velocity", 0.8)
    if not any(weight):
        return []

    def corr(a, b):
        ma, mb = sum(a) / 12, sum(b) / 12
        num = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True))
        den = (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5
        return num / den if den else 0.0
    rows = []
    for root in range(12):
        rotated = weight[root:] + weight[:root]
        rows.append({"key": f"{NAMES[root]} major", "score": round(corr(rotated, _MAJOR), 3)})
        rows.append({"key": f"{NAMES[root]} minor", "score": round(corr(rotated, _MINOR), 3)})
    return sorted(rows, key=lambda r: -r["score"])[:top]
