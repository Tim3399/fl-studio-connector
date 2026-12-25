"""Compare a double with its lead, note by note: where they are apart, and whether that looks like a mistake.

Pure functions on two recordings of the same song time. A distance between two voices is no proof of a fault: a third
is a harmony, a late word ending is phrasing, a slide has no single pitch. So every held note of the double is first
matched with the lead's note of the same syllable (the double may start earlier or later), then judged. Only a clear,
steady, loud enough note a little off the lead's is a candidate for correction; everything doubtful is only marked.
The limits below are FLLink's own choice, not a standard.
"""
from __future__ import annotations

import numpy as np

from . import pitchtrack

NEAR = 0.35                                     # seconds a double may be apart from its lead note
TOGETHER = 25.0                                 # cents: closer than this counts as unison
APART = 150.0                                   # cents: further than this is another note, not a detuned one
HARMONIES = (3, 4, 5, 7, 8, 9)                  # semitones (within an octave) sung as harmonies
HARMONY_SLACK = 45.0                            # cents around them
SHORT = 0.18                                    # seconds; a shorter note is a transition, its pitch uncertain
FAINT = 14.0                                    # dB below the voice's usual level: reverb tail, breath, fading end
LATE = 0.08                                     # seconds of shift worth mentioning
INTENTS = ("unison", "harmony", "free")


def _levels(audio: np.ndarray, rate: int) -> tuple[np.ndarray, float]:
    """RMS in dB every 10 ms (25 ms windows), and the voice's usual level: the median of what is within 20 dB of its
    loud parts."""
    x = np.asarray(audio, dtype=np.float64)
    x = x[:, None] if x.ndim == 1 else x
    power = np.concatenate([[0.0], np.cumsum((x ** 2).mean(axis=1))])
    hop, half = rate // 100, rate // 80
    at = np.arange(0, len(x), hop)
    lo, hi = np.maximum(at - half, 0), np.minimum(at + half, len(x))
    db = 10 * np.log10(np.maximum((power[hi] - power[lo]) / np.maximum(hi - lo, 1), 1e-12))
    loud = db[db > np.percentile(db, 95) - 20] if len(db) else db
    return db, float(np.median(loud)) if len(loud) else -120.0


def voice(audio: np.ndarray, rate: int) -> dict:
    """The held notes of one voice with their level and how sure the pitch is: {"notes", "level_db"}."""
    times, pitch = pitchtrack.track(audio, rate)
    db, usual = _levels(audio, rate)
    rows = pitchtrack.notes(times, pitch)
    for n in rows:
        part = db[int(n["start"] * 100): max(int(n["start"] * 100) + 1, int((n["start"] + n["length"]) * 100))]
        n["level_db"] = round(float(np.median(part)) if len(part) else -120.0, 1)
        why = []
        if not pitchtrack.steady(n):
            why.append("slide" if abs(n["glide"]) > pitchtrack.STEADY else "wide vibrato")
        if n["length"] < SHORT:
            why.append("short")
        if n["level_db"] < usual - FAINT:
            why.append("faint (tail, reverb or breath)")
        n["doubt"] = why
    return {"notes": rows, "level_db": round(usual, 1)}


def _overlap(a: dict, b: dict) -> float:
    return min(a["start"] + a["length"], b["start"] + b["length"]) - max(a["start"], b["start"])


def _partner(note: dict, leads: list[dict]) -> dict | None:
    """The lead note of the same syllable: near in time first, a similar pitch only settles a tie."""
    best, cost = None, 1.6
    for lead in leads:
        shared = _overlap(note, lead)
        if shared < -NEAR:
            continue
        apart = abs(note["start"] - lead["start"])
        c = (0.6 * min(apart, 1.0) / NEAR + 1 - max(shared, 0) / min(note["length"], lead["length"])
             + 0.3 * min(abs(note["midi"] - lead["midi"]), 4) / 4)
        if c < cost:
            best, cost = lead, c
    return best


def _fold(cents: float) -> tuple[float, int]:
    """(distance without whole octaves, octaves)."""
    octaves = round(cents / 1200)
    return cents - 1200 * octaves, octaves


def _harmony(cents: float) -> bool:
    size = abs(cents) % 1200
    return any(abs(size - 100 * h) <= HARMONY_SLACK for h in HARMONIES)


def judge(cents: float, doubt: list[str], intent: str | None = None) -> str:
    """"unison", "detuned" (candidate), "harmony", "other note" or "unclear" for one pair of notes."""
    near, _ = _fold(cents)
    if intent == "free":
        return "free"
    if intent == "harmony":
        return "harmony"
    if abs(near) <= TOGETHER:
        return "unison"
    if doubt:
        return "unclear"
    if intent == "unison" or abs(near) <= APART:
        return "detuned"
    return "harmony" if _harmony(near) else "other note"


