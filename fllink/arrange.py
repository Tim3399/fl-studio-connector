"""Names, colours, notes and the playlist."""
from __future__ import annotations

import json
import re
import sys
import time
import uuid

from . import hotkey
from .bridge import FLError
from .platforms import current as platform

NOTES_VERSION = 4                # FLLinkNotes.pyscript this FLLink needs (v4 checks the channel's steps)

COLORS = {"red": 0xE5484D, "orange": 0xF2802B, "yellow": 0xF5D90A, "green": 0x46A758, "teal": 0x12A594, "blue": 0x3E7BFA,
          "purple": 0x8E4EC6, "pink": 0xE93D82, "brown": 0xA07553, "gray": 0x7E868C, "white": 0xF0F0F0, "black": 0x1C1C1C}
# German names keep working for scripts written against FLLink 0.5
COLORS |= dict(zip(("rot", "orange", "gelb", "grün", "türkis", "blau", "lila", "pink", "braun", "grau", "weiß", "schwarz"),
                   list(COLORS.values())))
_PITCH = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11, "h": 11}


def color(value) -> int:
    """'#ff8800', 'orange', (255, 136, 0) -> FL's 0xRRGGBB."""
    if isinstance(value, (tuple, list)) and len(value) == 3 and all(0 <= v <= 255 for v in value):
        return int(value[0]) << 16 | int(value[1]) << 8 | int(value[2])
    if isinstance(value, str):
        if value.lower() in COLORS:
            return COLORS[value.lower()]
        if re.fullmatch(r"#?[0-9a-fA-F]{6}", value):
            return int(value.lstrip("#"), 16)
    raise ValueError(f"Color {value!r}: '#RRGGBB', (r, g, b) or a name from {sorted(COLORS)}")


def pitch(value: int | str) -> int:
    """60 or 'C5', named as in FL's piano roll (C5 = MIDI 60)."""
    if isinstance(value, str):
        m = re.fullmatch(r"([a-hA-H])([#b]*)(\d+)", value.strip())
        if not m:
            raise ValueError(f"Note {value!r}: expected for example 'C5', 'F#4' or a MIDI number")
        value = _PITCH[m[1].lower()] + m[2].count("#") - m[2].count("b") + 12 * int(m[3])
    if not 0 <= value <= 131:
        raise ValueError(f"Pitch {value} is outside 0 to 131")
    return int(value)


def note(row) -> dict:
    """(pitch, start, length[, velocity]) or a dict as read() returns it. Times in beats, start 0 = pattern start."""
    if not isinstance(row, dict):
        row = dict(zip(("pitch", "start", "length", "velocity"), row))
    row = {**row, "pitch": pitch(row["pitch"])}
    if row["start"] < 0 or row["length"] < 0 or not 0 <= row.get("velocity", 0.8) <= 1:
        raise ValueError(f"Note {row}: start >= 0, length >= 0 (0 is a step note) and velocity 0..1")
    return row


def note_key(n: dict) -> tuple:
    """Every property FLLinkNotes reads, not only the main four, rounded to what FL stores: to compare notes."""
    return (n["pitch"], round(n["start"] * 96), round(n["length"] * 96),
            *(round(n.get(k, d) * 1000) for k, d in (("velocity", .8), ("pan", .5), ("release", .5),
                                                     ("fcut", .5), ("fres", .5))),
            *(int(n.get(k, 0)) for k in ("color", "pitchofs")),
            *(bool(n.get(k, False)) for k in ("slide", "porta", "muted")))


class Labelled:
    """Something in FL with an index, a name and a colour."""
    module = kind = ""
    flags: tuple = ()                                # channels need the "global index" flag

    def __init__(self, fl, index: int, name: str):
        self.fl, self.index, self.name = fl, index, name

    def __repr__(self):
        return f"<{self.kind} {self.index} {self.name!r}>"

    def rename(self, name: str):
        what = {"channels": "Channel", "patterns": "Pattern"}.get(self.module, "Track")
        self.fl.bridge.call(f"{self.module}.set{what}Name", self.index, name, *self.flags)
        self.name = self.fl.bridge.call(f"{self.module}.get{what}Name", self.index, *self.flags)
        return self

    def color(self, value):
        what = {"channels": "Channel", "patterns": "Pattern"}.get(self.module, "Track")
        self.fl.bridge.call(f"{self.module}.set{what}Color", self.index, color(value), *self.flags)
        return self


