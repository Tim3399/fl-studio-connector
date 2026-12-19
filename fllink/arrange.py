"""Names, colours, notes and the playlist."""
from __future__ import annotations

import json
import re
import sys
import time
import uuid

from . import hotkey
from .bridge import FLError

COLORS = {"rot": 0xE5484D, "orange": 0xF2802B, "gelb": 0xF5D90A, "grün": 0x46A758, "türkis": 0x12A594, "blau": 0x3E7BFA,
          "lila": 0x8E4EC6, "pink": 0xE93D82, "braun": 0xA07553, "grau": 0x7E868C, "weiß": 0xF0F0F0, "schwarz": 0x1C1C1C}
COLORS |= dict(zip(("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink", "brown", "gray", "white", "black"),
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
    raise ValueError(f"Farbe {value!r}: '#RRGGBB', (r, g, b) oder ein Name aus {sorted(COLORS)}")


def pitch(value: "int | str") -> int:
    """60 or 'C5', named as in FL's piano roll (C5 = MIDI 60)."""
    if isinstance(value, str):
        m = re.fullmatch(r"([a-hA-H])([#b]*)(\d+)", value.strip())
        if not m:
            raise ValueError(f"Note {value!r}: erwartet zum Beispiel 'C5', 'F#4' oder eine MIDI-Nummer")
        value = _PITCH[m[1].lower()] + m[2].count("#") - m[2].count("b") + 12 * int(m[3])
    if not 0 <= value <= 131:
        raise ValueError(f"Tonhöhe {value} liegt außerhalb von 0 bis 131")
    return int(value)


def note(row) -> dict:
    """(pitch, start, length[, velocity]) or a dict as read() returns it. Times in beats, start 0 = pattern start."""
    if not isinstance(row, dict):
        row = dict(zip(("pitch", "start", "length", "velocity"), row))
    row = {**row, "pitch": pitch(row["pitch"])}
    if row["start"] < 0 or row["length"] <= 0 or not 0 <= row.get("velocity", 0.8) <= 1:
        raise ValueError(f"Note {row}: start >= 0, length > 0 und velocity 0..1")
    return row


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

    def to_mixer(self, track):
        """Route the channel to a mixer track."""
        self.fl.bridge.call("channels.setTargetFxTrack", self.index, self.fl.track(track).index, True)
        return self


class PlaylistTrack(Labelled):
    module, kind = "playlist", "Playlist-Spur"

    def mute(self, on: bool = True):
        self.fl.bridge.call("playlist.muteTrack", self.index, int(on))

    def solo(self, on: bool = True):
        self.fl.bridge.call("playlist.soloTrack", self.index, int(on))


class Pattern(Labelled):
    module, kind = "patterns", "Pattern"

    def length(self, bars: float) -> None:
        """Set the length (FL 2026.1 or newer)."""
        i = self.fl.info()
        self.fl.bridge.call("patterns.setPatternLength", self.index, round(bars * i["ppb"] / i["ppq"] * 4))

    def steps(self, channel, grid: str) -> str:
        """Step sequencer, 16 steps a bar: steps("Kick", "x...x...x...x..."). Needs no script run."""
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

    def _run(self, channel, request: dict) -> dict:
        b, ch = self.fl.bridge, self.fl.channel(channel)
        b.call("patterns.jumpToPattern", self.index)
        b.batch([("channels.selectOneChannel", [ch.index, True]), ("ui.showWindow", [3]), ("ui.setFocused", [3])])
        rid = uuid.uuid4().hex
        (b.folder / "notes_request.json").write_text(json.dumps({"id": rid, **request}), encoding="utf-8")
        session, armed = self.fl.info()["session"], b.folder / "notes_armed.txt"

        def wait(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                try:
                    state = json.loads((b.folder / "notes_state.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    state = {}
                if state.get("id") == rid:
                    armed.write_text(session, encoding="utf-8")
                    return state
                time.sleep(0.05)

        state = None
        # The shortcut repeats the LAST script, so it is only safe after ours ran in this FL session.
        if armed.is_file() and armed.read_text(encoding="utf-8") == session and self.fl.run_last_script():
            state = wait(4)
        if state is None:
            print("\nIn FL: Piano Roll > Werkzeugmenü (Schraubenschlüssel/Pfeil) > Scripts > FLLinkNotes einmal starten. "
                  "Danach geht es in dieser FL-Sitzung von selbst.", file=sys.stderr, flush=True)
            state = wait(self.fl.notes_timeout)
        if state is None:
            (b.folder / "notes_request.json").write_text("{}", encoding="utf-8")
            raise FLError("Das Piano-Roll-Skript FLLinkNotes wurde nicht ausgeführt. Es wurde nichts geändert.")
        if state.get("error"):
            raise FLError("Piano Roll: " + state["error"])
        return {"notes": state["notes"], "before": state["before"]}


class ProjectCommands:
    """Mixed into FL."""
    notes_timeout = 120
    run_last_script = staticmethod(hotkey.run_last_script)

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
            raise ValueError(f"{cls.kind} {ref!r} ist {'mehrdeutig' if hits else 'unbekannt'}: {[r[:2] for r in (hits or rows)][:40]}")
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
            raise ValueError("Takte zählen ab 1")
        return round((bar - 1) * self.info()["ppb"])

    def marker(self, bar: float, name: str) -> None:
        """Add a named time marker to the playlist, such as "Drop"."""
        self.bridge.call("arrangement.addAutoTimeMarker", self._ticks(bar), name)

    def select(self, bars: "tuple[float, float] | None") -> None:
        """Select a range in the playlist, which playback then loops. None clears it."""
        self.bridge.call("arrangement.selectionClear")
        if bars:
            a, b = self._ticks(bars[0]), self._ticks(bars[1])
            if b <= a:
                raise ValueError("bars=(Start, Ende) mit Start < Ende")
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