def compare(lead: np.ndarray, double: np.ndarray, rate: int, key: str | None = None, intent=None) -> dict:
    """Match and judge every held note of the double. intent: "unison", "harmony", "free", None (FLLink guesses), or a
    function time -> one of these. {"pairs": [...], "lead", "double" (see voice), "without_partner": [...]}.
    A pair: "time", "length", "cents" (double minus lead), "verdict", "confidence", "why", "late" (seconds the double
    starts after the lead), "ends_late", "lead"/"double": {"note", "midi", "level_db", "start", "length"}, "target_midi",
    "moves": {"lead", "double"} in cents to the target."""
    a, b = voice(lead, rate), voice(double, rate)
    pairs, alone = [], []
    for d in b["notes"]:
        p = _partner(d, a["notes"])
        if p is None:
            alone.append(d)
            continue
        cents = (d["midi"] - p["midi"]) * 100
        _near, octaves = _fold(cents)
        doubt = [f"double: {w}" for w in d["doubt"]] + [f"lead: {w}" for w in p["doubt"]]
        wanted = intent(d["start"]) if callable(intent) else intent
        verdict = judge(cents, doubt, wanted)
        goal = pitchtrack.target(p["midi"], key)              # the note the lead means, in the key if there is one
        lead_off = (goal - p["midi"]) * 100
        if abs(lead_off) > 35 and verdict == "detuned":
            doubt.append(f"the lead itself is {-lead_off:+.0f} cents off {pitchtrack.name(goal)}")
        late, ends = d["start"] - p["start"], d["start"] + d["length"] - p["start"] - p["length"]
        pairs.append({
            "time": d["start"], "length": d["length"], "cents": round(cents), "octaves": octaves, "verdict": verdict,
            "confidence": "low" if verdict == "unclear" or len(doubt) > 1 else "medium" if doubt or abs(late) > 0.2 else "high",
            "why": doubt, "late": round(late, 2), "ends_late": round(ends, 2),
            "lead": {k: p[k] for k in ("midi", "level_db", "start", "length")} | {"note": pitchtrack.name(p["midi"])},
            "double": {k: d[k] for k in ("midi", "level_db", "start", "length")} | {"note": pitchtrack.name(d["midi"])},
            "target_midi": goal, "target": pitchtrack.name(goal),
            "moves": {"lead": round(lead_off), "double": round((goal + 12 * octaves - d["midi"]) * 100)}})
    return {"pairs": pairs, "lead": a, "double": b, "without_partner": alone}


def weight(pair: dict) -> float:
    """How much a pair matters to a listener: far off, long and loud first."""
    near, _ = _fold(pair["cents"])
    sure = {"high": 1.0, "medium": 0.7, "low": 0.35}[pair["confidence"]]
    faint = max(0.0, pair["lead"]["level_db"] - pair["double"]["level_db"])
    return min(abs(near), 300.0) * pair["length"] ** 0.5 * sure * 10 ** (-faint / 40)


def envelope_match(source: np.ndarray, source_rate: int, take: np.ndarray, rate: int, at: float, start: float,
                   length: float) -> tuple[float, float]:
    """Does `source` from second `at` hold the same syllables as `take` from `start`? (correlation of the loudness
    curves, seconds the source has to be shifted by, at most 0.15). Pitch correction and EQ leave this curve alone; a
    stretched clip, another take or a wrong offset do not."""
    size, reach = int(length * 100), 15
    a, _ = _levels(source[max(0, int((at - 0.15) * source_rate)): int((at + length + 0.15) * source_rate)], source_rate)
    if at < 0.15:
        a = np.concatenate([np.full(round((0.15 - at) * 100), -120.0), a])
    b, _ = _levels(take[int(start * rate): int((start + length) * rate)], rate)
    b = b[:size]
    if len(b) < 30 or len(a) < len(b):
        return 0.0, 0.0
    a, b = np.maximum(a, a.max() - 40), np.maximum(b, b.max() - 40)
    best = (0.0, 0.0)
    for k in range(min(2 * reach, len(a) - len(b)) + 1):
        part = a[k: k + len(b)]
        if part.std() < 1 or b.std() < 1:                     # no syllables to compare: proves nothing
            continue
        best = max(best, (float(np.corrcoef(part, b)[0, 1]), (k - reach) / 100))
    return round(best[0], 2), best[1]