class Channel(Labelled):
    module, kind, flags = "channels", "Channel", (True,)

    # Generator presets. FL's script API can list a generator's internal presets and step to the next/previous one,
    # but cannot jump to one or load a preset FILE: preset() steps until FL reports the wanted name.
    def presets(self) -> list[str]:
        """Names of the generator's internal presets (empty for plug-ins without any, such as the Sampler)."""
        b = self.fl.bridge
        n = b.call("plugins.getPresetCount", self.index, -1, True)
        return b.batch([("plugins.getName", [self.index, -1, 6, i, True]) for i in range(n)]) if n else []

    def current_preset(self) -> str:
        """The preset FL reports as loaded (plugins.getName with FPN_Patch); empty if the plug-in does not say."""
        return self.fl.bridge.call("plugins.getName", self.index, -1, 3, 0, True)

    def preset(self, ref) -> dict:
        """Load an internal preset by name (exact, else a unique part) or number, by stepping with nextPreset.
        Returns {"preset", "steps", "params"} with the parameters read back (name, value 0..1, FL's text with unit)."""
        names = self.presets()
        if not names:
            raise FLError(f"{self.name!r} has no internal presets FL can step through. Load a preset FILE from FL's "
                          f"browser with fl.channel({self.name!r}).load('Preset name'), then read it with params().")
        if isinstance(ref, int):
            if not 0 <= ref < len(names):
                raise ValueError(f"Preset {ref} out of range 0..{len(names) - 1}")
            want = names[ref]
        else:
            hits = [x for x in names if x.lower() == ref.lower()] or [x for x in names if ref.lower() in x.lower()]
            if len(hits) != 1:
                raise ValueError(f"Preset {ref!r} is {'ambiguous' if hits else 'unknown'}: {(hits or names)[:40]}")
            want = hits[0]
        b = self.fl.bridge
        for step in range(len(names) + 1):
            if self.current_preset().strip().lower() == want.strip().lower():
                return {"preset": want, "steps": step, "params": self.params()}
            b.call("plugins.nextPreset", self.index, -1, True)
        raise FLError(f"Stepped through all {len(names)} presets of {self.name!r} but FL never reported {want!r} as "
                      "loaded (this plug-in may not report its current preset). Nothing else was changed.")

    def load(self, item: str) -> dict:
        """Load a preset file, sample or plug-in from FL's browser into this channel (FL's browser search, then
        Enter), checked so that no other channel changes. item: "Pluck.fst", "22in Kick.wav", "Kicks/22in Kick.wav".
        FL must be in front. Returns {"loaded", "name", "params"}."""
        from .browser import load_into
        with self.fl.busy(f"Loading {item!r} into channel {self.name!r} (browser search, then Enter)", keys=True):
            loaded = load_into(self.fl, self.index, item, must_change=False)
        self.name = self.fl.bridge.call("channels.getChannelName", self.index, True)
        return {"loaded": loaded, "name": self.name, "params": self.params()}

    def params(self) -> list[dict]:
        """The generator's parameters: index, name, value (0..1) and FL's text with unit."""
        b = self.fl.bridge
        n = b.call("plugins.getParamCount", self.index, -1, True)
        ops = []
        for i in range(n):
            ops += [("plugins.getParamName", [i, self.index, -1, True]), ("plugins.getParamValue", [i, self.index, -1, True]),
                    ("plugins.getParamValueString", [i, self.index, -1, True])]
        got = b.batch(ops) if ops else []
        return [{"index": i, "name": got[3 * i], "value": got[3 * i + 1], "text": got[3 * i + 2]}
                for i in range(n) if got[3 * i]]

    # ---- the channel's own mixer settings (channel rack), read back after every write ----
    def volume(self, db: float | None = None, value: float | None = None) -> dict:
        """Read or set the channel volume. db=-6 (searched with FL's own dB readback) or value=0..1.
        Returns {"value", "db"}."""
        b, i = self.fl.bridge, self.index
        if value is not None:
            if not 0 <= value <= 1:
                raise ValueError("value is 0..1")
            b.call("channels.setChannelVolume", i, float(value), 0, True)
        elif db is not None:
            lo, hi = 0.0, 1.0
            for _ in range(18):                                    # FL's curve is monotonic: bisect on its dB
                mid = (lo + hi) / 2
                b.call("channels.setChannelVolume", i, mid, 0, True)
                if b.call("channels.getChannelVolume", i, True, True) < db:
                    lo = mid
                else:
                    hi = mid
            b.call("channels.setChannelVolume", i, hi, 0, True)
        v, d = b.batch([("channels.getChannelVolume", [i, False, True]), ("channels.getChannelVolume", [i, True, True])])
        if db is not None and abs(d - db) > 0.1 and d > -100:
            raise FLError(f"Channel {self.name!r}: FL set {d:.2f} dB, not {db:g} dB (its range ends there).")
        return {"value": round(v, 4), "db": round(d, 2)}

    def pan(self, value: float | None = None) -> float:
        """Read or set the pan, -1 (left) .. 1 (right)."""
        if value is not None:
            if not -1 <= value <= 1:
                raise ValueError("pan is -1..1")
            self.fl.bridge.call("channels.setChannelPan", self.index, float(value), 0, True)
        return round(self.fl.bridge.call("channels.getChannelPan", self.index, True), 4)

    def pitch(self, cents: float | None = None) -> float:
        """Read or set the channel's fine pitch in cents (FL clamps it to the channel's pitch range)."""
        if cents is not None:
            self.fl.bridge.call("channels.setChannelPitch", self.index, float(cents), 1, 0, True)
        return self.fl.bridge.call("channels.getChannelPitch", self.index, 1, True)

    def mute(self, on: bool = True) -> bool:
        self.fl.bridge.call("channels.muteChannel", self.index, int(on), True)
        return bool(self.fl.bridge.call("channels.isChannelMuted", self.index, True))

    def solo(self, on: bool = True) -> bool:
        """soloChannel toggles in FL, so FLLink reads the state first."""
        b = self.fl.bridge
        if bool(b.call("channels.isChannelSolo", self.index, True)) != on:
            b.call("channels.soloChannel", self.index, True)
        return bool(b.call("channels.isChannelSolo", self.index, True))

    # ---- the instrument's parameters, set like an effect's: raw 0..1 or by FL's display ("-12 dB", "Saw") ----
    def instrument(self):
        """The channel's generator plug-in as an Effect: get(name), set(name, value), params(search)."""
        return Generator(self.fl, self)

    def set(self, name: str, value) -> dict:
        """Set a parameter of the channel's instrument: set("Cutoff", 0.4) or set("Cutoff", "2 kHz")."""
        return self.instrument().set(name, value)

    def get(self, name: str) -> dict:
        return self.instrument().get(name)

    def to_mixer(self, track):
        """Route the channel to a mixer track."""
        self.fl.bridge.call("channels.setTargetFxTrack", self.index, self.fl.track(track).index, True)
        return self


def _generator_base():
    from .fx.base import Effect
    return Effect


class Generator(_generator_base()):
    """A channel's instrument, addressed like a mixer effect (slot -1, global channel index)."""

    def __init__(self, fl, channel):
        super().__init__(fl, channel, -1, channel.name)

    def params(self, search: str = "") -> list[dict]:
        rows = self.track.params()
        self._names = [(r["index"], r["name"]) for r in rows]
        return [{"name": r["name"], "value": round(r["value"], 4), "display": r["text"]} for r in rows
                if search.lower() in r["name"].lower()]

    def _read(self, i: int) -> dict:
        c = self.track.index
        name, value, display = self.fl.bridge.batch([("plugins.getParamName", [i, c, -1, True]),
                                                     ("plugins.getParamValue", [i, c, -1, True]),
                                                     ("plugins.getParamValueString", [i, c, -1, True])])
        return {"name": name, "value": round(value, 4), "display": display}

    def _write(self, i: int, value: float) -> dict:
        self.fl.bridge.call("plugins.setParamValue", float(value), i, self.track.index, -1, 0, True)
        return self._read(i)

    def _probe(self, i: int, values: list[float], fast: bool) -> list[str]:
        if not fast:
            return [self._write(i, v)["display"] or "" for v in values]
        c, ops = self.track.index, []
        for v in values:
            ops += [("plugins.setParamValue", [v, i, c, -1, 0, True]),
                    ("plugins.getParamValueString", [i, c, -1, True])]
        return [t or "" for t in self.fl.bridge.batch(ops)[1::2]]


class PlaylistTrack(Labelled):
    module, kind = "playlist", "Playlist track"

    def mute(self, on: bool = True):
        self.fl.bridge.call("playlist.muteTrack", self.index, int(on))

    def solo(self, on: bool = True):
        self.fl.bridge.call("playlist.soloTrack", self.index, int(on))


