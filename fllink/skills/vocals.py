"""Check vocals by measurement, without changing anything: a double against its lead (fl.compare_voices), what Pitcher
really does (fl.pitcher_check) and the whole vocal chain in one go (fl.vocal_check).

fl.compare_voices records both tracks solo over the same bars, matches the held notes and sorts what it finds: a
detuned unison is a candidate for correction, a harmony or late ending is not, and everything doubtful is only marked.
For every candidate it gives the song bar and the time in the audio file, so the note can be found in NewTone. That
file time comes from the last saved playlist and is only given when the file's loudness curve matches the recording:
offsets, cuts and repeats are then right, and a stretched clip is noticed. [Live untested.]
"""
from __future__ import annotations

import itertools
import json
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from .. import paths, phrasing, pitchtrack, sibilance, unison
from ..audio import RATE, Clip, difference, level_matched, measure, to_rate
from ..bridge import FLError
from .newtone import _audio_channels, _last_save, _read, _sample, _spans

SURE = 0.75                                     # correlation of the loudness curves that proves a clip's place
SPOTS = 3
KEPT = 12                                       # rows per list in the answer; the report file has all


# ---- song time ----

class _Bars:
    """Seconds since the start of a range <-> song bars, also with tempo changes."""

    def __init__(self, fl, bars, info: dict):
        self.ppb = info["ppb"]
        first = 1.0 if bars == "full" else float(bars[0])
        last = info["song_bars"] + 1.0 if bars == "full" else float(bars[1])
        marks = np.unique(np.concatenate([[first], np.arange(np.floor(first) + 1, last), [last]]))
        self.start = round((first - 1) * self.ppb)
        total = fl._seconds(self.start, round((last - 1) * self.ppb), info)
        even = (last - first) * info["ppb"] / info["ppq"] * 60 / info["tempo"]
        if abs(total - even) < 0.01:
            marks = np.array([first, last])
            self.seconds = np.array([0.0, total])
        else:
            self.seconds = np.cumsum([0.0] + [fl._seconds(round((a - 1) * self.ppb), round((b - 1) * self.ppb), info)
                                              for a, b in itertools.pairwise(marks)])
        self.marks = marks

    def bar(self, seconds: float) -> float:
        return round(float(np.interp(seconds, self.seconds, self.marks)), 2)

    def time(self, bar: float) -> float:
        return float(np.interp(bar, self.marks, self.seconds))


# ---- one voice ----

def _take(fl, source, bars) -> tuple[np.ndarray, Path, str, int | None]:
    """(audio at 48 kHz, file, name, mixer track or None) of a mixer track recorded solo, a recording or a file."""
    if isinstance(source, Clip) or (isinstance(source, (str, Path)) and Path(source).expanduser().is_file()):
        file = Path(source.path) if isinstance(source, Clip) else Path(source).expanduser()
        x, rate = _read(file)
        return to_rate(x, rate), file, source.label if isinstance(source, Clip) else file.name, None
    t = fl.track(source)
    if t.index == 0:
        raise ValueError("Name the voice's own mixer track, not the master.")
    clip = fl.listen(bars, solo=t.index, hear=False, offline=False, preroll=1)
    x, rate = _read(Path(clip.path))
    return to_rate(x, rate), Path(clip.path), t.name, t.index


