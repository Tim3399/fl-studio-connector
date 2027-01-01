"""The notes that really play in a range: read from the saved project (.flp) or a MIDI file.

Scripts cannot see which pattern lies where on the playlist. The project file holds it, so this
works without FL and only ever reads.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


@dataclass
class Song:
    ppq: int
    beats_per_bar: float = 4.0
    channels: dict[int, dict] = field(default_factory=dict)      # index -> {"name", "mixer"}
    patterns: dict[int, dict] = field(default_factory=dict)      # number -> {"name", "notes"}
    clips: list[dict] = field(default_factory=list)
    markers: list[dict] = field(default_factory=list)            # first arrangement: {"tick", "name", "signature"}
    arrangements: int = 1                                        # clips and markers are the first one's
    time_signature: tuple[int, int] = (4, 4)
    tempo: float | None = None                                   # BPM saved with the project, not its automation
    lanes: dict[int, bool | None] = field(default_factory=dict)  # playlist track -> switched on? None: not readable
    warnings: list[str] = field(default_factory=list)


def _events(data: bytes):
    at = 0
    while at < len(data):
        key = kind = data[at]
        at += 1
        if key == 172:                                           # FL 2026: a longer event number follows
            key, kind = 256 + int.from_bytes(data[at: at + 3], "little"), data[at + 3]
            at += 4
        if kind < 192:
            size = 1 << kind // 64
        else:
            size = shift = 0
            while True:
                byte = data[at]
                at += 1
                size |= (byte & 127) << shift
                shift += 7
                if byte < 128:
                    break
        if at + size > len(data):
            raise ValueError("Project file is incomplete")
        yield key, data[at: at + size]
        at += size


def _cut(raw: bytes, p: int, channel: bool) -> dict:
    """What the two numbers at byte 24 say about the clip's cut-off beginning. Pattern clips: ticks in new files, float
    beats (-1 = none) in old ones. Channel clips: floats, for audio the first and last moment of the file the clip
    plays, in milliseconds, -1 for both if nothing is cut (FL 26.1.6, 1 Jan 2027). read_flp turns those into ticks."""
    whole, = struct.unpack_from("<I", raw, p + 24)
    a, b = struct.unpack_from("<ff", raw, p + 24)
    if whole < 1 << 28:
        return {"cut": whole, "cut_beats": None}
    if not channel:
        return {"cut": None, "cut_beats": max(0.0, a)}
    if not a > 0:                                                # -1, also nan
        return {"cut": 0, "cut_beats": None}
    return {"cut": None, "cut_beats": None, "source": (a, b if b > a else None)}


def _place_audio(song: Song, kinds: dict[int, int]) -> None:
    """Cut-off beginnings of channel clips in ticks, where the file proves them: the part of the recording the clip
    plays must be as long as the clip at the saved tempo. Else the clip is stretched or the tempo changes, and
    "cut" stays None with the reason in "cut_unknown". "source_ms" keeps the file's own times."""
    for c in song.clips:
        source = c.pop("source", None)
        if source is None:
            continue
        (a, b), why = source, ""
        if kinds.get(c["channel"]) == 5:                         # pyflp ChannelType.Automation
            c["cut_unknown"] = "an automation clip: the unit of its offset is not known"
            continue
        if b is None:
            why = "the file gives no end of the part it plays"
        elif abs((b - a) * song.ppq - c["length"]) <= 2 + .002 * c["length"]:
            c["cut"] = round(a * song.ppq)                       # old files: beats
            continue
        elif not song.tempo:
            why = "the file names no tempo"
        else:
            per_ms = song.tempo * song.ppq / 60000
            if abs((b - a) * per_ms - c["length"]) <= 2 + .002 * c["length"]:
                c["cut"] = round(a * per_ms)
            else:
                why = (f"it plays {(b - a) / 1000:.2f} s of the recording in {c['length'] / per_ms / 1000:.2f} s at "
                       f"{song.tempo:g} BPM: stretched, or the tempo changes")
        c["source_ms"] = (a, b)
        if why:
            c["cut_unknown"] = why


def _clips(raw: bytes) -> list[dict]:
    """Records of 32 to 88 bytes depending on the FL version; each has 20480 at byte 4."""
    stride = next((s for s in range(32, 257, 4) if len(raw) % s == 0 and
                   all(raw[p + 4: p + 6] == b"\x00\x50" for p in range(0, len(raw), s))), None)
    if stride is None:
        raise ValueError("Unknown format of the playlist clips")
    out = []
    for p in range(0, len(raw), stride):
        start, _, item, length, row = struct.unpack_from("<IHHIH", raw, p)
        out.append({"start": start, "length": length, "pattern": item - 20480 if item > 20480 else None,
                    "channel": None if item > 20480 else item, "track": 500 - row,
                    **_cut(raw, p, item <= 20480)})
    return out