class Pattern(Labelled):
    module, kind = "patterns", "Pattern"

    def length(self, bars: float) -> dict:
        """Set the length (FL 2026.1 or newer) and read it back. FL may keep a different length than asked (Astra on
        Windows: 124 bars came back as 512, which is 32 bars). Then "warning" says so: split the part into patterns
        of at most "bars" bars and place them one after another. Returns {"wanted", "bars", "steps"[, "warning"]}."""
        i = self.fl.info()
        per_bar = i["ppb"] / i["ppq"] * 4                    # 16th steps per bar
        wanted = round(bars * per_bar)
        b = self.fl.bridge
        b.call("patterns.setPatternLength", self.index, wanted)
        got = b.call("patterns.getPatternLength", self.index)
        out = {"wanted": bars, "bars": got / per_bar, "steps": got}
        if got != wanted:
            out["warning"] = (f"Pattern {self.name!r}: asked for {bars:g} bars ({wanted} steps), FL keeps {got} steps "
                              f"({got / per_bar:g} bars). Notes past that end do not play. Split the part into patterns "
                              f"of at most {got / per_bar:g} bars.")
        return out

    def clone(self, name: str | None = None) -> Pattern:
        """A copy of this pattern with all its notes (FL's clonePattern; FL closes the piano roll for it), renamed
        to `name`. For a variation of a part: clone, then change the copy. Repeats of the same part are placements
        of ONE pattern, not clones."""
        b = self.fl.bridge
        before = {i for i, _, _ in b.call("link.project")["patterns"]}
        b.call("patterns.clonePattern", self.index)
        after = {i: n for i, n, _ in b.call("link.project")["patterns"]}
        here = b.call("patterns.patternNumber")
        new = sorted(set(after) - before) or ([here] if here not in before else [])
        if len(new) != 1:
            raise FLError(f"FL's clone of pattern {self.name!r} cannot be told apart (new patterns: {new}). "
                          "Check the pattern list.")
        copy = Pattern(self.fl, new[0], after.get(new[0], ""))
        return copy.rename(name) if name else copy

    def steps(self, channel, grid: str) -> str:
        """Step sequencer, one step a 16th: 16 steps a bar in 4/4, 12 in 3/4 (fl.time_signature() says how many):
        steps("Kick", "x...x...x...x..."). "|" and spaces are only for reading. Needs no script run."""
        ch = self.fl.channel(channel).index
        cells = [c for c in grid if not c.isspace() and c != "|"]
        self.fl.bridge.call("patterns.jumpToPattern", self.index)
        for at in range(0, len(cells), 64):
            self.fl.bridge.batch([("channels.setGridBit", [ch, at + n, int(c in "xX1"), True])
                                  for n, c in enumerate(cells[at: at + 64])])
        got = self.fl.bridge.batch([("channels.getGridBit", [ch, n, True]) for n in range(len(cells))])
        return "".join("x" if g else "." for g in got)

    def write(self, channel, notes: list, replace: bool = True) -> dict:
        """Put notes in the channel's piano roll. replace=False adds to what is there.
        Returns {"notes": now, "before": previous notes}; write(channel, before) undoes it."""
        found = self._run(channel, {"notes": [note(n) for n in notes], "replace": replace})
        log = getattr(self.fl, "changes", None)
        if log:
            log.record([("pianoroll.write", [self.index, self.fl.channel(channel).name, len(found["notes"]),
                                             "replace" if replace else "add"])])
        return found

    def read(self, channel) -> list[dict]:
        return self._run(channel, {})["notes"]

    def move_notes(self, source, target, pitches=None) -> dict:
        """Move notes of this pattern from one channel to another, checked: read the source, ADD to the target, read
        the target back and compare every note property (pitch, start, length, velocity, pan, release, filter cut and
        resonance, colour, fine pitch, slide, porta, muted) of every moved note; only then remove them from
        the source. On any difference the source stays as it was and FLError says what differs. pitches (a list of
        MIDI numbers or names like "C5") moves only those, e.g. the kick from a drum part on one channel.
        Returns {"moved", "kept", "target_now"}. Run it once per pattern; a second run finds nothing to move."""
        wanted = None if pitches is None else {pitch(p) for p in pitches}
        src = self.read(source)
        move = [n for n in src if wanted is None or n["pitch"] in wanted]
        keep = [n for n in src if not (wanted is None or n["pitch"] in wanted)]
        if not move:
            return {"moved": 0, "kept": len(keep), "target_now": None}
        out = self.write(target, move, replace=False)
        got, before = out["notes"], out.get("before")

        key = note_key

        have = {}
        for n in got:
            have[key(n)] = have.get(key(n), 0) + 1
        missing = []
        for n in move:
            k = key(n)
            if have.get(k):
                have[k] -= 1
            else:
                missing.append(n)
        if missing:
            raise FLError(f"Pattern {self.name!r}: {len(missing)} of {len(move)} notes did not arrive on "
                          f"{target!r} unchanged (first: {missing[0]}). The source {source!r} was NOT changed; "
                          "remove the copies on the target with write(target, ...) from its 'before'.")
        if isinstance(before, list) and sorted(map(key, got)) != sorted(map(key, [*before, *move])):
            raise FLError(f"Pattern {self.name!r}: {target!r} now holds {len(got)} notes, expected "
                          f"{len(before)} + {len(move)}. The source {source!r} was NOT changed; check the piano roll.")
        left = self.write(source, keep, replace=True)["notes"]
        if sorted(map(key, left)) != sorted(map(key, keep)):
            raise FLError(f"Pattern {self.name!r}: {source!r} holds {len(left)} notes after the move, expected "
                          f"{len(keep)}. Check it; the moved notes are on {target!r}.")
        return {"moved": len(move), "kept": len(keep), "target_now": len(got)}

    # ---- note tools: read, change, write, check; "before" undoes it with p.write(channel, r["before"]) ----
    def _rework(self, channel, change, what: str) -> dict:
        from collections import Counter
        before = self.read(channel)
        want = change(before)
        changed = sum((Counter(map(note_key, want)) - Counter(map(note_key, before))).values())
        if not changed:
            return {"changed": 0, "notes": before, "before": before}
        got = self.write(channel, want, replace=True)["notes"]
        if Counter(map(note_key, got)) != Counter(map(note_key, want)):
            self.write(channel, before, replace=True)
            raise FLError(f"Pattern {self.name!r}, {channel!r}: after {what} FL holds other notes than written; "
                          "FLLink wrote the earlier notes back.")
        return {"changed": changed, "notes": got, "before": before}

    def transpose(self, channel, semitones: int, pitches=None) -> dict:
        """Move the channel's notes (or only `pitches`, e.g. ["C5"]) by `semitones`. {"changed", "notes", "before"}."""
        from . import notetools
        only = None if pitches is None else {pitch(p) for p in pitches}
        return self._rework(channel, lambda ns: notetools.transpose(ns, semitones, only), "transposing")

    def quantize(self, channel, step="1/16", strength: float = 1.0, ends: bool = False) -> dict:
        """Pull starts to the grid ("1/16", "1/8T", "1/4."), strength 0..1; ends=True also snaps note ends."""
        from . import notetools
        return self._rework(channel, lambda ns: notetools.quantize(ns, step, strength, ends), "quantizing")

    def humanize(self, channel, timing: float = 0.01, velocity: float = 0.05, seed: int | None = 0) -> dict:
        """Small random offsets of start (beats) and velocity; the same seed gives the same result."""
        from . import notetools
        return self._rework(channel, lambda ns: notetools.humanize(ns, timing, velocity, seed), "humanizing")

    def fit_scale(self, channel, key: str) -> dict:
        """Move notes outside `key` ("A minor", "F# dorian") to the nearest scale note."""
        from . import notetools
        return self._rework(channel, lambda ns: notetools.fit_scale(ns, key), f"fitting to {key}")

    def split_by_channel(self, names: dict | None = None) -> dict:
        """One new pattern per channel that has notes here ("Drums | Kick", or names={"Kick": "Kick Verse"}), each
        a clone with the other channels' notes removed, checked note by note against this pattern. This pattern is
        not changed, nor the playlist: "placements" lists where it lies, to put the parts there instead
        (fl.place_pattern) and then delete its clips. Which channels have notes comes from the saved file."""
        from collections import Counter

        from . import score
        from .playlist import _source
        from .sections import _clips
        placed = [c["bar"] for c in _clips(self.fl) if c.get("pattern") == self.index]   # saves first
        file, _ = _source(self.fl, None)
        song = score.read_flp(file)
        chans = sorted({n[1] for n in song.patterns.get(self.index, {"notes": []})["notes"]})
        live = {i: n for i, n, _ in self.fl.bridge.call("link.project")["channels"]}
        used = [live.get(c, song.channels.get(c, {}).get("name") or f"Channel {c}") for c in chans]
        if len(used) < 2:
            return {"split": False, "channels": used, "patterns": [], "placements": placed,
                    "note": "Notes of one channel or none: nothing to split."}
        original = {c: self.read(c) for c in used}
        parts = []
        for c in used:
            copy = self.clone((names or {}).get(c) or f"{self.name} | {c}")
            for other in used:
                if other != c:
                    copy.write(other, [])
            got = {o: copy.read(o) for o in used}
            if Counter(map(note_key, got[c])) != Counter(map(note_key, original[c])) or any(
                    got[o] for o in used if o != c):
                raise FLError(f"Split of {self.name!r}: the copy {copy.name!r} (pattern {copy.index}) does not hold "
                              f"exactly the notes of {c!r}. {self.name!r} is unchanged; check or delete "
                              f"{[x['pattern'] for x in parts] + [copy.index]}.")
            parts.append({"pattern": copy.index, "name": copy.name, "channel": c, "notes": len(got[c])})
        return {"split": True, "channels": used, "patterns": parts, "placements": placed}

    def key(self, channels=None, top: int = 3) -> list[dict]:
        """The likely keys of this pattern's notes (all channels with notes, or `channels`), read in the piano roll:
        [{"key": "A minor", "score": 0.83}, ...]."""
        from . import notetools
        names = channels or [r[1] for r in self.fl.bridge.call("link.project")["channels"]]
        notes = [n for c in names for n in self.read(c)]
        return notetools.estimate_key(notes, top)

    def _run(self, channel, request: dict) -> dict:
        """Open this pattern's piano roll for `channel` and run FLLinkNotes there. The piano roll script cannot tell
        which channel it sees, and FL draws the channel's name without putting it in any window title (TR: the API,
        Win32 and UI Automation all give "Piano roll -"). So FLLink checks it WITHOUT touching any note (Astra: the
        earlier marker notes changed real notes): FL's piano roll shows the selected channel, so right before each
        press of the shortcut exactly this channel must be selected, the focused window must be the piano roll and the
        pattern must be this one. On top, FLLinkNotes (v4) checks the channel's step-sequencer steps, read here, before
        it changes anything: a step of this channel without a note there means the piano roll shows another one."""
        from . import paths
        script = paths.piano_roll_dir() / "FLLinkNotes.pyscript"
        text = script.read_text(encoding="utf-8") if script.is_file() else ""
        m = re.search(r"^VERSION = (\d+)", text, re.M)
        if text and (not m or int(m[1]) < NOTES_VERSION):
            raise FLError(f"FLLinkNotes in FL's piano-roll folder is version {m[1] if m else 1}, FLLink needs "
                          f"{NOTES_VERSION} (it checks the channel before changing notes). Run `fllink install`. "
                          "Nothing was changed.")
        ch = self.fl.channel(channel)
        b = self.fl.bridge
        rack = b.call("ui.getVisible", 1)                  # Tim: the channel rack covered FLLink Tap's window
        self._go()
        # TR (FL 26.1.6, screenshots): the piano roll shows the channel selected when it was last OPENED; selecting,
        # showWindow alone or a pattern switch do not change it. Only closing it, a short wait and opening it again do.
        b.batch([("channels.selectOneChannel", [ch.index, True]), ("ui.hideWindow", [3])])
        time.sleep(self.fl.roll_reopen_wait)
        b.batch([("ui.showWindow", [3]), ("ui.setFocused", [3])])
        n = b.call("patterns.getPatternLength", self.index)
        bits = b.batch([("channels.getGridBit", [ch.index, s, True]) for s in range(n)]) if n else []
        request = {**request, "steps": [s for s, on in enumerate(bits) if on]}
        try:
            state = run_notes_script(self.fl, request, focus=3, check=lambda: self._roll_shows(ch))
        finally:
            if not rack:                                   # FL opened it on the way: close it again
                b.call("ui.hideWindow", 1)
        if state.get("version", NOTES_VERSION) < NOTES_VERSION:
            raise FLError("FLLinkNotes answered as an old version. Run `fllink install` and restart FL.")
        return {"notes": state["notes"], "before": state["before"]}

    def _roll_shows(self, ch) -> None:
        """Raise FLError unless FL's focused window is the piano roll, exactly `ch` is selected (the piano roll shows
        the selected channel) and this pattern is FL's current one. Reads only."""
        b = self.fl.bridge
        count = b.call("channels.channelCount", True)
        for _ in range(10):                                # FL may need a moment after showWindow
            caption, pattern, sel, *chosen = b.batch(
                [("ui.getFocusedFormCaption", []), ("patterns.patternNumber", []),
                 ("channels.selectedChannel", [True, 0, True])]
                + [("channels.isChannelSelected", [i, True]) for i in range(count)])
            caption = caption or ""
            picked = [i for i, on in enumerate(chosen) if on]
            if caption.lower().startswith("piano roll") and sel == ch.index and picked == [ch.index]:
                break
            time.sleep(0.1)
        else:
            raise FLError(f"FL's focused window is {caption!r} with channel(s) {picked} selected (first {sel}), not "
                          f"the piano roll of {ch.name!r} (channel {ch.index}) alone. FLLink stopped before the "
                          "piano-roll script ran: no note was read or changed.")
        if pattern != self.index:
            raise FLError(f"FL shows pattern {pattern}, not {self.name!r} ({self.index}). FLLink stopped before the "
                          "piano-roll script ran: no note was read or changed.")

    def _go(self) -> None:
        """Make this pattern FL's current one, checked (TR: with the song playing FL stayed on another pattern)."""
        b = self.fl.bridge
        for _ in range(5):
            b.call("patterns.jumpToPattern", self.index)
            if b.call("patterns.patternNumber") == self.index:
                return
            time.sleep(0.2)
        raise FLError(f"FL did not switch to pattern {self.name!r} ({self.index}); it stays on pattern "
                      f"{b.call('patterns.patternNumber')}. Nothing was changed. (Is the song playing in song mode?)")