def _places(fl, track: int, bars, take: np.ndarray, clock: _Bars) -> tuple[list[dict], list[str]]:
    """Where each audio clip of a mixer track lies in the recording and in its file: [{"channel", "file", "from",
    "to" (seconds in the recording), "shift" (file time minus recording time, None if unproven), "match"}], problems."""
    info = fl.info()
    out, problems = [], []
    lo = clock.start
    hi = lo + round((clock.marks[-1] - clock.marks[0]) * clock.ppb)
    for index in _audio_channels(fl):
        if fl.bridge.call("channels.getTargetFxTrack", index, True) != track:
            continue
        ch = fl.channel(index)
        try:
            project, song, stale = _last_save(fl, ch)
            spans = [s for s in _spans(song, index) if s["start"] < hi and s["end"] > lo and s["on"] is not False]
            if not spans:
                continue
            file = _sample(fl, index, (project, song))
            source, rate = _read(file)
        except FLError as e:
            problems.append(str(e))
            continue
        if stale:
            problems.append(f"{ch.name!r}: the playlist is read from the last save, FL has unsaved changes.")
        for s in spans:
            begin = clock.time(1 + max(s["start"], lo) / clock.ppb)
            end = min(clock.time(1 + min(s["end"], hi) / clock.ppb), len(take) / RATE)
            at = max(s["start"], lo)
            if s["source"] is None and s["origin"] is None:
                problems.append(f"{ch.name!r} at bar {clock.bar(begin):g}: no file times, {s['why']}.")
                continue
            # the file's second at the start of the part that plays, minus the recording's
            shift = (fl._seconds(s["origin"], at, info) if s["source"] is None else
                     s["source"] + fl._seconds(s["start"], at, info)) - begin
            match, fix = unison.envelope_match(source, rate, take, RATE, begin + shift, begin, min(end - begin, 30.0))
            row = {"channel": ch.name, "file": str(file), "from": round(begin, 3), "to": round(end, 3), "match": match,
                   "shift": round(shift + fix, 3) if match >= SURE else None}
            if row["shift"] is None:
                problems.append(f"{ch.name!r} at bar {clock.bar(begin):g}: the file does not match the recording (similarity "
                                f"{match}): stretched, replaced, or strongly changed by effects. No file times given.")
            out.append(row)
    return out, problems


def _source(places: list[dict], at: float) -> dict:
    """{"source_time", "file", "channel"} of a moment of the recording; time None where it is not certain."""
    hits = [p for p in places if p["from"] - 0.05 <= at < p["to"]]
    if len(hits) != 1:
        return {"source_time": None, "file": None, "channel": None}
    p = hits[0]
    return {"source_time": None if p["shift"] is None else round(at + p["shift"], 2), "file": p["file"], "channel": p["channel"]}


def _same_take(lead: list[dict], double: list[dict]) -> list[str]:
    """Files of which both sides play mostly the same seconds. Different parts of one long file are two performances."""
    def part(p):
        return p["from"] + p["shift"], p["to"] + p["shift"]
    out = set()
    for a, b in itertools.product(lead, double):
        if a["file"] == b["file"] and None not in (a["shift"], b["shift"]):
            (a0, a1), (b0, b1) = part(a), part(b)
            if min(a1, b1) - max(a0, b0) > .5 * min(a1 - a0, b1 - b0):
                out.add(Path(a["file"]).name)
    return sorted(out)


# ---- lead and double ----

def _intent(intent, clock: _Bars):
    """None, one word for all, or [(from bar, to bar, word)] as a function of the time."""
    words = [intent] if isinstance(intent, str) else [row[2] for row in intent or []]
    if any(w not in unison.INTENTS for w in words):
        raise ValueError(f"intent is one of {list(unison.INTENTS)}, or [(from bar, to bar, one of them), ...]")
    if intent is None or isinstance(intent, str):
        return intent
    return lambda at: next((w for a, b, w in intent if a <= clock.bar(at) < b), None)


def _row(pair: dict, clock: _Bars, places: dict) -> dict:
    """A pair as the answer shows it."""
    out = {"bar": clock.bar(pair["time"]), "song_time": round(pair["time"], 2), "length": pair["length"],
           "verdict": pair["verdict"], "confidence": pair["confidence"], "cents": pair["cents"],
           "lead": pair["lead"]["note"], "lead_midi": round(pair["lead"]["midi"], 2), "lead_db": pair["lead"]["level_db"],
           "double": pair["double"]["note"], "double_midi": round(pair["double"]["midi"], 2),
           "double_db": pair["double"]["level_db"], "late": pair["late"]}
    out["source_time"] = {v: _source(places[v], pair[v]["start"])["source_time"] for v in ("lead", "double")}
    if pair["why"]:
        out["why"] = pair["why"]
    return out


