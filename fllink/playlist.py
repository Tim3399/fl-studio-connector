"""The arrangement, read only: which pattern lies where on the playlist, checked against the bars the pattern names
promise ("Drums Verse @ 17"), and why a channel stays silent at a bar.

FL's script API cannot read playlist clips, so the clips come from the saved project file (.flp). Every answer says
where its data comes from: "saved file" (with its time and whether FL holds unsaved changes) or "live" (FL's API
now). Nothing here changes the project or the file.
"""
from __future__ import annotations

import itertools
import re
import time
from pathlib import Path

from . import score
from .bridge import FLError

# "Drums Verse @ 17", "Bass @17, 33", "Hook @ bar 49", "Lead @ Takt 9 + 25"
_AT = re.compile(r"@\s*((?:(?:bar|takt|t)\s*)?\d+(?:\.\d+)?(?:\s*[,+&/]\s*(?:(?:bar|takt|t)\s*)?\d+(?:\.\d+)?)*)", re.I)


def promised_bars(name: str) -> list[float]:
    """The bars a pattern name promises: "Drums Verse @ 17, 33" -> [17.0, 33.0]; no "@" -> []."""
    m = _AT.search(name or "")
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", m[1])] if m else []


def _source(fl, file) -> tuple[Path, dict]:
    if file is None:
        try:
            file, unsaved = fl._project_file()
        except ValueError as e:
            raise FLError(f"FLLink cannot find the saved project file: {e}") from None
    else:
        file, unsaved = Path(file), False
    file = Path(file)
    if not file.is_file():
        raise FLError(f"{file} does not exist. Save the project first (fl.save()).")
    saved = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(file.stat().st_mtime))
    src = {"kind": "saved file", "file": str(file), "saved": saved, "unsaved_changes": bool(unsaved)}
    if unsaved:
        src["note"] = ("FL holds changes that are not saved yet; this is the arrangement of the last save. "
                       "fl.save() first to check the current state.")
    return file, src


def _warning(src: dict) -> dict:
    """A plain warning as the FIRST key when FL holds unsaved changes (TR: a model and a person both missed
    source.unsaved_changes and took the last save for the playlist they saw)."""
    return {"warning": "UNSAVED CHANGES: this is the playlist of the LAST SAVE, not what FL shows now. Run fl.save() "
                       "and read again."} if src.get("unsaved_changes") else {}


def arrangement(fl, file=None) -> dict:
    """{"source", "beats_per_bar", "time_signature", "markers": [{"bar", "name"}], "clips": [{"track", "track_name", "bar", "bars", "pattern", "name", "channels"}]}
    from the saved file, sorted by bar and track. Channel and audio clips have "channel" instead of "pattern";
    "cut_bars" is there when the clip's beginning is cut off. A cut audio clip also has "source_ms" (first and last
    moment of its recording that it plays); "cut_unknown" says why its place in bars is not certain (stretched, tempo
    changes). "track_on": the playlist track's switch in the saved file (False: the clip lies there but is silent, None:
    not readable); "tracks_off" lists the switched-off tracks that hold clips. That is not the mute of a single clip
    (not readable) nor of a channel or mixer track. Audio clips name their recording in "sample": two clips of one
    recording are one performance, not a double.
    Track names are live (FL's API), the rest is the saved file. With several "arrangements" it is the first one."""
    file, src = _source(fl, file)
    song = score.read_flp(file)
    if song.warnings:
        src["warnings"] = list(song.warnings)
    per_bar = song.beats_per_bar * song.ppq
    try:
        live = fl.bridge.call("link.project")
        track_names = {t: n for t, n, _ in live["playlist"]}
    except FLError:
        track_names = {}
    out = []
    for c in song.clips:
        row = {"track": c["track"], "track_name": track_names.get(c["track"], f"Track {c['track']}"),
               "bar": round(c["start"] / per_bar + 1, 4), "bars": round(c["length"] / per_bar, 4),
               "track_on": song.lanes.get(c["track"])}
        cut = c["cut"] if c["cut"] is not None else (c["cut_beats"] or 0) * song.ppq
        if cut:
            row["cut_bars"] = round(cut / per_bar, 4)
        if "source_ms" in c:
            row["source_ms"] = [None if v is None else round(v, 4) for v in c["source_ms"]]
        if "cut_unknown" in c:
            row["cut_unknown"] = c["cut_unknown"]
        if c["pattern"] is not None:
            p = song.patterns.get(c["pattern"], {"name": f"Pattern {c['pattern']}", "notes": []})
            chans = sorted({n[1] for n in p["notes"]})
            row.update(pattern=c["pattern"], name=p["name"],
                       channels=[song.channels.get(ch, {}).get("name") or f"Channel {ch}" for ch in chans])
        else:
            row.update(channel=c["channel"],
                       name=song.channels.get(c["channel"], {}).get("name") or f"Channel {c['channel']}")
            if sample := song.channels.get(c["channel"], {}).get("sample"):
                row["sample"] = re.split(r"[\\/]", sample)[-1]
        out.append(row)
    out.sort(key=lambda r: (r["bar"], r["track"]))
    marks = [{"bar": round(m["tick"] / per_bar + 1, 4), "name": m["name"],
              **({"time_signature": "/".join(map(str, m["signature"]))} if m["signature"] else {})} for m in song.markers]
    return {**_warning(src), "source": src, "arrangements": song.arrangements, "beats_per_bar": song.beats_per_bar, "time_signature": "/".join(map(str, song.time_signature)),
            "markers": sorted(marks, key=lambda m: m["bar"]), "tracks_off": sorted({c["track"] for c in out if c["track_on"] is False}),
            "clips": out}