def _note_dirs(fl) -> list:
    """Where FLLinkNotes may read its request: its own folder (FL 26.1 allows only that), then the controller's."""
    from . import paths
    found = []
    for d in (paths.piano_roll_dir(), fl.bridge.folder):
        if d not in found:
            found.append(d)
    return found


def _ran_since(fl, session: str) -> bool:
    """Did FLLinkNotes run in this FL session (its state file is newer than the session start)? Then it is FL's last
    script and the shortcut repeats it, even if that run had nothing to do. The session id is the device script's
    start time."""
    try:
        since = float(session)
    except (TypeError, ValueError):
        return False
    for d in _note_dirs(fl):
        f = d / "notes_state.json"
        try:
            if f.stat().st_mtime >= since:
                return True
        except OSError:
            continue
    return False


def run_notes_script(fl, request: dict, prompt: bool = True, focus: int | None = None, check=None) -> dict:
    """Hand a request to the piano-roll script FLLinkNotes and wait for its answer (notes_state.json). check() runs
    right before every press of the shortcut and before asking the user; it raises to stop. Whatever happens, the
    request is withdrawn afterwards, so a later start of FLLinkNotes can never apply it somewhere else."""
    dirs = _note_dirs(fl)
    try:
        return _run_notes(fl, request, prompt, focus, check, dirs)
    finally:
        for d in dirs:
            try:
                (d / "notes_request.json").write_text("{}", encoding="utf-8")
            except OSError:
                pass