def read_flp(path: str | Path) -> Song:
    data = Path(path).read_bytes()
    if data[:4] != b"FLhd" or data[14:18] != b"FLdt":
        raise ValueError(f"{path} is not an FL project file")
    song = Song(ppq=struct.unpack_from("<H", data, 12)[0])
    wide, channel, pattern, arrangement, header, first = False, None, None, 0, {}, None
    kinds, at = {}, None                                         # channel -> pyflp ChannelType; the channel being read

    def text(raw):
        return raw.decode("utf-16-le" if wide else "cp1252", "replace").rstrip("\0")

    for key, raw in _events(data[22:]):
        number = int.from_bytes(raw, "little") if len(raw) <= 4 else 0
        if key == 199:
            wide = tuple(int(n) for n in re.findall(rb"\d+", raw)[:2]) >= (11, 5)
        elif key in (17, 18, 35) and key not in header and channel is None:
            header[key] = number
        elif key == 156:                                          # pyflp ProjectID.Tempo
            song.tempo = number / 1000 or None
        elif key == 21 and channel is not None:                   # pyflp ChannelID.Type
            kinds[at] = number
        elif key == 64:
            at = number
            channel, pattern = song.channels.setdefault(number, {"name": "", "mixer": None}), None
        elif key == 65:
            pattern, channel = song.patterns.setdefault(number, {"name": f"Pattern {number}", "notes": []}), None
        elif key in (192, 203) and channel is not None:
            channel["name"] = text(raw)
        elif key == 201 and channel is not None:
            channel["name"] = channel["name"] or text(raw)
        elif key == 196 and channel is not None:                  # pyflp ChannelID.SamplePath
            channel["sample"] = text(raw)
        elif key in (22, 104) and channel is not None:
            channel["mixer"] = int.from_bytes(raw, "little", signed=True)
        elif key == 193 and pattern is not None:
            pattern["name"] = text(raw)
        elif key == 223 and pattern is not None:                  # pyflp PatternID.Controllers: recorded automation
            pattern["events"] = raw
        elif key == 224 and pattern is not None and len(raw) % 24 == 0:
            pattern["raw"] = raw                                  # every note property, to compare whole patterns
            for p in range(0, len(raw), 24):
                tick, flags, ch, length, pitch = struct.unpack_from("<IHHIH", raw, p)
                pattern["notes"].append((tick, ch, length, pitch, round(raw[p + 21] / 128, 2), bool(flags & 0x8000)))
        elif key == 99:
            arrangement, channel, pattern = number, None, None
            song.arrangements += first is not None
            first = number if first is None else first
        elif key == 148 and first is not None and arrangement == first:
            signature = number >= 0x08000000                     # pyflp TimeMarkerType.Signature
            song.markers.append({"tick": number - 0x08000000 if signature else number, "name": "",
                                 "signature": None if not signature else [4, 4]})
        elif key == 205 and song.markers and first is not None and arrangement == first:
            song.markers[-1]["name"] = text(raw)
        elif key in (33, 34) and first is not None and arrangement == first and song.markers and song.markers[-1]["signature"]:
            song.markers[-1]["signature"][key - 33] = number
        elif key == 233:
            channel = pattern = None
            if (first is None or arrangement == first) and not song.clips and raw:
                try:
                    song.clips = _clips(raw)
                except ValueError as e:
                    song.warnings.append(str(e))
        elif key == 236:
            channel = pattern = None
        elif key == 238 and len(raw) >= 4 and first is not None and arrangement == first:      # pyflp TrackID.Data
            on = raw[12] if len(raw) > 12 else None
            song.lanes[int.from_bytes(raw[:4], "little")] = bool(on) if on in (0, 1) else None
    _place_audio(song, kinds)
    if header.get(17) and header.get(18):
        song.time_signature = (header[17], header[18])
        song.beats_per_bar = header[17] * 4 / header[18] if header.get(35) == 1 else header[17] * header[18] / 4
    return song


def read_midi(path: str | Path) -> Song:
    """Each MIDI track becomes a channel with one clip from the start."""
    import mido
    mid = mido.MidiFile(str(path))
    song = Song(ppq=mid.ticks_per_beat)
    for index, track in enumerate(mid.tracks):
        now, held, notes = 0, {}, []
        for m in track:
            now += m.time
            if m.type == "time_signature" and index == 0:
                song.beats_per_bar = m.numerator * 4 / m.denominator
            if m.type == "note_on" and m.velocity:
                held.setdefault((m.channel, m.note), []).append((now, m.velocity))
            elif m.type in ("note_on", "note_off") and held.get((m.channel, m.note)):
                start, velocity = held[m.channel, m.note].pop(0)
                notes.append((start, index, now - start, m.note, round(velocity / 127, 2), False))
        if notes:
            song.channels[index] = {"name": track.name or f"Track {index + 1}", "mixer": None}
            song.patterns[index + 1] = {"name": track.name, "notes": sorted(notes)}
            song.clips.append({"start": 0, "length": now + 1, "pattern": index + 1, "channel": None, "track": index + 1,
                               "cut": 0, "cut_beats": None})
    return song