def check(fl, file=None) -> dict:
    """Compare the playlist with the bars that pattern names promise ("@ 17"). Per pattern: promised bars, bars it
    really starts at, missing and extra placements, with its channels. Also clips that overlap on one track.
    {"source", "ok", "checked", "problems": [text], "patterns": [...]}. Reads only."""
    a = arrangement(fl, file)
    by_pattern: dict[int, list[dict]] = {}
    for c in a["clips"]:
        if "pattern" in c:
            by_pattern.setdefault(c["pattern"], []).append(c)
    names = {}
    try:
        names = {n: name for n, name, _ in fl.bridge.call("link.project")["patterns"]}
    except FLError:
        pass  # without FL's names the saved file's names are used
    song_names = {c["pattern"]: c["name"] for c in a["clips"] if "pattern" in c}
    rows, problems = [], []
    for number in sorted(set(names) | set(song_names)):
        name = song_names.get(number) or names.get(number, "")
        want = promised_bars(name)
        clips = by_pattern.get(number, [])
        if not want:
            continue
        have = sorted(c["bar"] for c in clips)
        missing = [b for b in want if not any(abs(h - b) < 1e-3 for h in have)]
        extra = [h for h in have if not any(abs(h - b) < 1e-3 for b in want)]
        channels = sorted({ch for c in clips for ch in c.get("channels", [])})
        rows.append({"pattern": number, "name": name, "promised": want, "found": have, "missing": missing,
                     "extra": extra, "channels": channels, "tracks": sorted({c["track"] for c in clips})})
        if (live_name := names.get(number)) and live_name != name:
            problems.append(f"Pattern {number} is named {live_name!r} in FL but {name!r} in the saved file.")
        for b in missing:
            problems.append(f"{name!r} should start at bar {b:g} but no clip of it starts there"
                            + (f" (it starts at {', '.join(f'{h:g}' for h in have)})." if have else
                               " (it is not on the playlist at all)."))
        for h in extra:
            problems.append(f"{name!r} also starts at bar {h:g}, which its name does not promise.")
    per_track: dict[int, list[dict]] = {}
    for c in a["clips"]:
        per_track.setdefault(c["track"], []).append(c)
    for track, clips in sorted(per_track.items()):
        clips.sort(key=lambda c: c["bar"])
        for x, y in itertools.pairwise(clips):
            if y["bar"] < x["bar"] + x["bars"] - 1e-3:
                problems.append(f"Track {track} ({x['track_name']}): {x['name']!r} at bar {x['bar']:g} overlaps "
                                f"{y['name']!r} at bar {y['bar']:g}.")
    return {**_warning(a["source"]), "source": a["source"], "ok": not problems, "checked": len(rows), "problems": problems, "patterns": rows}