def _run_notes(fl, request, prompt, focus, check, dirs) -> dict:
    b, rid, start = fl.bridge, uuid.uuid4().hex, time.time()
    for d in dirs:
        try:
            (d / "notes_request.json").write_text(json.dumps({"id": rid, **request}), encoding="utf-8")
        except OSError:
            pass
    session, armed = fl.info()["session"], b.folder / "notes_armed.txt"

    def wait(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            for d in dirs:
                f = d / "notes_state.json"
                try:
                    state = json.loads(f.read_text(encoding="utf-8"))
                    fresh = f.stat().st_mtime >= start - 1
                except (OSError, ValueError):
                    continue
                if state.get("id") == rid or (fresh and state.get("error") and not state.get("id")):
                    # FLLinkNotes ran, so it is FL's last script and the shortcut repeats it, even when this run
                    # reported an error (Tim: the card to start it came again and again after a "wrong channel")
                    armed.write_text(session, encoding="utf-8")
                    return state
            time.sleep(0.05)

    state = None
    # The shortcut repeats the LAST script, so it is only safe after ours ran in this FL session.
    if not (armed.is_file() and armed.read_text(encoding="utf-8") == session) and _ran_since(fl, session):
        armed.write_text(session, encoding="utf-8")         # the user started it without FLLink waiting (TR)
    if armed.is_file() and armed.read_text(encoding="utf-8") == session:
        with fl.busy("Writing notes (Ctrl+Alt+Y)", seconds=12, keys=True):
            pressed = False
            for _ in range(3):                   # Tim: one press that got no answer (busy FL, focus elsewhere)
                if focus is not None:            # must not end in "start FLLinkNotes" again: refocus, press again
                    b.batch([("ui.showWindow", [focus]), ("ui.setFocused", [focus])])
                    time.sleep(0.2)
                if check:
                    check()                      # the right channel's piano roll, read right before the press
                pressed = fl.run_last_script()
                if not pressed:
                    break
                state = wait(4)
                if state is not None:
                    break
        if not pressed and prompt:
            # Windows may refuse to bring FL to the front from a background program, and the shortcut only reaches
            # the window in front. Ask for one click into FL, then press it as soon as FL is in front.
            from . import tap
            end = time.monotonic() + fl.notes_timeout
            with tap.busy(fl, "Click into FL once: FLLink then writes the notes (FL must be in front)",
                          fl.notes_timeout, ask=True):
                while state is None and time.monotonic() < end:
                    if check:
                        check()
                    if fl.run_last_script():
                        state = wait(4)
                    else:
                        time.sleep(0.5)
            if state is None:
                raise FLError("FLLink could not bring FL to the front to run FLLinkNotes (Ctrl+Alt+Y only reaches the "
                              "window in front), and nobody clicked into FL although FLLink Tap asked. Nothing was "
                              "changed; run the step again to ask once more.")
    if state is None and prompt:
        # FL's script API cannot start a piano-roll script (no such function in the API; ilmcp.runPRScript exists only
        # in FL's own assistant, not importable from scripts: TR, 20 Dec 2026). So FLLink Tap asks the user, never
        # the LLM (Tim), and FLLink goes on by itself as soon as the script answered.
        from . import tap
        print("\nIn FL: Piano roll > tools menu (wrench) > Scripts > FLLinkNotes, once. After that FLLink runs it "
              "by itself in this FL session.", file=sys.stderr, flush=True)
        again = armed.is_file() and armed.read_text(encoding="utf-8") == session
        if check:
            check()                                  # the user will run it in the piano roll FLLink opened
        with tap.busy(fl, ("FLLink pressed Ctrl+Alt+Y three times but FLLinkNotes did not answer (another script ran "
                           "last?). " if again else "Once per FL session: ") +
                      "In the open Piano roll click the wrench (tools menu) > Scripts > FLLinkNotes. FLLink goes on by "
                      "itself.", fl.notes_timeout, ask=True):
            state = wait(fl.notes_timeout)
    if state is None:
        raise FLError("The piano-roll script FLLinkNotes did not run, nothing was changed. FLLink Tap asked the user "
                      f"for {fl.notes_timeout:.0f} s to start it (Piano roll > tools menu > Scripts > FLLinkNotes); "
                      "run the step again to ask once more. (The piano roll script did not run; nothing was changed.)")
    if state.get("error"):
        raise FLError("Piano roll script FLLinkNotes: " + state["error"])
    return state


class ProjectCommands:
    """Mixed into FL."""
    notes_timeout = 120
    roll_reopen_wait = 0.5           # TR: hideWindow(3), ~0.5 s, showWindow(3) makes the piano roll take the selection
    edit_wait = 0.5                  # after each playlist edit key
    tempo_wait = 0.15                    # FL's tempo after a song-position change [live untested]
    click_poll = 0.7                     # how often fl.arrange looks for the user's click
    ask_timeout = 300                    # how long FLLink Tap asks the user for a step FLLink cannot do itself
    run_last_script = staticmethod(hotkey.run_last_script)

    @property
    def browser(self):
        """FL's browser: selected() and find(item)."""
        from .browser import Browser
        return Browser(self)

    def arrangement(self, file=None) -> dict:
        """Which pattern lies where on the playlist, from the SAVED project file (FL's API cannot read clips):
        {"source", "clips": [{"track", "track_name", "bar", "bars", "pattern", "name", "channels"}]}. Reads only;
        "source" says when the file was saved and whether FL holds newer changes."""
        from .playlist import arrangement
        return arrangement(self, file)

    def check_arrangement(self, file=None) -> dict:
        """Check the playlist against the bars pattern names promise ("Drums Verse @ 17, 33"): missing and extra
        placements per pattern, and overlapping clips on one track. {"source", "ok", "problems", "patterns"}."""
        from .playlist import check
        return check(self, file)

    def check_song(self, listen: bool = True, every: int = 8, file=None) -> dict:
        """The final check: arrangement ("@ bar" names, overlaps, empty bars), muted channels and playlist tracks
        that hold notes, and with listen=True one real-time recording of the whole song: clipping, true peak,
        bass in mono, a cut-off tail at the end, loudness per section (markers, else every `every` bars).
        {"ok", "problems": [{"bars", "what"}], "sections", "master", "source"}. Reads only."""
        from .songcheck import check_song
        return check_song(self, listen, every, file)

    def why_silent(self, channel, bar: float, file=None) -> dict:
        """Why `channel` does not sound at `bar`: notes in a clip there (saved file), playlist track mute, channel
        mute, mixer track mute and fader, routing (live). Stops at the first break: "first_problem"."""
        from .playlist import why_silent
        return why_silent(self, channel, bar, file)

    def key(self, bars="full", top: int = 3) -> list[dict]:
        """The likely keys of the song (or bars (17, 25)) from the saved project's notes, drums left out as well as
        FLLink can tell (channels with "drum", "kick", "snare", "hat", "perc" in their name).
        [{"key": "A minor", "score": 0.83}, ...]. Reads only."""
        from . import notetools
        drums = re.compile(r"drum|kick|snare|hat|perc|clap|cymbal|\btom\b", re.I)
        found = self.notes(bars)
        rows = [{"pitch": p, "start": s, "length": ln, "velocity": v} for part in found.parts
                if not drums.search(part["channel"]) for s, p, ln, v in part["notes"]]
        return notetools.estimate_key(rows, top)

    def tempo(self, bpm: float | None = None) -> float:
        """Read or set the song tempo, read back. Needs mixer.setCurrentTempo (FL API 38, FL 2025 or newer); without
        it FLLink Tap asks the user to type the tempo and FLLink waits until FL shows it."""
        b = self.bridge
        if bpm is not None:
            if not 10 <= bpm <= 522:
                raise ValueError("FL's tempo is 10..522 BPM")
            ok = False
            for args in ((round(bpm * 1000), True), (float(bpm), False)):     # units differ between FL versions
                try:
                    b.call("mixer.setCurrentTempo", *args)
                except FLError:
                    break
                if abs(b.call("mixer.getCurrentTempo") / 1000 - bpm) < 0.01:
                    ok = True
                    break
            if not ok:
                from . import tap
                tap.ask_until(self, f"Set the song tempo in FL to {bpm:g} BPM (the tempo box in the toolbar).",
                              lambda: abs(b.call("mixer.getCurrentTempo") / 1000 - bpm) < 0.01, self.ask_timeout,
                              what=f"setting the tempo to {bpm:g}")
        return round(b.call("mixer.getCurrentTempo") / 1000, 3)

    def automate(self, fx, name: str, points: dict, timeout: float | None = None) -> dict:
        """EXPERIMENTAL automation curve: the user arms FL's recording on an FLLink Tap card, FLLink plays and moves
        control `name` of `fx` (an effect from t.fx, or ch.instrument()) through points={17: 0.2, 25: "8 kHz"},
        then checks per point what FL plays. See fllink/automation.py for what is not yet tested in FL."""
        from . import automation
        return automation.record(self, fx, name, points, timeout=timeout)

    def time_signature(self, numerator: int | None = None, denominator: int = 4, timeout: float | None = None) -> dict:
        """Read or set the project's time signature. FL's API cannot set it, so FLLink Tap asks the user (FL:
        Options > Project general settings > Time settings) and FLLink waits until FL's bar length matches:
        pulses per bar / pulses per beat = numerator * 4 / denominator. {"beats_per_bar", "steps_per_bar"[, "asked"]}.
        Reading gives the bar length in quarter notes; the saved file (fl.arrangement()) has the written signature."""
        from . import tap

        def now():
            i = self.info()
            beats = i["ppb"] / i["ppq"]
            return {"beats_per_bar": round(beats, 4), "steps_per_bar": round(beats * 4, 4)}
        if numerator is None:
            return now()
        if not 1 <= numerator <= 16 or denominator not in (2, 4, 8, 16):
            raise ValueError("numerator 1..16, denominator 2, 4, 8 or 16")
        want = numerator * 4 / denominator
        got = now()
        if abs(got["beats_per_bar"] - want) < 1e-3:
            return {**got, "asked": False}
        done = tap.ask_until(self, f"Set the time signature to {numerator}/{denominator}: FL menu Options > Project "
                                   "general settings > Time settings. FLLink goes on by itself.",
                             lambda: (lambda g: g if abs(g["beats_per_bar"] - want) < 1e-3 else None)(now()),
                             timeout or self.ask_timeout, every=1, what=f"setting {numerator}/{denominator}")
        return {**done, "asked": True}

    def swing(self, percent: float | None = None, timeout: float | None = None) -> dict:
        """Read or set the main swing (channel rack), 0..100 %. EXPERIMENTAL: the stubs FLLink was built against
        have no swing function. FLLink looks for one in this FL (a get/set pair named with "shuffle" or "swing",
        no channel argument), writes and reads back, and keeps a write only if the readback matches. If FL has no
        such pair, FLLink Tap asks the user to turn the knob. {"swing", "via", "checked"[, "raw"]}."""
        from . import features, tap
        b = self.bridge
        get = [n for n in features.find(self, r"^(get|is)\w*(shuffle|swing)") if "chan" not in n.lower()]
        put = [n for n in features.find(self, r"^set\w*(shuffle|swing)") if "chan" not in n.lower()]
        if percent is not None and not 0 <= percent <= 100:
            raise ValueError("swing is 0..100 %")
        for g in get:
            try:
                before = b.call(g)
            except FLError:                                    # needs arguments: not the global swing
                continue
            if percent is None:
                return {"swing": None, "raw": before, "via": g, "checked": True,
                        "note": "FL's raw value; its scale is not known yet."}
            for s in put:
                for raw in (percent / 100, round(percent * 1.28), round(percent)):   # 0..1, 0..128, 0..100
                    try:
                        b.call(s, raw)
                        got = b.call(g)
                    except FLError:
                        break
                    if isinstance(got, (int, float)) and abs(got - raw) <= max(abs(raw) * 0.01, 0.002):
                        return {"swing": percent, "raw": got, "via": s, "checked": True}
                try:
                    b.call(s, before)                              # nothing matched: as it was
                except FLError:
                    pass
        if percent is None:
            raise FLError("This FL offers no readable swing to scripts (no get...Shuffle/Swing function).")
        tap.ask_until(self, f"Set the main swing in FL to {percent:g} %: the Swing knob at the top of the channel "
                            "rack. Click Done when it is set.", lambda: None, timeout or self.ask_timeout,
                      what=f"setting the swing to {percent:g} %", confirm="Done")
        return {"swing": percent, "via": "user (FLLink Tap)", "checked": False}

    def tempo_at(self, bar: float) -> float:
        """The tempo FL plays at this bar, tempo automation included: FLLink moves the song position there while
        stopped, reads FL's tempo and puts the position back. [Live untested: whether FL applies the tempo
        automation on a position change while stopped.]"""
        b = self.bridge
        if b.call("transport.isPlaying"):
            raise FLError("FL is playing. tempo_at() reads while stopped; fl.stop() first.")
        was = b.call("transport.getSongPos", 2)
        try:
            b.call("transport.setSongPos", self._ticks(bar), 2)
            time.sleep(self.tempo_wait)
            return round(b.call("mixer.getCurrentTempo") / 1000, 3)
        finally:
            b.call("transport.setSongPos", was, 2)

    def tempo_changes(self, changes: dict, timeout: float | None = None) -> dict:
        """Tempo changes over the song, {bar: bpm}, e.g. {1: 120, 33: 128}. FL's API cannot write automation
        points, so if FL does not play these tempos yet, FLLink Tap asks the user to create the tempo automation
        ("Tempo") and set the points, then FLLink checks every bar with tempo_at(). {"tempos", "asked"}."""
        from . import tap
        from .sections import ensure_automation
        want = {float(k): float(v) for k, v in changes.items()}
        if not want or any(not 10 <= v <= 522 for v in want.values()):
            raise ValueError("changes={bar: bpm} with 10..522 BPM")

        def wrong():
            got = {bar: self.tempo_at(bar) for bar in want}
            return got, {bar: got[bar] for bar in want if abs(got[bar] - want[bar]) >= 0.01}
        got, off = wrong()
        if not off:
            return {"tempos": got, "asked": False}
        ensure_automation(self, "Tempo", "the song tempo (the tempo box in FL's toolbar)", timeout)
        points = ", ".join(f"bar {bar:g} = {bpm:g} BPM" for bar, bpm in sorted(want.items()))
        for _ in range(2):
            tap.ask_until(self, f"Open the automation clip 'Tempo' and set these points: {points}. Right-click a "
                                "point > 'Type in value'. FL holds a value until the next point, so put each new "
                                "tempo right at its bar. Click Done when finished.",
                          lambda: None, timeout or self.ask_timeout, what="setting the tempo points", confirm="Done")
            got, off = wrong()
            if not off:
                return {"tempos": got, "asked": True}
        raise FLError(f"FL does not play the asked tempos at bars {sorted(off)}: it plays {off}. Asked: {want}.")

    def sidechain(self, source, target, bars=(1, 5), threshold: float = -24, ratio: float = 4, attack: float = 1,
                  release: float = 120, min_db: float = 1.5, timeout: float | None = None) -> dict:
        """`target` ducks under `source` (fl.sidechain("Kick", "Bass")): a silent route source -> target, Fruity
        Limiter's compressor on the target, FLLink Tap asks the user to pick the SIDECHAIN input, then FLLink records
        `bars` and measures the ducking. {"ducking_db", "hits", "ok", ...}; FLError if it stays below min_db."""
        from .sidechain import sidechain
        return sidechain(self, source, target, bars, threshold, ratio, attack, release, min_db, timeout)

    def ensure_playlist_track(self, name: str, color=None) -> PlaylistTrack:
        """The playlist track `name`: the existing one, else the first free track (after every named track and every
        track with clips in the saved file) renamed to `name`. color="#ff8800" colours it."""
        from .sections import ensure_track
        return ensure_track(self, name, color)

    def duplicate_bars(self, bars: tuple[float, float]) -> dict:
        """Duplicate every track's clips that start in bars (17, 25) to right after them (bars 25-33): FL's Ctrl+B on
        the time selection. Saves before and after and checks the playlist; anything unexpected is undone."""
        from .sections import duplicate
        return duplicate(self, bars)

    def copy_bars(self, bars: tuple[float, float], to: float) -> dict:
        """Copy every track's clips that start in bars (17, 25) so that bar 17 lands on `to`: Ctrl+C, Ctrl+V. Checked
        like duplicate_bars."""
        from .sections import copy
        return copy(self, bars, to)

    def delete_bars(self, bars: tuple[float, float]) -> dict:
        """Delete every track's clips that start in bars (17, 25): Delete on the time selection. Checked like
        duplicate_bars."""
        from .sections import delete
        return delete(self, bars)

    def place_pattern(self, pattern, bar: float, track, timeout: float | None = None) -> dict:
        """Pattern on playlist track `track` (number or name) at `bar`. FL's API cannot place clips: FLLink selects
        the pattern, shows the bar, FLLink Tap asks the user to click there, and FLLink checks the saved file."""
        from .sections import place_pattern
        return place_pattern(self, pattern, bar, track, timeout)

    def arrange(self, plan: dict, dry: bool = False, timeout: float | None = None) -> dict:
        """Put a whole song on the playlist: plan = {track: {pattern: bars}}, e.g. {"Drums": {"Drums Verse": [1, 9, 17],
        "Fill": 16}, "Bass": {"Bass Verse": [1, 9]}}. Tracks by name (created if missing) or number; audio and
        automation clips by their channel's name. FLLink Tap asks for at most about one click per pattern and track,
        all on one card; FLLink copies the rest with FL's keys and checks the saved file. Clips already there count,
        others stay ("not_in_plan"), so running it again continues. dry=True only shows clicks and copies.
        {"ok", "clips", "already", "clicks", "copies", "reused", "not_in_plan", "problems"}. [Live untested.]"""
        from .songplan import arrange
        return arrange(self, plan, dry, timeout)

    def ensure_automation(self, name: str, what: str, timeout: float | None = None) -> dict:
        """The automation clip `name` for `what` ("the Cutoff knob of 'Bass'"): FLLink Tap asks the user to create it
        (right-click > Create automation clip), FLLink names it and checks that it is on the playlist."""
        from .sections import ensure_automation
        return ensure_automation(self, name, what, timeout)

    def import_audio(self, file, channel: str | None = None, name: str | None = None) -> dict:
        """Bring your own sound file (a recording, a riser made in Python) into the project: copied into the folder
        FL's browser lists (fllink.audiofiles.import_folder), then, with channel="Riser", loaded into that channel
        with ensure_channel. {"file", "item"[, "channel"]}. [Live untested: which browser folder shows it.]"""
        from .audiofiles import copy_in
        got = copy_in(file, name)
        if channel:
            got["channel"] = self.ensure_channel(channel, got["item"])
        return got

    def process_audio(self, file, out=None, trim=None, fade_in: float = 0, fade_out: float = 0, reverse: bool = False,
                      gain_db: float = 0, normalize_db: float | None = None) -> dict:
        """Edit a sound file without FL, always into a NEW file: trim=(start s, end s), fade_in/fade_out seconds,
        reverse, gain_db, normalize_db (peak). Then fl.import_audio(r["file"], channel=...)."""
        from .audiofiles import process
        return process(file, out, trim, fade_in, fade_out, reverse, gain_db, normalize_db)

    def ensure_channel(self, name: str, item: str, source=None) -> dict:
        """fl.ensure_channel("Bass", "3x Osc"): the channel `name`, created if missing by cloning a channel (Alt+C),
        loading `item` from FL's browser into the clone (Enter) and naming it. Every step is checked; on any channel
        that changed by mistake it stops with FLError. item: a browser name or "Folder/name" ("Kicks/22in Kick.wav").
        FL must be in front. Returns {"index", "name", "created", "loaded"}."""
        from .browser import ensure_channel
        return ensure_channel(self, name, item, source)

    def piano_roll_status(self) -> dict:
        """Can FLLink write notes right now? installed (script in FL's piano-roll folder, its version), armed (it ran in
        this FL session, so FLLink can repeat it with FL's "run last script" shortcut), and what the user must do."""
        from . import paths
        script = paths.piano_roll_dir() / "FLLinkNotes.pyscript"
        text = script.read_text(encoding="utf-8") if script.is_file() else ""
        version = int(m[1]) if (m := re.search(r"^VERSION = (\d+)", text, re.M)) else (1 if text else None)
        armed_file = self.bridge.folder / "notes_armed.txt"
        session = self.info()["session"]
        armed = armed_file.is_file() and armed_file.read_text(encoding="utf-8") == session
        if not armed and version:                # TR: the user ran FLLinkNotes while FLLink was not waiting for it
            armed = _ran_since(self, session)
            if armed:
                armed_file.write_text(session, encoding="utf-8")
        todo = ("Run `fllink install`: FLLinkNotes is missing or too old." if not version or version < NOTES_VERSION else
                "" if armed else "Nothing to do: the first note command asks the user in FLLink Tap to start "
                                 "FLLinkNotes once and goes on by itself.")
        if not todo:
            todo = platform.KEYSTROKE_HINT
        return {"installed": bool(version), "version": version, "armed": armed, "ready": bool(version and version >= NOTES_VERSION and armed),
                "todo": todo}

    def ensure_piano_roll_ready(self, timeout: float | None = None) -> dict:
        """Arm the piano-roll script: if it has not run in this FL session, wait (up to notes_timeout) for the user to
        start FLLinkNotes once, which only reads. Afterwards notes are written without the user. Returns the status."""
        status = self.piano_roll_status()
        if status["ready"] or not status["installed"] or status["version"] < 3:
            return status
        from . import tap
        old, self.notes_timeout = self.notes_timeout, timeout or self.notes_timeout
        try:                                     # FLLink Tap shows the user what to do and that FLLink waits
            with tap.busy(self, "Open the Piano roll > tools menu > Scripts > FLLinkNotes (once per FL session)",
                          self.notes_timeout, ask=True):
                run_notes_script(self, {})
        finally:
            self.notes_timeout = old
        return self.piano_roll_status()

    def project(self) -> dict:
        """Channels, used patterns and named playlist tracks with index, name and colour."""
        raw = self.bridge.call("link.project")
        out = {k: [{"index": i, "name": n, "color": f"#{c & 0xFFFFFF:06x}"} for i, n, c in raw[k]]
               for k in ("channels", "patterns", "playlist")}
        out["playlist"] = [t for t in out["playlist"] if t["name"] != f"Track {t['index']}"]
        return out

    def _pick(self, cls, key: str, ref):
        rows = self.bridge.call("link.project")[key]
        if isinstance(ref, int):
            hits = [r for r in rows if r[0] == ref]
        else:
            hits = [r for r in rows if r[1].lower() == ref.lower()] or [r for r in rows if ref.lower() in r[1].lower()]
        if len(hits) != 1:
            raise ValueError(f"{cls.kind} {ref!r} is {'ambiguous' if hits else 'unknown'}: {[r[:2] for r in (hits or rows)][:40]}")
        return cls(self, hits[0][0], hits[0][1])

    def channel(self, ref) -> Channel:
        return self._pick(Channel, "channels", ref)

    def playlist_track(self, ref) -> PlaylistTrack:
        """By number (1 is the top one) or name."""
        return self._pick(PlaylistTrack, "playlist", ref)

    def pattern(self, ref, create: bool = False) -> Pattern:
        """By number or name. create=True makes a new pattern if no pattern has exactly this name."""
        if create and isinstance(ref, str):
            used = self.bridge.call("link.project")["patterns"]
            for i, n, _ in used:
                if n.lower() == ref.lower():
                    return Pattern(self, i, n)
            free = next(i for i in range(1, 1000) if i not in {u[0] for u in used})
            return Pattern(self, free, "").rename(ref)
        return self._pick(Pattern, "patterns", ref)

    def _ticks(self, bar: float) -> int:
        if bar < 1:
            raise ValueError("Bars count from 1")
        return round((bar - 1) * self.info()["ppb"])

    def markers(self, file=None) -> list[dict]:
        """The playlist's time markers from the saved file: [{"bar", "name"}], time signature markers with
        "time_signature". fl.arrangement() has them too."""
        from .playlist import arrangement
        return arrangement(self, file)["markers"]

    def marker(self, bar: float, name: str) -> dict:
        """Add a named time marker to the playlist, such as "Drop", unless one with that name is already there.
        FLLink saves and reads the file back to check it; on a mismatch it undoes FL's step."""
        from .sections import _clips
        _clips(self)                                             # saves, so the file is current
        have = self.markers()
        if any(abs(m["bar"] - bar) < 1e-3 and m["name"] == name for m in have):
            return {"marker": name, "bar": bar, "added": False}
        self.bridge.call("arrangement.addAutoTimeMarker", self._ticks(bar), name)
        _clips(self)
        now = self.markers()
        if any(abs(m["bar"] - bar) < 1e-3 and m["name"] == name for m in now) and len(now) == len(have) + 1:
            return {"marker": name, "bar": bar, "added": True}
        self.bridge.call("general.undoUp")
        raise FLError(f"FL did not add the marker {name!r} at bar {bar:g} as asked (markers now: {now}). "
                      "FLLink undid the step.")

    def select(self, bars: tuple[float, float] | None) -> None:
        """Select a range in the playlist, which playback then loops. None clears it."""
        self.bridge.call("arrangement.selectionClear")
        if bars:
            a, b = self._ticks(bars[0]), self._ticks(bars[1])
            if b <= a:
                raise ValueError("bars=(start, end) with start < end")
            self.bridge.call("arrangement.selectionSet", a, b, False, True, False)

    def play(self, bar: float | None = None) -> None:
        """Play the song, from `bar` if given."""
        i = self.info()
        if i["playing"]:
            self.bridge.call("transport.stop")
        if i["loop_mode"] != 1:
            self.bridge.call("transport.setLoopMode")
        self.bridge.call("ui.setFocused", 2)
        if bar is not None:
            self.bridge.call("transport.setSongPos", self._ticks(bar), 2)
        self.bridge.call("transport.start")

    def stop(self) -> None:
        self.bridge.call("transport.stop")
