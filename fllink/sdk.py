"""The commands a model writes code with."""
from __future__ import annotations

import json
import math
import os
import re
import struct
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import soundfile as sf

from . import audio, paths, plugindb, score
from .arrange import Labelled, ProjectCommands
from .bridge import Bridge, FLError
from .effects import EffectCommands
from .meters import MeterWatch

_K = 2.9974                                   # FL's fader curve: 0.8 is 0 dB, 1.0 is +5.6 dB
_UNITY = math.exp(0.8 * _K) - 1


def fader_to_db(v: float) -> float:
    return 20 * math.log10((math.exp(_K * v) - 1) / _UNITY) if v > 0 else -math.inf


def db_to_fader(db: float) -> float:
    return min(1.0, math.log(1 + 10 ** (db / 20) * _UNITY) / _K)


_NUMBER = re.compile(r"([-+]?(?:\d+\.?\d*|\.\d+|inf))\s*(k?)\s*(hz|ms|sec|s\b|db|%|:1)?", re.I)


def parse_value(text: str | None) -> tuple[float, str] | None:
    """'1.2 kHz' -> (1200, 'hz'), '0.5 s' -> (500, 'ms'), '-18.0dB' -> (-18, 'db')."""
    text = (text or "").replace(",", ".").replace("\u2212", "-").replace("∞", "inf")
    expand = re.match(r"\s*1\s*:\s*(\d+\.?\d*)\s*$", text)
    if expand and float(expand[1]) > 1:                       # an expander's "1:10.0" lies below "1.0:1"
        return 1 / float(expand[1]), ":1"
    m = _NUMBER.search(re.sub(r"\s*:\s*", ":", text))
    if not m:
        return None
    value, unit = float(m[1]) * (1000 if m[2] else 1), (m[3] or "").lower()
    return (value * 1000, "ms") if unit in ("s", "sec") else (value, unit)


class _DisplayLags(Exception):
    pass