def why_silent(fl, channel, bar: float, file=None) -> dict:
    """Why does `channel` not sound at `bar`? Walks the chain and stops at the first break: notes of the channel in
    a clip at that bar (saved file), the clip's playlist track muted, the channel muted, its mixer track muted or
    silent, the mixer track's way to the master. {"source", "channel", "bar", "steps": [{"check", "ok", "detail",
    "data"}], "first_problem"}. Reads only."""
    ch = fl.channel(channel)
    b = fl.bridge
    file, src = _source(fl, file)
    song = score.read_flp(file)
    per_bar = song.beats_per_bar * song.ppq
    at = (bar - 1) * per_bar
    steps = []

    def step(check_, ok, detail, data):
        steps.append({"check": check_, "ok": ok, "detail": detail, "data": data})
        return ok

    hits, covering = [], []
    for c in song.clips:
        if c["pattern"] is None or not c["start"] <= at < c["start"] + c["length"]:
            continue
        notes = [n for n in song.patterns.get(c["pattern"], {"notes": []})["notes"] if n[1] == ch.index]
        covering.append(c)
        cut = c["cut"] if c["cut"] is not None else round((c["cut_beats"] or 0) * song.ppq)
        bar_lo, bar_hi = at, at + per_bar
        for tick, _, length, _, _, muted in notes:
            start = c["start"] + tick - cut
            if not muted and start < bar_hi and start + length > bar_lo and c["start"] <= start < c["start"] + c["length"]:
                hits.append(c)
                break
    ok = step("notes", bool(hits),
              f"{len(hits)} clip(s) play notes of {ch.name!r} in bar {bar:g}" if hits else
              f"No clip plays a note of {ch.name!r} in bar {bar:g} ({len(covering)} pattern clip(s) cover the bar, "
              "none with an unmuted note of this channel there). Fix the arrangement or the pattern's notes.",
              {"clips": [{"track": c["track"], "pattern": c["pattern"],
                          "name": song.patterns.get(c["pattern"], {}).get("name")} for c in covering]})
    if ok:
        muted = [c["track"] for c in hits if b.call("playlist.isTrackMuted", c["track"])]
        ok = step("playlist track", len(muted) < len(hits),
                  "playing on an unmuted playlist track" if len(muted) < len(hits) else
                  f"Every clip with its notes lies on a muted playlist track: {muted}.", {"muted_tracks": muted})
    if ok:
        mute = bool(b.call("channels.isChannelMuted", ch.index, True))
        ok = step("channel", not mute, f"Channel {ch.name!r} is muted in the channel rack." if mute else
                  "channel not muted", {"muted": mute})
    if ok:
        target = b.call("channels.getTargetFxTrack", ch.index, True)
        tmute, vol = b.batch([("mixer.isTrackMuted", [target]), ("mixer.getTrackVolume", [target])])
        ok = step("mixer track", not tmute and vol > 0,
                  f"Mixer track {target} is muted." if tmute else
                  f"Mixer track {target}'s fader is at 0." if vol <= 0 else f"feeds mixer track {target}, unmuted",
                  {"track": target, "muted": bool(tmute), "volume": vol})
        if ok and target:
            routes = b.batch([("mixer.getRouteSendActive", [target, d]) for d in range(b.call("mixer.trackCount"))])
            sends = [d for d, on in enumerate(routes) if on and d != target]
            step("route", bool(sends), f"mixer track {target} sends to {sends}" if sends else
                 f"Mixer track {target} is routed nowhere, not even to the master.", {"sends": sends})
    first = next((s for s in steps if not s["ok"]), None)
    return {**_warning(src), "source": {**src, "live": "playlist track mute, channel, mixer and routes are read from FL now"},
            "channel": ch.name, "bar": bar, "steps": steps,
            "first_problem": first["detail"] if first else None}