def read(path: str | Path) -> Song:
    return read_midi(path) if Path(path).suffix.lower() in (".mid", ".midi") else read_flp(path)


@dataclass
class Notes:
    """What plays in a range. Printing it gives the text the model gets."""
    file: Path
    parts: list[dict]
    beats_per_bar: float
    warnings: list[str]

    def __str__(self):
        head = f"Notes from {self.file.name}. Lines: bar.beat: notes length velocity. Length in beats, C5 = MIDI 60, x = one fixed pitch."
        return "\n".join([head, *(f"Note: {w}" for w in self.warnings), as_text(self.parts, self.beats_per_bar) or "No notes in this range."])

    __repr__ = __str__


def load(path: str | Path, bars="full") -> Notes:
    song = read(path)
    first, last = (1, None) if bars == "full" else bars
    warnings = list(song.warnings)
    if not song.clips and any(p["notes"] for p in song.patterns.values()):
        warnings.append("The playlist holds no clips, so nothing plays in song mode.")
    off = sorted({c["track"] for c in song.clips if c["pattern"] is not None and song.lanes.get(c["track"]) is False})
    if off:
        warnings.append(f"Playlist track(s) {', '.join(map(str, off))} are switched off in the saved file. Their notes are "
                        "listed here but do not sound.")
    return Notes(Path(path), notes_between(song, first, last), song.beats_per_bar, warnings)


def find_project(title: str, folders: list[Path], files: list[Path] | None = None) -> Path | None:
    """The saved file of the project whose name FL shows in its window title, from `files` (such as FL's recent
    files) or the .flp files below `folders`."""
    best = None
    for f in files or ():
        if re.search(rf"(?<!\w){re.escape(f.stem)}(?!\w)", title, re.I) and (best is None or len(f.stem) > len(best.stem)):
            best = f
    if best is not None:
        return best
    for folder in folders:
        for f in folder.rglob("*.flp") if folder.is_dir() else ():
            if "Backup" in f.parts or not re.search(rf"(?<!\w){re.escape(f.stem)}(?!\w)", title, re.I):
                continue
            key = (len(f.stem), f.stat().st_mtime)
            if best is None or key > best[0]:
                best = (key, f)
    return best[1] if best else None


def notes_between(song: Song, first_bar: float, last_bar: float | None) -> list[dict]:
    """Notes sounding in the range, per channel, as (start, pitch, length, velocity). Times are beats from bar 1.
    Muted notes are left out. Muted clips cannot be told apart and are included."""
    per_bar = song.beats_per_bar * song.ppq
    lo, hi = (first_bar - 1) * per_bar, float("inf") if last_bar is None else (last_bar - 1) * per_bar
    rows: dict[int, set] = {}
    for clip in song.clips:
        if clip["pattern"] is None:
            continue
        cut = clip["cut"] if clip["cut"] is not None else round(clip["cut_beats"] * song.ppq)
        for tick, ch, length, pitch, velocity, muted in song.patterns.get(clip["pattern"], {"notes": []})["notes"]:
            start, end = clip["start"] + tick - cut, clip["start"] + clip["length"]
            if muted or start < clip["start"] or start >= end:
                continue
            length = min(length, end - start)
            if start < hi and (start >= lo or start + length > lo):
                rows.setdefault(ch, set()).add((start / song.ppq, pitch, length / song.ppq, velocity))
    out = []
    for ch, notes in sorted(rows.items()):
        info = song.channels.get(ch, {})
        out.append({"channel": info.get("name") or f"Channel {ch}", "mixer": info.get("mixer"), "notes": sorted(notes)})
    return out


def as_text(parts: list[dict], beats_per_bar: float, limit: int = 6000) -> str:
    """Compact for a language model: one line per onset, 'bar.beat: notes length velocity'.
    Each channel gets at most `limit` characters."""
    lines = []
    for part in parts:
        pitches = {n[1] for n in part["notes"]}
        where = f", mixer track {part['mixer']}" if (part["mixer"] or -1) >= 0 else ""
        lines.append(f"## {part['channel']}{where}: {len(part['notes'])} notes")
        groups: dict[float, list] = {}
        for start, pitch, length, velocity in part["notes"]:
            groups.setdefault(start, []).append((pitch, length, velocity))
        used = 0
        for n, (start, notes) in enumerate(groups.items()):
            bar, beat = divmod(start, beats_per_bar)
            names = "x" if len(pitches) == 1 else "+".join(f"{NAMES[p % 12]}{p // 12}" for p, _, _ in notes)
            length, velocity = max(x[1] for x in notes), max(x[2] for x in notes)
            line = f"{int(bar) + 1}.{round(beat + 1, 3):g}: {names} " + (f"{round(length, 3):g}" if length else "step") + f" v{velocity:g}"
            used += len(line) + 1
            if used > limit:
                lines.append(f"... {len(groups) - n} more onsets")
                break
            lines.append(line)
    return "\n".join(lines)