class Effect:
    def __init__(self, fl: "FL", track: "Track", slot: int, plugin: str):
        self.fl, self.track, self.slot, self.plugin = fl, track, slot, plugin
        self._names: list[tuple[int, str]] | None = None
        self._lags = False
        self.added = False                                    # filled in by the effect commands
        self.report: dict[str, str] = {}
        self.problems: dict[str, str] = {}

    def __repr__(self):
        text = f"<{self.plugin} auf {self.track.name!r}, Slot {self.slot}{', neu' if self.added else ''}>"
        if self.report:
            text += f" eingestellt: {self.report}"
        if self.problems:
            text += f" NICHT EINGESTELLT: {self.problems}"
        return text

    def names(self) -> list[str]:
        if self._names is None:
            self.params()
        return [n for _, n in self._names]

    def params(self, search: str = "") -> list[dict]:
        """Parameters as {name, value 0..1, display}. Many VSTs have hundreds: pass a search word."""
        rows, start, total = [], 0, 1
        while start < total:
            page = self.fl.bridge.call("link.params", self.track.index, self.slot, start, 300)
            rows, start, total = rows + page["params"], start + 300, page["total"]
        self._names = [(r[0], r[1]) for r in rows]
        return [{"name": n, "value": round(v, 4), "display": d} for _, n, v, d in rows if search.lower() in n.lower()]

    def _index(self, name: str) -> int:
        if self._names is None:
            self.params()
        exact = [i for i, n in self._names if n.lower() == name.lower()]
        near = [(i, n) for i, n in self._names if name.lower() in n.lower()]
        if exact:
            return exact[0]
        if len(near) == 1:
            return near[0][0]
        raise ValueError(f"Parameter {name!r} in {self.plugin} " +
                         (f"ist mehrdeutig: {[n for _, n in near][:20]}" if near else "gibt es nicht. params() zeigt alle."))

    def _read(self, i: int) -> dict:
        _, name, value, display = self.fl.bridge.call("link.param", i, self.track.index, self.slot)
        return {"name": name, "value": round(value, 4), "display": display}

    def _write(self, i: int, value: float) -> dict:
        self.fl.bridge.call("plugins.setParamValue", float(value), i, self.track.index, self.slot, 0, False)
        return self._read(i)

    def get(self, name: str) -> dict:
        return self._read(self._index(name))

    def set(self, name: str, value: float | str) -> dict:
        """set("Threshold", 0.4) writes the raw 0..1 value. set("Threshold", "-18 dB") and
        set("Type", "Low pass") search for the setting whose display matches."""
        i = self._index(name)
        if not isinstance(value, str):
            if not 0 <= value <= 1:
                raise ValueError(f"Rohwerte liegen zwischen 0 und 1. Echte Einheiten als Text: set({name!r}, '{value} dB')")
            return self._write(i, value)
        before = self._read(i)
        try:
            if not self._lags:
                try:
                    return self._search(i, value, fast=True)
                except _DisplayLags:
                    self._lags = True
            return self._search(i, value, fast=False)
        except Exception:
            self._write(i, before["value"])
            raise

    def _probe(self, i: int, values: list[float], fast: bool) -> list[str]:
        """What the plugin displays at each raw value."""
        if not fast:
            return [self._write(i, v)["display"] or "" for v in values]
        ops = []
        for v in values:
            ops += [("plugins.setParamValue", [v, i, self.track.index, self.slot, 0, False]),
                    ("link.param", [i, self.track.index, self.slot])]
        return [row[3] or "" for row in self.fl.bridge.batch(ops)[1::2]]

    def _search(self, i: int, wanted: str, fast: bool) -> dict:
        """Find the raw value whose display matches. Most plugins update their display within one FL
        callback (fast). If not, every step needs a callback of its own."""
        def finish(v, expected):
            row = self._write(i, v)
            if fast and (row["display"] or "") != expected:
                raise _DisplayLags
            return row

        target = parse_value(wanted)
        steps = 16 if target else 128
        xs = [n / steps for n in range(steps + 1)]
        texts = self._probe(i, xs, fast)
        if fast and len(set(texts)) == 1:
            raise _DisplayLags
        for want in (lambda t: t.strip().lower() == wanted.strip().lower(),
                     lambda t: target is None and wanted.strip().lower() in t.lower()):
            hits = [n for n, t in enumerate(texts) if want(t)]
            if hits:                                          # the middle of a choice's range is safest
                run = [n for n in hits if texts[n] == texts[hits[0]]]
                mid = hits[0] if target else run[len(run) // 2]
                return finish(xs[mid], texts[mid])
        if target is None:
            raise ValueError(f"Keine Einstellung heißt {wanted!r}. Gesehen: {list(dict.fromkeys(texts))[:40]}")

        def numbers(xs, texts):
            out = []
            for x, t in zip(xs, texts):
                p = parse_value(t)
                if p and (not p[1] or not target[1] or p[1] == target[1]):
                    out.append((x, p[0], t))
            return out

        points, goal = numbers(xs, texts), target[0]
        if len({p[1] for p in points}) < 2:
            raise ValueError(f"{self.plugin} zeigt diesen Wert nicht in {target[1] or 'Zahlen'} an, sondern als "
                             f"{texts[0]!r} bis {texts[-1]!r}. Rohwert 0..1 setzen und nach Messung oder Gehör nachstellen.")
        low, high = min(p[1] for p in points), max(p[1] for p in points)
        if not low <= goal <= high:
            raise ValueError(f"{wanted} liegt außerhalb von {low:g} bis {high:g}.")
        inner, rounds = (15, 4) if fast else (1, 14)
        best = min(points, key=lambda p: abs(p[1] - goal))
        for _ in range(rounds):
            if best[1] == goal:
                break
            pair = next(((p, q) for p, q in zip(points, points[1:]) if min(p[1], q[1]) <= goal <= max(p[1], q[1])), None)
            if pair is None:
                break
            (lo, *_), (hi, *_) = pair
            xs = [lo + (hi - lo) * n / (inner + 1) for n in range(1, inner + 1)]
            points = [pair[0], *numbers(xs, self._probe(i, xs, fast)), pair[1]]
            best = min([best, *points], key=lambda p: abs(p[1] - goal))
        return finish(best[0], best[2])

    def mix(self, level: float) -> None:
        """Dry/wet of the slot, 0..1."""
        self.fl.bridge.call("mixer.setPluginMixLevel", self.track.index, self.slot, float(level))

    def bypass(self) -> None:
        """FL scripts cannot remove a plugin. Mix 0 takes it out of the sound."""
        self.mix(0)


class Track(EffectCommands, Labelled):
    module, kind = "mixer", "Spur"

    def info(self) -> dict:
        return self.fl.bridge.call("link.track", self.index)

    @property
    def fx(self) -> list[Effect]:
        return [Effect(self.fl, self, s["slot"], s["plugin"]) for s in self.fl.bridge.call("link.slots", self.index)]

    def volume(self, db: float | None = None, change: float | None = None) -> float:
        """Set the fader to `db`, or move it by `change` dB. Returns the new level in dB."""
        if change is not None:
            db = fader_to_db(self.fl.bridge.call("mixer.getTrackVolume", self.index)) + change
        if db is not None:
            self.fl.bridge.call("mixer.setTrackVolume", self.index, db_to_fader(db))
        return round(fader_to_db(self.fl.bridge.call("mixer.getTrackVolume", self.index)), 2)

    def pan(self, value: float) -> None:
        """-1 left to 1 right."""
        self.fl.bridge.call("mixer.setTrackPan", self.index, max(-1.0, min(1.0, float(value))))

    def mute(self, on: bool = True) -> None:
        self.fl.bridge.call("mixer.muteTrack", self.index, int(on))

    def eq(self, band: int, gain: float | None = None, freq: float | None = None, width: float | None = None) -> dict:
        """FL's built-in mixer EQ. band 0 low, 1 mid, 2 high; gain -18..18 dB, freq 10..16000 Hz, width 0..1.
        For EQ work use t.parametric_eq (Fruity Parametric EQ 2) instead; this is only for when the user asks for it."""
        ops = []
        if gain is not None:
            ops.append(("mixer.setEqGain", [self.index, band, max(0.0, min(1.0, (gain + 18) / 36))]))
        if freq is not None:
            ops.append(("mixer.setEqFrequency", [self.index, band,
                        math.log(1 + (max(10, min(16000, freq)) - 10) / 159.9) / math.log(101)]))
        if width is not None:
            ops.append(("mixer.setEqBandwidth", [self.index, band, max(0.0, min(1.0, width))]))
        if ops:
            self.fl.bridge.batch(ops)
        return self.info()["eq"][band]

    def add(self, plugin: str, preset: str | None = None) -> Effect:
        """Load an effect by name into the next free slot, with one of fl.presets(plugin) if given."""
        midi_file = self.fl.info()["midi_file"]
        file = plugindb.find_preset(plugin, preset, midi_file) if preset else plugindb.find(plugin)
        before = {s["slot"] for s in self.fl.bridge.call("link.slots", self.index)}
        rel = plugindb.relative_to_fl(file, midi_file)
        self.fl.bridge.call("ui.launchAudioEditor", False, "", self.index, rel, "", timeout=60)
        for _ in range(40):                                  # large VSTs take a moment to appear
            new = [s for s in self.fl.bridge.call("link.slots", self.index) if s["slot"] not in before]
            if new:
                return Effect(self.fl, self, new[0]["slot"], new[0]["plugin"])
            time.sleep(0.25)
        raise FLError(f"FL hat {plugin!r} nicht geladen. Sind alle Slots voll oder fragt das Plugin nach einer Lizenz?")

    def send(self, target: "str | int", level: float = 0.8) -> None:
        """Route to another mixer track. 0.8 is 0 dB, 0 makes a silent sidechain link."""
        t = self.fl.track(target).index
        self.fl.bridge.batch([("mixer.setRouteTo", [self.index, t, True, False]),
                              ("mixer.setRouteToLevel", [self.index, t, float(level)]),
                              ("mixer.afterRoutingChanged", [])])


@dataclass
class Multitrack:
    master: "audio.Clip | None"
    stems: dict[str, audio.Clip]
    overlaps: list[dict]
    silent: list[str]
    notes: "score.Notes | None" = None
    notes_problem: str = ""
    skipped: dict = field(default_factory=dict)     # track -> why FLLink Tap could not record it after its effects

    def summary(self) -> dict:
        keys = ("lufs", "true_peak_db", "bands_db", "stereo")
        return {"master": self.master.stats if self.master else None,
                "stems": {n: {k: c.stats.get(k) for k in keys} for n, c in self.stems.items()},
                "overlaps": self.overlaps[:20], "silent": self.silent,
                **({"skipped": self.skipped} if self.skipped else {}),
                "notes": self.notes_problem or (f"{sum(len(p['notes']) for p in self.notes.parts)} aus {self.notes.file.name}" if self.notes else "nicht angefordert")}

    def __repr__(self):
        return json.dumps(self.summary(), ensure_ascii=False)


def _safe(name: str) -> str:
    """A file name on macOS and Windows."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip(" .")
    return name[:80] or "Track"


def _write_audio(clip: "audio.Clip", target: Path, fmt: str) -> dict:
    """WAV 24 bit or MP3 320 kbit/s (libsndfile's LAME, which soundfile ships)."""
    x, rate = sf.read(clip.path, dtype="float32", always_2d=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "mp3":                                     # MP3 has no headroom above 0 dBFS: clip like a DAW export
        sf.write(target, x.clip(-1.0, 1.0), rate, format="MP3", subtype="MPEG_LAYER_III",
                 compression_level=0.0, bitrate_mode="CONSTANT")
    else:
        sf.write(target, x, rate, subtype="PCM_24")
    s = clip.stats
    return {"file": str(target), "seconds": round(clip.seconds, 2), "lufs": s.get("lufs"),
            "true_peak_db": s.get("true_peak_db")}


def _fl_window_title() -> str:
    """Windows only: FL's main window title, such as "Song.flp - FL Studio 2026", which names the project."""
    import sys
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes
    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if re.search(r"\.flp - FL Studio", buf.value):
                found.append(buf.value)
        return True

    try:
        user32.EnumWindows(visit, 0)
    except OSError:
        return ""
    return found[0] if found else ""


def _where(bars) -> str:
    return "ganzer Song" if bars == "full" else f"Takt {bars[0]:g}-{bars[1]:g}"


class FL(ProjectCommands):
    def __init__(self, bridge: Bridge | None = None, recorder=None):
        self.bridge = bridge or Bridge()
        if recorder is None:
            from .tap import PluginTap                       # default: our plug-in inside FL, no OS recording
            recorder = audio.LoopbackRecorder() if os.environ.get("FLLINK_CAPTURE") == "system" else PluginTap(self)
        self.recorder = recorder
        from .changelog import ChangeLog
        self.changes = ChangeLog(self)                       # what the AI changed in this project
        self.bridge.on_ops = self.changes.record
        self.outbox: list[audio.Clip | str] = []             # clips and notes waiting to be reported to the model
        self._count = 0

    # ---- project ----
    def info(self) -> dict:
        return self.bridge.call("link.info")

    def ensure_tap(self, track: "str | int" = 0) -> dict:
        """Start check: FLLink Tap in the last slot of the master (or the named track), without moving other plug-ins.
        Returns ok, slot, action, after (effects behind the tap) and a note. Recordings only use a tap with ok=True."""
        from . import tap
        return tap.ensure(self, self.track(track).index)

    def scan(self) -> list[dict]:
        """Every mixer track in use with level, pan, EQ, effects, channels and sends."""
        return self.bridge.call("link.scan")

    def track(self, ref: "str | int") -> Track:
        if isinstance(ref, int):
            return Track(self, ref, self.bridge.call("mixer.getTrackName", ref))
        if ref.lower() == "master":
            return Track(self, 0, "Master")
        rows = self.scan()
        hits = [r for r in rows if r["name"].lower() == ref.lower()] or \
               [r for r in rows if ref.lower() in r["name"].lower()]
        if len(hits) != 1:
            raise ValueError(f"Spur {ref!r} ist {'mehrdeutig' if hits else 'unbekannt'}: {[(r['index'], r['name']) for r in (hits or rows)]}")
        return Track(self, hits[0]["index"], hits[0]["name"])

    def plugins(self, search: str = "") -> list[str]:
        """Names of installed effects that `track.add()` can load."""
        return sorted(n for n in plugindb.effects() if search.lower() in n.lower())

    def presets(self, plugin: str, search: str = "") -> list[str]:
        """Presets that track.add(plugin, preset=...) can load."""
        found = plugindb.presets(plugin, self.info()["midi_file"])
        return sorted(n for n in found if search.lower() in n.lower())

    # ---- listening ----
    @contextmanager
    def _section(self, bars):
        """Set FL up to play `bars` and give a function that records one pass. Puts everything back afterwards.
        Its solo, mute, selection and tap steps are undone here, so the change log leaves them out."""
        with self.changes.quiet():
            with self._section_steps(bars) as found:
                yield found

    @contextmanager
    def _section_steps(self, bars):
        i, b = self.info(), self.bridge
        if i["recording"]:
            raise FLError("FL nimmt gerade auf. Erst stoppen.")
        if bars == "full":
            start, end, seconds = 0, None, float(i["song_seconds"])
        else:
            first, last = bars
            if not 1 <= first < last:
                raise ValueError("bars=(Start, Ende) mit 1 <= Start < Ende")
            start, end = round((first - 1) * i["ppb"]), round((last - 1) * i["ppb"])
            seconds = (end - start) / i["ppq"] * 60 / i["tempo"]
        if seconds <= 0:
            raise FLError("Die Playlist ist leer.")
        if seconds > 20 * 60:
            raise ValueError("Höchstens 20 Minuten am Stück.")
        rows = self.scan()
        unsolo = [("mixer.muteTrack", [r["index"], int(r["muted"])]) for r in rows]
        unsolo += [("mixer.soloTrack", [r["index"], 1, 3]) for r in rows if r["solo"]]
        selection = b.batch([("arrangement.selectionStart", []), ("arrangement.selectionEnd", [])])

        def record(solo: int | None = None, offset: int | None = None, tracks: "list[int] | None" = None):
            """(audio, meters, latency). Give the latency of the first pass to line later ones up with it.
            tracks=[...] records these mixer tracks in the same pass (FLLink Tap only): audio is then {index: array}."""
            meters = MeterWatch(b, {r["index"]: r["name"] for r in rows}, i["ppb"])

            def start_song():
                b.call("transport.start")
                meters.start()

            b.call("transport.setSongPos", start, 2)
            if solo:
                b.call("mixer.soloTrack", solo, 1, 3)
            try:
                if tracks:
                    x = self.recorder.record_tracks(tracks, seconds + 0.4, start_song)
                else:
                    x = self.recorder.record(seconds + 0.4, start_song)
            finally:
                meters.stop()
                b.batch([("transport.stop", [])] + ([("mixer.soloTrack", [solo, 0, 3]), *unsolo] if solo else []))
            if offset is not None:
                found = offset
            else:
                    found = 0 if getattr(self.recorder, "aligned", False) else audio.latency(x, 0.4)
            n = int(seconds * audio.RATE)
            if tracks:
                return {t: y[:n] for t, y in x.items()}, meters.result(), 0
            return x[found:][:n], meters.result(), found

        if i["playing"]:
            b.call("transport.stop")
        try:
            if i["loop_mode"] != 1:
                b.call("transport.setLoopMode")               # toggles pattern -> song
            b.call("ui.setFocused", 2)                        # else a focused Edison gets "play"
            if i["can_select"]:
                b.call("arrangement.selectionClear")
                if end is not None:
                    b.call("arrangement.selectionSet", start, end, False, True, False)
            yield record, seconds, rows, i
        finally:
            restore = []
            if i["can_select"]:
                restore.append(("arrangement.selectionClear", []))
                if selection[1] > selection[0] >= 0:
                    restore.append(("arrangement.selectionSet", [*selection, False, True, False]))
            if i["loop_mode"] != 1:
                restore.append(("transport.setLoopMode", []))
            b.batch([*restore, ("transport.setSongPos", [i["pos_ticks"], 2])])

    def _report(self, clip, bars) -> None:
        from .tap import PluginTap, report
        if isinstance(self.recorder, PluginTap):
            report(clip, _where(bars))

    def _clip(self, x, label: str, **extra) -> audio.Clip:
        self._count += 1
        path = paths.session_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-{self._count:03d}.wav"
        sf.write(path, x, audio.RATE, subtype="PCM_24")
        return audio.Clip(path, label, len(x) / audio.RATE, {**audio.measure(x), **extra})

    @staticmethod
    def _check(x):
        if len(x) == 0 or abs(x).max() < 1e-4:
            raise FLError("Die Aufnahme ist stumm. In FL 'FL Studio ASIO' als Gerät wählen (andere ASIO-Treiber "
                          "umgehen die Aufnahme) oder FLLINK_AUDIO_DEVICE auf FLs Ausgabegerät setzen.")

    def listen(self, bars: "tuple[float, float] | str" = "full", solo: "str | int | None" = None,
               label: str | None = None, hear: bool = True) -> audio.Clip:
        """Play and record. bars=(17, 25) is bar 17 up to the start of bar 25, "full" is the whole song.
        Recording runs in real time. hear=False only measures and reports nothing.
        stats holds loudness, true peak, spectrum and stereo of the recording, and under "tracks" what
        FL's mixer meters showed for every track during the same playback."""
        target = self.track(solo) if solo is not None else None
        with self._section(bars) as (record, *_):
            x, meters, _ = record(target.index if target else None)
        self._check(x)
        clip = self._clip(x, label or _where(bars) + (f", nur {target.name}" if target else ""), tracks=meters)
        self._report(clip, bars)
        if hear:
            self.outbox.append(clip)
        return clip

    def _title(self) -> str:
        try:
            return str(self.bridge.call("general.getProjectTitle") or "")
        except FLError:
            return ""

    def export(self, path: "str | Path", bars: "tuple[float, float] | str" = "full", format: str | None = None,
               stems: "bool | list[str | int]" = False, one_pass: bool = True) -> dict:
        """Render audio to files, through FLLink Tap, without FL's export dialog. Plays in real time.

        path: a file for the mixdown ("mix.mp3"), or a folder when stems are wanted.
        bars: (17, 25) is bar 17 up to the start of bar 25; "full" is the whole song.
        format: "wav" (24 bit) or "mp3" (320 kbit/s); by default from the file name, else wav.
        stems=True writes the master and every track that plays, each to its own file; stems=["Bass", "Kick"] only
        these. Stems are taken after the track's effects and scaled by its fader; pan is not applied.
        one_pass=True records all stems in ONE playback (loads FLLink Tap into the last slot of each track once).
        Returns the written files with length, LUFS and true peak."""
        path = Path(path).expanduser()
        fmt = (format or (path.suffix[1:] if path.suffix and not stems else "wav")).lower()
        if fmt not in ("wav", "mp3"):
            raise ValueError(f"Format {fmt!r} gibt es nicht: 'wav' oder 'mp3'.")
        where = _where(bars) if bars != "full" else "ganzer Song"
        if not stems:
            clip = self.listen(bars, label=f"Export, {where}", hear=False)
            target = path if path.suffix else path / f"{_safe(self._title() or 'FLLink Export')}.{fmt}"
            files = {"Master": _write_audio(clip, target, fmt)}
        else:
            if path.suffix:
                raise ValueError("Für Einzelspuren einen Ordner angeben, keine Datei.")
            m = self.multitrack(bars, tracks=None if stems is True else list(stems), hear=False, notes=False,
                                one_pass=one_pass, max_minutes=60)
            if m.master is None:
                raise FLError("Keine Aufnahme des Masters.")
            files = {"Master": _write_audio(m.master, path / f"00 Master.{fmt}", fmt)}
            for n, (label, clip) in enumerate(m.stems.items(), 1):
                files[label] = _write_audio(clip, path / f"{n:02d} {_safe(label)}.{fmt}", fmt)
            if m.silent:
                files["_silent"] = m.silent
            if m.skipped:
                files["_skipped"] = m.skipped
        return {"format": fmt, "range": where, "files": files}

    def multitrack(self, bars: "tuple[float, float]", tracks: "list[str | int] | None" = None, hear: "bool | list[str]" = True,
                   folder: "str | Path | None" = None, max_minutes: float = 10,
                   notes: "bool | str | Path" = True, one_pass: bool = False) -> "Multitrack":
        """The master plus every instrument on its own, lined up, measured and compared for overlaps.

        Without `folder` FL plays the section once for the master and once per track, in real time. Tracks that
        are silent in the section are skipped. With the FLLink Tap each track is recorded at its own insert (after its
        effects, scaled by its fader). With system capture the master's effects are off while single tracks play,
        because a compressor there would react differently to each of them.
        With `folder` the files come from FL's export with "Split mixer tracks" and no playback is needed.
        hear=["Kick", "Bass"] reports only these tracks; all of them are measured.
        notes=True adds the notes from the saved project if it is found, notes="song.mid" or a .flp names the file.
        one_pass=True records the master and all tracks in ONE playback with the FLLink Tap plug-in. It loads the tap behind
        the effects of every recorded track once (it stays, passes audio unchanged). A track where the tap cannot sit
        behind every effect is left out and named in .skipped with the reason, never measured before its effects. Stems are taken after the
        track's effects and scaled by its fader; pan is not applied. The master keeps its effects."""
        if bars == "full" and folder is None and not (one_pass and hasattr(self.recorder, "record_tracks")):
            raise ValueError("Der ganze Song als Einzelspuren dauert zu lange. Takte angeben oder folder= nutzen.")
        if folder is not None:
            return self._with_notes(self._from_folder(Path(folder), bars, tracks, hear), bars, notes, hear)
        wanted = [self.track(t).index for t in tracks] if tracks else None
        if one_pass and hasattr(self.recorder, "record_tracks"):
            return self._with_notes(self._one_pass(bars, wanted, hear), bars, notes, hear)
        stems, quiet, skipped = {}, [], {}
        with self._section(bars) as (record, seconds, rows, i):
            x, meters, offset = record()
            self._check(x)
            names = [r["name"] for r in rows]
            parts = []
            for r in rows:
                label = r["name"] if names.count(r["name"]) == 1 else f"{r['name']} ({r['index']})"
                if r["index"] == 0 or (r["index"] not in wanted if wanted else not r["channels"] or r["muted"]):
                    continue
                if meters and label not in meters and not wanted:
                    quiet.append(label)
                else:
                    parts.append((r["index"], label))
            if (minutes := (len(parts) + 1) * seconds / 60) > max_minutes:
                raise ValueError(f"{len(parts)} Spuren mal {seconds:.0f} s dauern {minutes:.0f} Minuten. Kürzeren Bereich oder "
                                 "tracks=[...] wählen, max_minutes erhöhen oder folder= nutzen.")
            # The plug-in tap records each track at its own insert, so the master (and the tap on it) stays as it is.
            # Other recorders hear the master, whose effects are switched off for the single tracks.
            own = hasattr(self.recorder, "record_tracks")
            volume = {r["index"]: r.get("volume_db") for r in rows}
            bypass = i["master_fx"] and not own
            if bypass:
                self.bridge.call("mixer.enableTrackSlots", 0, False)
            try:
                for index, label in parts:
                    time.sleep(self.pause)                    # let the previous track's reverb die away
                    if own:
                        try:
                            y = record(index, offset, tracks=[index])[0][index]
                        except RuntimeError as e:             # no tap behind this track's effects
                            skipped[label] = str(e)
                            continue
                        db = volume.get(index)
                        stems[label] = y * (10 ** (db / 20) if isinstance(db, (int, float)) else 1.0)
                    else:
                        stems[label] = record(index, offset)[0]
            finally:
                if bypass:
                    self.bridge.call("mixer.enableTrackSlots", 0, True)
        result = self._bundle(bars, x, stems, hear, quiet, {"tracks": meters})
        result.skipped = skipped
        return self._with_notes(result, bars, notes, hear)

    pause = 0.5

    def _one_pass(self, bars, wanted, hear) -> "Multitrack":
        with self._section(bars) as (record, seconds, rows, i):
            names = [r["name"] for r in rows]
            parts = {r["index"]: (r["name"] if names.count(r["name"]) == 1 else f"{r['name']} ({r['index']})", r)
                     for r in rows if r["index"] != 0 and (r["index"] in wanted if wanted else r["channels"] and not r["muted"])}
            found, meters, _ = record(tracks=[0, *parts])
        x = found.pop(0)
        skipped = {parts[t][0]: why for t, why in getattr(self.recorder, "problems", {}).items() if t in parts}
        self._check(x)
        stems, quiet = {}, []
        for index, y in found.items():
            label, row = parts[index]
            db = row.get("volume_db")
            y = y * (10 ** (db / 20) if isinstance(db, (int, float)) else 1.0)
            if len(y) == 0 or abs(y).max() < 1e-4:
                quiet.append(label)
            else:
                stems[label] = y
        result = self._bundle(bars, x, stems, hear, quiet, {"tracks": meters})
        result.skipped = skipped
        return result

    def _with_notes(self, result: "Multitrack", bars, notes, hear) -> "Multitrack":
        if notes is False:
            return result
        try:
            result.notes = self.notes(bars, file=None if notes is True else notes, hear=hear is not False)
        except (OSError, ValueError, struct.error, IndexError) as e:
            if notes is not True:                             # a file was named, so its failure matters
                raise
            result.notes_problem = f"keine Noten: {e}"
        return result

    def notes(self, bars: "tuple[float, float] | str" = "full", file: "str | Path | None" = None, hear: bool = False) -> score.Notes:
        """The notes that play in the range, per channel, from the saved project or a .flp/.mid file. print() shows them."""
        stale = False
        if file is None and os.environ.get("FLLINK_PROJECT"):
            file = os.environ["FLLINK_PROJECT"]
        if file is None:
            i = self.info()
            title = i["title"]                              # FL 26.1's API gives "FL Studio 2026", not the project:
            if ".flp" not in title.lower():                 # on Windows the main window's title names it
                title = _fl_window_title() or title
            file, stale = score.find_project(title, [paths.user_data() / "FL Studio" / "Projects"],
                                             paths.recent_projects()), i["unsaved"]
            if file is None:
                i["title"] = title
            if file is None:
                raise ValueError(f"Projektdatei zu {i['title']!r} nicht gefunden. Projekt speichern oder file='...' angeben.")
        found = score.load(file, bars)
        if stale:
            found.warnings.append("The project has unsaved changes. These notes are from the last save.")
        if hear:
            self.outbox.append(f"{_where(bars)}. {found}")
        return found

    def _from_folder(self, folder: Path, bars, tracks, hear) -> "Multitrack":
        files = sorted(folder.glob("*.wav"))
        if not files:
            raise ValueError(f"Keine .wav-Dateien in {folder}")
        shared = os.path.commonprefix([f.stem for f in files]) if len(files) > 1 else ""
        shared = shared[: max(shared.rfind(c) for c in "_- ") + 1]          # cut the song name at a separator only
        i = self.info()
        per_bar = i["ppb"] / i["ppq"] * 60 / i["tempo"]
        master, stems = None, {}
        for f in files:
            name, rate = f.stem[len(shared):] or f.stem, sf.info(str(f)).samplerate
            first, last = (0, -1) if bars == "full" else (round((n - 1) * per_bar * rate) for n in bars)
            x, _ = sf.read(str(f), start=first, stop=None if last == -1 else last, always_2d=True) \
                if first < sf.info(str(f)).frames else (None, 0)
            if x is None or abs(x).max(initial=0) < 1e-4:
                continue
            x = audio.to_rate(x, rate)
            if "master" in name.lower():
                master = x
            elif not tracks or name in tracks:
                stems[name] = x
        if master is None and not stems:
            raise ValueError("In diesem Bereich ist in keiner Datei etwas zu hören.")
        return self._bundle(bars, master, stems, hear, [], {})

    def _bundle(self, bars, master, stems: dict, hear, quiet: list, extra: dict) -> "Multitrack":
        where = _where(bars)
        clips = {n: self._clip(x, f"{where}, Einzelspur {n}") for n, x in stems.items() if abs(x).max(initial=0) >= 1e-4}
        result = Multitrack(self._clip(master, f"{where}, Master", **extra) if master is not None else None, clips,
                            audio.overlaps({n: stems[n] for n in clips}), quiet + [n for n in stems if n not in clips])
        loud = sorted(clips, key=lambda n: -(clips[n].stats["lufs"] or -99))
        if result.master is not None:
            self._report(result.master, bars)
        if hear is not False:
            unknown = set(hear if isinstance(hear, list) else []) - set(clips)
            if unknown:
                raise ValueError(f"hear: {sorted(unknown)} nicht dabei. Aufgenommen: {list(clips)}")
            self.outbox += ([result.master] if result.master else []) + [clips[n] for n in loud if hear is True or n in hear]
        return result

    def ab(self, before: audio.Clip, after: audio.Clip) -> dict:
        """Send both clips at equal loudness and return the measured difference."""
        self.outbox = [c for c in self.outbox if c not in (before, after)] + audio.level_matched([before, after])
        return audio.difference(before.stats, after.stats)

    # ---- undo ----
    def snapshot(self, name: str = "snapshot") -> dict:
        """Remember faders, pans, mutes, EQ, sends, plugin parameters, names, colours and channel routing
        of every mixer track, also the unused ones. Not notes, not markers."""
        rows = self.bridge.call("link.scan", True, timeout=30)
        for r in rows:
            for s in r["fx"]:
                fx = Effect(self, Track(self, r["index"], r["name"]), s["slot"], s["plugin"])
                fx.params()
                page, total, values = 0, 1, []
                while page < total:
                    got = self.bridge.call("link.params", r["index"], s["slot"], page, 300)
                    values += [[p[0], p[2]] for p in got["params"]]
                    page, total = page + 300, got["total"]
                s["params"] = values
        snap = {"labels": self.bridge.call("link.project"), "targets": self.bridge.call("link.targets"), "name": name, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "tracks": rows}
        safe = re.sub(r"[^\w-]+", "_", name)
        (paths.session_dir() / f"{safe}.json").write_text(json.dumps(snap), encoding="utf-8")
        return snap

    def restore(self, snap: "dict | str | Path") -> dict:
        """Set everything back. Plugins added since are bypassed, because scripts cannot remove them."""
        if not isinstance(snap, dict):
            p = Path(snap) if str(snap).endswith(".json") else paths.session_dir() / f"{snap}.json"
            snap = json.loads(p.read_text(encoding="utf-8"))
        current = self.snapshot("_vor_restore")
        now = {r["index"]: r for r in current["tracks"]}
        ops, skipped = [], []
        for key, what in (("channels", "Channel"), ("patterns", "Pattern"), ("playlist", "Track")):
            have, flags = {i: (n, c) for i, n, c in current["labels"][key]}, [True] * (key == "channels")
            for i, n, c in snap["labels"][key]:
                if i in have and have[i][0] != n:
                    ops.append((f"{key}.set{what}Name", [i, n, *flags]))
                if i in have and have[i][1] != c:
                    ops.append((f"{key}.set{what}Color", [i, c & 0xFFFFFF, *flags]))
        for old in snap["tracks"]:
            t = old["index"]
            cur = now.get(t, {"fx": [], "sends": [], "eq": [{}] * 3})
            for key, fn in (("volume", "mixer.setTrackVolume"), ("pan", "mixer.setTrackPan"),
                            ("name", "mixer.setTrackName"), ("color", "mixer.setTrackColor")):
                if cur.get(key) != old[key]:
                    ops.append((fn, [t, old[key]]))
            if cur.get("muted") != old["muted"]:
                ops.append(("mixer.muteTrack", [t, int(old["muted"])]))
            for b, (o, c) in enumerate(zip(old["eq"], cur["eq"])):
                for key, fn in (("gain", "mixer.setEqGain"), ("freq", "mixer.setEqFrequency"), ("width", "mixer.setEqBandwidth")):
                    if o[key] is not None and c.get(key) != o[key]:
                        ops.append((fn, [t, b, o[key]]))
            slots = {s["slot"]: s for s in cur["fx"]}
            for s in old["fx"]:
                c = slots.pop(s["slot"], None)
                if c is None or c["plugin"] != s["plugin"]:
                    skipped.append(f"Spur {t}, Slot {s['slot']}: {s['plugin']} ist nicht mehr da")
                    continue
                have = dict(map(tuple, c["params"]))
                ops += [("plugins.setParamValue", [v, i, t, s["slot"], 0, False]) for i, v in s["params"] if have.get(i) != v]
                if s["mix"] is not None and c["mix"] != s["mix"]:
                    ops.append(("mixer.setPluginMixLevel", [t, s["slot"], s["mix"]]))
            ops += [("mixer.setPluginMixLevel", [t, s, 0.0]) for s in slots]
            was, has = dict(map(tuple, old["sends"])), dict(map(tuple, cur["sends"]))
            routes = [("mixer.setRouteTo", [t, d, False, False]) for d in has if d not in was]
            for d, level in was.items():
                if has.get(d, -1) != level:
                    routes.append(("mixer.setRouteTo", [t, d, True, False]))
                    if level is not None:
                        routes.append(("mixer.setRouteToLevel", [t, d, level]))
            ops += routes + ([("mixer.afterRoutingChanged", [])] if routes else [])
        was = dict(map(tuple, snap.get("targets", [])))
        for c, t in current.get("targets", []):
            if c in was and was[c] != t:
                ops.append(("channels.setTargetFxTrack", [c, was[c], True]))
        known = {r["index"] for r in snap["tracks"]}
        for t, cur in now.items():                            # a track that was unused before
            if t not in known:
                ops += [("mixer.setPluginMixLevel", [t, s["slot"], 0.0]) for s in cur["fx"]]
        for n in range(0, len(ops), 100):
            self.bridge.batch(ops[n: n + 100])
        return {"changes": len(ops), "skipped": skipped}