def _center(midi: float, goal: int) -> int:
    """NewTone's CENTER (percent) that brings this one note within 10 cents; 0 when it has to change its semitone."""
    off = abs(midi - goal) * 100
    return 0 if round(midi) != goal or off <= 10 else min(100, round(100 * (1 - 10 / off)))


def _plan(pairs: list[dict], clock: _Bars, places: dict) -> dict[str, list[dict]]:
    """The moves for NewTone, per voice, in song order. The lead only where it is off its own note itself."""
    out: dict[str, list[dict]] = {"lead": [], "double": []}
    for p in pairs:
        for who, least in (("double", 10), ("lead", 25)):
            cents, note = p["moves"][who], p[who]
            if abs(cents) <= least:
                continue
            goal = p["target_midi"] + (12 * p["octaves"] if who == "double" else 0)
            at = _source(places[who], note["start"])
            when = f"{at['source_time']:.2f} s in the file" if at["source_time"] is not None else \
                "place in the file not certain, find it by ear"
            out[who].append({
                "bar": clock.bar(note["start"]), **at, "length": note["length"], "from": note["note"],
                "to": pitchtrack.name(goal), "target_midi": goal, "cents": cents, "center": _center(note["midi"], goal),
                "confidence": p["confidence"],
                "do": f"bar {clock.bar(note['start']):g} ({when}): hold Alt and drag the middle of {note['note']} by "
                      f"{cents:+d} cents to {pitchtrack.name(goal)}; compare before and after, Ctrl+Z undoes it"})
    return out


def _spot(stem: Path, n: int, pair: dict, lead: np.ndarray, double: np.ndarray) -> str:
    """One WAV to judge a place by ear: the lead, the double, then both together."""
    a = max(0, int((min(pair["time"], pair["lead"]["start"]) - 0.5) * RATE))
    b = int((pair["time"] + pair["length"] + 0.5) * RATE)
    gap, m = np.zeros((RATE // 4, 2)), min(len(lead), len(double))
    x, y = lead[a:min(b, m)], double[a:min(b, m)]
    file = stem.with_name(f"{stem.name}-spot{n}.wav")
    sf.write(file, np.concatenate([x, gap, y, gap, x + y]), RATE, subtype="FLOAT")
    return str(file)


def _pitchers(fl, tracks: dict[str, int | None]) -> tuple[dict, list[str]]:
    """What the Pitchers of both voices may correct to, and what differs."""
    from ..fx.pitcher import Pitcher
    found, warnings = {}, []
    for who, index in tracks.items():
        fx = [e for e in fl.track(index).fx if isinstance(e, Pitcher)] if index is not None else []
        if fx:
            found[who] = _pitcher_state(fx[0])
    if len(found) == 2:
        a, b = found["lead"], found["double"]
        if a["allowed"] != b["allowed"]:
            warnings.append(f"The two Pitchers allow different notes: lead {a['allowed']}, double {b['allowed']}.")
        if a["speed"] != b["speed"]:
            warnings.append(f"The two Pitchers correct at different speeds: lead {a['speed']}, double {b['speed']}.")
    return found, warnings


def compare_voices(fl, lead, double, bars, key=None, intent=None, before=None, mix: bool = True) -> dict:
    """See VocalCommands.compare_voices."""
    if key is not None:
        pitchtrack.target(60, key)                             # a typo must not cost three recordings
    clock = _Bars(fl, bars, fl.info())
    wanted = _intent(intent, clock)
    earlier = _earlier(before)
    x, x_file, x_name, x_track = _take(fl, lead, bars)
    y, y_file, y_name, y_track = _take(fl, double, bars)
    files = {"lead": str(x_file), "double": str(y_file)}
    if mix and (x_track is not None or y_track is not None):
        files["mix"] = str(fl.listen(bars, hear=False, offline=False, preroll=1).path)
    found = unison.compare(x, y, RATE, key, wanted)
    if not found["lead"]["notes"] or not found["double"]["notes"]:
        silent = x_name if not found["lead"]["notes"] else y_name
        raise FLError(f"FLLink hears no held note on {silent!r} in this range. Each side must be one single voice. Nothing "
                      "was changed.")
    places, warnings = {"lead": [], "double": []}, []
    for who, track, take in (("lead", x_track, x), ("double", y_track, y)):
        if track is not None:
            places[who], problems = _places(fl, track, bars, take, clock)
            warnings += [f"{who}: {p}" for p in problems]
            if not places[who] and not problems:
                warnings.append(f"{who}: no audio clip of the saved playlist plays into this track here, so there are no "
                                "file times.")
    if same := _same_take(places["lead"], places["double"]):
        warnings.append(f"Lead and double play the same part of one recording ({', '.join(same)}): a second placement of a "
                        "take is no double that was sung on its own.")
    pitchers, differ = _pitchers(fl, {"lead": x_track, "double": y_track})
    warnings += differ

    pairs = found["pairs"]
    by = {v: [p for p in pairs if p["verdict"] == v] for v in ("unison", "detuned", "harmony", "other note", "unclear", "free")}
    for p in by["other note"]:
        warnings.append(f"bar {clock.bar(p['time']):g}: the voices hold different notes, {p['lead']['note']} and "
                        f"{p['double']['note']}. Harmony, phrasing or a wrong correction? Decide by ear.")
    ranked = sorted(by["detuned"] + by["other note"] + by["unclear"], key=unison.weight, reverse=True)
    ranked = sorted(ranked, key=lambda p: p["verdict"] == "unclear")[:SPOTS]             # doubtful ones only as a filler
    stem = paths.session_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-{fl._count:03d}-voices"
    spots = [{**_row(p, clock, places), "file": _spot(stem, n + 1, p, x, y)} for n, p in enumerate(ranked)]
    good = [p for p in by["unison"] if abs(p["cents"]) <= 12 and not p["why"]]
    late = [p for p in pairs if abs(p["late"]) > unison.LATE or abs(p["ends_late"]) > 2 * unison.LATE]
    report = {
        "lead": x_name, "double": y_name, "bars": bars if bars == "full" else list(bars), "key": key,
        "compared": len(pairs), "counts": {v: len(rows) for v, rows in by.items() if rows},
        "double_vs_lead_db": round(found["double"]["level_db"] - found["lead"]["level_db"], 1),
        "listen": spots,
        "control": _row(max(good, key=lambda p: p["length"]), clock, places) if good else None,
        "candidates": [_row(p, clock, places) for p in by["detuned"]],
        "marked": [_row(p, clock, places) for p in by["other note"] + by["unclear"]],
        "timing": [{"bar": clock.bar(p["time"]), "late": p["late"], "ends_late": p["ends_late"]} for p in late],
        "only_in_double": [{"bar": clock.bar(n["start"]), "note": pitchtrack.name(n["midi"])} for n in found["without_partner"]],
        "plan": _plan(by["detuned"], clock, places), "pitchers": pitchers, "warnings": warnings, "files": files}
    if earlier:
        report["compared_with_before"] = _changes(earlier, report, pairs, clock)
    file = stem.with_name(stem.name + ".json")
    file.write_text(json.dumps({**report, "pairs": [_row(p, clock, places) for p in pairs]}, indent=1, ensure_ascii=False),
                    encoding="utf-8")
    report["files"] = {**files, "report": str(file)}
    for k in ("candidates", "marked", "timing", "only_in_double"):
        if len(report[k]) > KEPT:
            report[k], report["more_in_report"] = report[k][:KEPT], True
    return report


def _earlier(before) -> dict | None:
    if before is None:
        return None
    if isinstance(before, dict):
        file = before.get("files", {}).get("report")
        if file is None:
            raise ValueError("before is an earlier answer of fl.compare_voices, or the path of its report file")
        before = file
    try:
        return json.loads(Path(before).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise FLError(f"FLLink cannot read the earlier report {before}: {e}") from None


def _changes(earlier: dict, now: dict, pairs: list[dict], clock: _Bars) -> dict:
    """The earlier candidates measured again, new ones, and both states at equal loudness."""
    if earlier["bars"] != now["bars"]:
        raise ValueError(f"The earlier report is for bars {earlier['bars']}, not {now['bars']}: compare the same bars.")
    rows, old = [], [c["song_time"] for c in earlier["candidates"]]
    for c in earlier["candidates"]:
        near = [p for p in pairs if abs(p["time"] - c["song_time"]) < 0.25]
        p = min(near, key=lambda p: abs(p["time"] - c["song_time"])) if near else None
        rows.append({"bar": c["bar"], "before_cents": c["cents"], "now_cents": p["cents"] if p else None,
                     "fixed": bool(p and p["verdict"] == "unison"), "now": p["verdict"] if p else "not found"})
    fresh = [r for r in now["candidates"] if all(abs(r["song_time"] - t) >= 0.25 for t in old)]
    kept = [p for p in earlier.get("pairs", []) if p["verdict"] == "unison"]
    worse = [{"bar": k["bar"], "before_cents": k["cents"], "now_cents": p["cents"]} for k in kept for p in pairs
             if abs(p["time"] - k["song_time"]) < 0.1 and p["verdict"] == "detuned"]
    out = {"candidates": rows, "fixed": sum(r["fixed"] for r in rows), "new_candidates": fresh, "got_worse": worse, "ab": {}}
    for who, file in now["files"].items():
        was = earlier["files"].get(who)
        if was and Path(was).is_file():
            a, b = (Clip(Path(f), f"{who} {when}", 0, measure(f)) for f, when in ((was, "before"), (file, "after")))
            pair = level_matched([a, b])
            out["ab"][who] = {"before": str(pair[0].path), "after": str(pair[1].path),
                              "difference": difference(a.stats, b.stats)}
    return out


# ---- Pitcher ----

def _pitcher_state(fx) -> dict:
    """What FL shows of a Pitcher. "Bypass All" is only passed on: what its values do is not documented, so
    pitcher_check measures whether the plug-in acts."""
    rows = {r["name"].strip(): r["display"].strip() if r["display"] else None for r in fx.params()}
    mix = fx.fl.bridge.call("mixer.getPluginMixLevel", fx.track.index, fx.slot)
    return {"slot": fx.slot, "slot_mix": round(float(mix), 3), "bypass_all": rows.get("Bypass All"),
            "allowed": fx.allowed(), "speed": rows.get("Correction Speed")}


def _nearest(midi: float, allowed: list[str] | None) -> int:
    if not allowed:
        return round(midi)
    classes = {pitchtrack.NAMES.index(n) for n in allowed}
    return min((n for n in range(round(midi) - 6, round(midi) + 7) if n % 12 in classes), key=lambda n: abs(n - midi))


def pitcher_check(fl, track, bars, slot: int | None = None) -> dict:
    """See VocalCommands.pitcher_check."""
    from ..dynamics import align
    from ..fx.pitcher import Pitcher
    from .deess import _take as before_slot
    t = fl.track(track)
    rack = [e for e in t.fx if isinstance(e, Pitcher) and (slot is None or e.slot == slot)]
    if len(rack) != 1:
        raise ValueError(f"{t.name!r} has {len(rack)} Pitchers{'' if slot is None else f' in slot {slot}'}: "
                         f"{[(e.slot, e.plugin) for e in t.fx]}. Pass slot=, counted from 0, if there are several.")
    fx, clock = rack[0], _Bars(fl, bars, fl.info())
    out = {"track": t.name, "bars": bars if bars == "full" else list(bars), **_pitcher_state(fx),
           "before_it": [e.plugin for e in t.fx if e.slot < fx.slot]}
    if out["slot_mix"] <= 0:
        return {**out, "acts": False, "note": "The slot is at mix 0, so Pitcher does nothing. Nothing was recorded."}
    dry, _ = before_slot(fl, t, bars, fx.slot, bypass=True)
    fx.check_place()
    wet, _ = before_slot(fl, t, bars, fx.slot, bypass=False)
    a, b, _match = align(dry, wet, RATE)
    left = float(np.sqrt(((b - a) ** 2).mean()) / max(np.sqrt((a ** 2).mean()), 1e-9))
    pairs = unison.compare(dry, wet, RATE)["pairs"]             # "lead": as sung, "double": behind Pitcher
    notes, off = [], []
    for p in pairs:
        goal = _nearest(p["double"]["midi"], out["allowed"])
        sure = not any("short" in w or "faint" in w for w in p["why"])
        row = {"bar": clock.bar(p["time"]), "length": p["length"], "sung": p["lead"]["note"], "sung_midi": round(p["lead"]["midi"], 2),
               "now": p["double"]["note"], "now_midi": round(p["double"]["midi"], 2), "moved_cents": p["cents"],
               "off_target_cents": round((p["double"]["midi"] - goal) * 100)}
        notes.append(row)
        if sure:
            off.append(abs(row["off_target_cents"]))
    jumps = [r for r in notes if abs(r["moved_cents"]) >= 80]
    out.update(acts=left > 0.01, notes=notes[:40], off_target_cents=round(float(np.median(off)), 1) if off else None,
               other_note=jumps[:KEPT], noisy=[{"bar": clock.bar(n["time"]), "length": n["length"]}
                                               for n in phrasing.noisy(dry, RATE)][:KEPT])
    warnings = []
    if not out["acts"]:
        warnings.append("With and without Pitcher the track sounds the same: it is bypassed inside or has nothing to do.")
    if out["before_it"]:
        warnings.append(f"Pitcher sits behind {out['before_it']}. It tracks best as the first effect.")
    if jumps:
        warnings.append(f"{len(jumps)} notes were pulled almost a semitone or more. Check them by ear: the key may be "
                        "wrong, or the singer meant the note.")
    if out["noisy"]:
        warnings.append("Loud stretches without a clear pitch: Pitcher guesses there.")
    return {**out, "warnings": warnings}


# ---- the whole vocal ----

ORDER = ("pitch", "eq", "saturation", "compression", "space")
_KINDS = {"pitch": ("pitcher", "newtone", "autotune", "auto-tune", "melodyne"),
          "compression": ("compressor", "maximus", "limiter", "multiband"),
          "eq": ("equo", "parametric eq", "pro-q", " eq", "eq "),
          "saturation": ("soundgoodizer", "overdrive", "waveshaper", "soft clipper", "distructor", "saturn", "emphasizer"),
          "space": ("reeverb", "reverb", "delay", "spaces", "convolver", "echo", "chorus")}


def _kind(plugin: str) -> str | None:
    name = f"{plugin.lower()} "
    return next((k for k, words in _KINDS.items() if any(w in name for w in words)), None)


def chain(fl, track) -> dict:
    """The effects in the order FL runs them, and which stand elsewhere than pitch, EQ, saturation, compression, space."""
    from ..tap import TAPS
    rack = [s for s in fl.bridge.call("link.slots", track.index) if s["plugin"] not in TAPS]
    rows = [{"slot": s["slot"], "plugin": s["plugin"], "kind": _kind(s["plugin"]), "slot_mix": s["mix"]} for s in rack]
    known = [r for r in rows if r["kind"] and (r["slot_mix"] is None or r["slot_mix"] > 0)]
    wrong = [f"{b['plugin']} (slot {b['slot']}) runs after {a['plugin']} (slot {a['slot']})" for i, a in enumerate(known)
             for b in known[i + 1: i + 2] if ORDER.index(b["kind"]) < ORDER.index(a["kind"])]
    return {"runs": rows, "usual_order": list(ORDER), "differs": wrong}


def _squeeze(fl, t, bars, rack: list) -> list[dict]:
    """How much each compressor takes away, per band, apart from what happens to the whole level."""
    from .. import dynamics
    out = []
    for fx in rack:
        off = "compression" if hasattr(fx, "compression_off") else None
        row: dict = {"slot": fx.slot, "plugin": fx.plugin}
        try:
            r = dynamics.measure(fl, t.index, fx.slot, bars, off=off)
        except ValueError as e:                                # at mix 0, or no band compresses
            out.append({**row, "note": str(e)})
            continue
        def short(s):
            return {"mean_db": s["mean_reduction_db"], "most_db": s["max_reduction_db"], "at_bar": s["max_at_bar"]}
        out.append({**row, "compared_with": r["compared_with"],
                    "bands": {n: {"hz": s["hz"], **short(s)} for n, s in r["summary"].items() if n != "total"},
                    "whole_level": short(r["summary"]["total"]), "timeline": r["files"]["svg"],
                    **({"warning": r["warning"]} if "warning" in r else {})})
    return out


def vocal_check(fl, track, bars, double=None, key=None, intent=None, compression: bool = True) -> dict:
    """See VocalCommands.vocal_check."""
    from ..fx.pitcher import Pitcher
    t = fl.track(track)
    if t.index == 0:
        raise ValueError("Name the vocal's own mixer track, not the master.")
    if key is not None:
        pitchtrack.target(60, key)
    clock = _Bars(fl, bars, fl.info())
    x, file, _, _ = _take(fl, t.index, bars)
    level, sharp = phrasing.find(x, RATE), sibilance.find(x, RATE)

    def placed(rows):
        return [{"bar": clock.bar(r["time"]), **{k: v for k, v in r.items() if k not in ("time", "level_db")}} for r in rows][:KEPT]
    tuned = pitchtrack.tuning(x, RATE, key)
    loud = [s for s in sharp["sibilants"] if s["vs_voice_db"] > -3]
    out: dict = {
        "track": t.name, "bars": bars if bars == "full" else list(bars), "chain": chain(fl, t),
        "level": {k: placed(level[k]) for k in ("uneven", "endings", "breaths")} | {"phrases": len(level["phrases"])},
        "sibilance": {"found": sharp["found"], "loudest_vs_voice_db": sharp["loudest_vs_voice_db"], "sharp": placed(loud)},
        "pitch": {"off_cents": tuned["off_cents"], "keys": tuned["keys"], "worst": [
            {"bar": clock.bar(n["start"]), "note": n["note"], "cents": n["cents"], "target": n["target"], "steady": n["steady"]}
            for n in tuned["worst"]]},
        "files": {"solo": str(file)}}
    pitchers = [e for e in t.fx if isinstance(e, Pitcher)]
    if pitchers:
        out["pitcher"] = pitcher_check(fl, t.index, bars, pitchers[0].slot)
    squeezers = [e for e in t.fx if _kind(e.plugin) == "compression"]
    if compression and squeezers:
        out["compression"] = _squeeze(fl, t, bars, squeezers)
    if double is not None:
        out["double"] = compare_voices(fl, t.index, double, bars, key, intent)
    out["next"] = _next(out, bool(loud))
    return out


def _next(r: dict, sharp: bool) -> list[str]:
    """What to look at first, in the order it should be done: source before level, level before compression."""
    steps = []
    d = r.get("double")
    if d and d["listen"]:
        s = d["listen"][0]
        steps.append(f"Pitch first: listen to {len(d['listen'])} places (double.listen), starting at bar {s['bar']:g}. "
                     f"Correct only what double.plan names ({len(d['plan']['double']) + len(d['plan']['lead'])} notes).")
    if r["level"]["uneven"] or r["level"]["breaths"] or r["level"]["endings"]:
        steps.append(f"Even the level before the compressor with clip gain or volume automation, which can be undone: "
                     f"{len(r['level']['uneven'])} phrases, {len(r['level']['endings'])} word endings, "
                     f"{len(r['level']['breaths'])} breaths.")
    for c in r.get("compression", []):
        if c.get("whole_level", {}).get("most_db") is not None and c["whole_level"]["most_db"] < -10:
            steps.append(f"{c['plugin']} (slot {c['slot']}) takes away up to {-c['whole_level']['most_db']:g} dB at bar "
                         f"{c['whole_level']['at_bar']:g}: listen there with and without it.")
    if sharp:
        steps.append("Sharp S sounds as loud as the singing: fl.deess on the bars listed under sibilance, then listen.")
    if r["chain"]["differs"]:
        steps.append("The effects run in another order than usual (chain.differs). Scripts cannot move them; tell the user "
                     "instead of working around it.")
    return steps or ["Nothing stands out in this range. Judge it by ear in the mix."]


class VocalCommands:
    def compare_voices(self, lead, double, bars: tuple[float, float] | str, key: str | None = None, intent=None,
                       before: dict | str | Path | None = None, mix: bool = True) -> dict:
        """Compare a double (or a second voice) with its lead, note by note, and plan the correction. Changes and saves
        nothing. lead, double: mixer tracks, recorded solo in `bars` in real time (and the mix, mix=False skips it), or
        recordings/files of these bars.
        intent: "unison", "harmony", "free" (no pitch judgement), or [(41, 43, "unison"), (43, 45, "harmony")] in bars;
        without it FLLink guesses and only calls a clear, steady note 25..150 cents off a mistake.
        {"listen": up to 3 places to hear, each with a WAV (lead, double, both), "control": a place in tune,
        "candidates", "marked" (doubtful or another note: decide by ear), "timing" (seconds the double is late),
        "plan": {"lead", "double"}: moves for NewTone with bar, file time ("source_time", None if not certain) and cents,
        "warnings", "files", "counts"}. Correct with fl.newtone(channel, plan=r["plan"]["double"], bars=...), then call
        this again with before=r: it measures the same places and gives before/after files at equal loudness."""
        return compare_voices(self, lead, double, bars, key, intent, before, mix)

    def pitcher_check(self, track, bars: tuple[float, float] | str, slot: int | None = None) -> dict:
        """What the track's Pitcher really does in `bars`: two solo passes, with it and at slot mix 0 (put back).
        {"acts" (does it change the sound at all), "allowed" notes, "speed", "slot_mix", "bypass_all" (as FL shows it),
        "notes": sung and corrected pitch of each note, "other_note": pulled 80 cents or more, "noisy": loud places
        without a clear pitch, "warnings"}. Changes no setting."""
        return pitcher_check(self, track, bars, slot)

    def vocal_check(self, track, bars: tuple[float, float] | str, double=None, key: str | None = None, intent=None,
                    compression: bool = True) -> dict:
        """Look at a vocal track before mixing it: effect order, uneven phrases, dropping word endings, loud breaths,
        sibilants, pitch, what Pitcher does, how much each compressor takes away per band and in total, and with double=
        the comparison of fl.compare_voices. Real-time passes: 1, +2 for Pitcher, +2 per compressor
        (compression=False skips them), +3 for a double; so take one phrase or a hook. Changes and saves nothing.
        "next" lists what to do first."""
        return vocal_check(self, track, bars, double, key, intent, compression)
