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

from . import audio, paths, plugindb, score, tap
from .arrange import Labelled, ProjectCommands
from .bridge import Bridge, FLError
from .effects import EffectCommands
from .fx.base import Effect, parse_value  # noqa: F401  (their home is fllink.fx.base; these names stay valid)
from .meters import MeterWatch
from .platforms import current as platform
from .skills import SkillCommands

_K = 2.9974                                   # FL's fader curve: 0.8 is 0 dB, 1.0 is +5.6 dB
_UNITY = math.exp(0.8 * _K) - 1
TAKES = 3                                     # recordings before FLLink gives up when FL's playback is interrupted


def fader_to_db(v: float) -> float:
    return 20 * math.log10((math.exp(_K * v) - 1) / _UNITY) if v > 0 else -math.inf


def db_to_fader(db: float) -> float:
    return min(1.0, math.log(1 + 10 ** (db / 20) * _UNITY) / _K)


class Track(EffectCommands, Labelled):
    module, kind = "mixer", "Track"

    def info(self) -> dict:
        return self.fl.bridge.call("link.track", self.index)

    @property
    def fx(self) -> list[Effect]:
        from . import fx
        return [fx.wrap(self.fl, self, s["slot"], s["plugin"]) for s in self.fl.bridge.call("link.slots", self.index)]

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

    def stereo(self, separation: float | None = None) -> float:
        """The mixer track's stereo separation: -1 fully mono (centred), 0 unchanged, 1 fully separated. Read back."""
        if separation is not None:
            if not -1 <= separation <= 1:
                raise ValueError("separation is -1 (mono) .. 1 (wide)")
            self.fl.bridge.call("mixer.setTrackStereoSep", self.index, float(separation))
        return round(self.fl.bridge.call("mixer.getTrackStereoSep", self.index), 4)

    def polarity(self, inverted: bool | None = None) -> bool:
        """Invert the track's polarity (phase) or read it. Read back."""
        if inverted is not None:
            self.fl.bridge.call("mixer.revTrackPolarity", self.index, bool(inverted))
        return bool(self.fl.bridge.call("mixer.isTrackRevPolarity", self.index))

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
                from . import fx
                return fx.wrap(self.fl, self, new[0]["slot"], new[0]["plugin"])
            time.sleep(0.25)
        raise FLError(f"FL did not load {plugin!r}. Are all slots full, or does the plug-in ask for a license?")

    def route_to(self, target: str | int, level: float = 0.8) -> dict:
        """Play through a bus INSTEAD of straight to the master: route to `target` and remove the direct route to the
        master, so the bus is not doubled. send() adds a route and keeps the master route (for reverb sends).
        Read back: {"to", "master_route"}."""
        t = self.fl.track(target).index
        if t == self.index:
            raise ValueError("A track cannot route to itself")
        b = self.fl.bridge
        ops = [("mixer.setRouteTo", [self.index, t, True, False]), ("mixer.setRouteToLevel", [self.index, t, float(level)])]
        if t != 0:
            ops.append(("mixer.setRouteTo", [self.index, 0, False, False]))
        b.batch([*ops, ("mixer.afterRoutingChanged", [])])
        on, master = b.batch([("mixer.getRouteSendActive", [self.index, t]), ("mixer.getRouteSendActive", [self.index, 0])])
        if not on or (t != 0 and master):
            raise FLError(f"FL did not take the routing of {self.name!r} to track {t} (route on: {bool(on)}, "
                          f"master route still on: {bool(master)}).")
        return {"to": t, "master_route": bool(master)}

    def send(self, target: str | int, level: float = 0.8) -> None:
        """Route to another mixer track. 0.8 is 0 dB, 0 makes a silent sidechain link. The route to the master
        stays: right for reverb and delay sends; for a group bus use route_to()."""
        t = self.fl.track(target).index
        self.fl.bridge.batch([("mixer.setRouteTo", [self.index, t, True, False]),
                              ("mixer.setRouteToLevel", [self.index, t, float(level)]),
                              ("mixer.afterRoutingChanged", [])])


@dataclass
class Multitrack:
    master: audio.Clip | None
    stems: dict[str, audio.Clip]
    overlaps: list[dict]
    silent: list[str]
    notes: score.Notes | None = None
    notes_problem: str = ""
    skipped: dict = field(default_factory=dict)     # track -> why FLLink Tap could not record it after its effects

    def summary(self) -> dict:
        keys = ("lufs", "true_peak_db", "bands_db", "stereo")
        return {"master": self.master.stats if self.master else None,
                "stems": {n: {k: c.stats.get(k) for k in keys} for n, c in self.stems.items()},
                "overlaps": self.overlaps[:20], "silent": self.silent,
                **({"skipped": self.skipped} if self.skipped else {}),
                "notes": self.notes_problem or (f"{sum(len(p['notes']) for p in self.notes.parts)} from {self.notes.file.name}" if self.notes else "not requested")}

    def __repr__(self):
        return json.dumps(self.summary(), ensure_ascii=False)


def _safe(name: str) -> str:
    """A file name on macOS and Windows."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip(" .")
    return name[:80] or "Track"


def _write_audio(clip: audio.Clip, target: Path, fmt: str, overwrite: bool = False) -> dict:
    """WAV 24 bit or MP3 320 kbit/s (libsndfile's LAME, which soundfile ships). The numbers returned are measured
    on the written file, not taken from the recording: PCM and MP3 clip above 0 dBFS and MP3 changes peaks."""
    if target.exists() and not overwrite:
        raise FileExistsError(f"{target} exists. Choose another name, or pass overwrite=True.")
    x, rate = sf.read(clip.path, dtype="float32", always_2d=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "mp3":                                     # MP3 has no headroom above 0 dBFS: clip like a DAW export
        sf.write(target, x.clip(-1.0, 1.0), rate, format="MP3", subtype="MPEG_LAYER_III",
                 compression_level=0.0, bitrate_mode="CONSTANT")
    else:
        sf.write(target, x, rate, subtype="PCM_24")
    s = audio.measure(target)
    out = {"file": str(target), "seconds": round(clip.seconds, 2), "lufs": s.get("lufs"),
           "true_peak_db": s.get("true_peak_db"), "source_true_peak_db": clip.stats.get("true_peak_db")}
    over = int((abs(x) > 1.0).sum())
    if over:
        out["clipped_samples"] = over
        out["warning"] = f"{over} samples were above 0 dBFS and are clipped in this file."
    return out


def _where(bars) -> str:
    return "whole song" if bars == "full" else f"bars {bars[0]:g}-{bars[1]:g}"


class FL(ProjectCommands, SkillCommands):
    def __init__(self, bridge: Bridge | None = None, recorder=None):
        self.bridge = bridge or Bridge()
        if recorder is None:
            from .tap import PluginTap                       # our plug-in inside FL; FLLink never records from the OS
            recorder = PluginTap(self)
        self.recorder = recorder
        from .changelog import ChangeLog
        self.changes = ChangeLog(self)                       # what the AI changed in this project
        self.bridge.on_ops = self.changes.record
        self.outbox: list[audio.Clip | str] = []             # clips and notes waiting to be reported to the model
        self._count = 0

    # ---- project ----
    def info(self) -> dict:
        return self.bridge.call("link.info")

    def ensure_tap(self, track: str | int = 0) -> dict:
        """Start check: FLLink Tap in the last slot of the master (or the named track), without moving other plug-ins.
        Returns ok, slot, action, after (effects behind the tap) and a note. Recordings only use a tap with ok=True."""
        from . import tap
        return tap.ensure(self, self.track(track).index)

    def busy(self, reason: str, seconds: float | None = None, keys: bool = False):
        """with fl.busy("Sorting the mixer", seconds=20, keys=True): ... FLLink Tap's window comes to the front and
        warns the user not to touch mouse and keyboard, with the time left. Use it around anything that presses keys
        or must not be disturbed. Yields update(reason=None, seconds=None)."""
        from . import tap
        return tap.busy(self, reason, seconds, keys)

    def tap_window(self, open_on_job: bool | None = None) -> dict:
        """Open FLLink Tap's window on the master now. open_on_job=True/False switches whether the connector opens it
        by itself when a job starts after a quiet spell (default on). Returns the setting and the slot."""
        from . import tap
        data = tap.set_open_on_job(open_on_job) if open_on_job is not None else tap.settings()
        if open_on_job is not False:
            data["slot"] = tap.open_window(self)
        return data

    def scan(self) -> list[dict]:
        """Every mixer track in use with level, pan, EQ, effects, channels and sends."""
        return self.bridge.call("link.scan")

    def track(self, ref: str | int) -> Track:
        if isinstance(ref, int):
            return Track(self, ref, self.bridge.call("mixer.getTrackName", ref))
        if ref.lower() == "master":
            return Track(self, 0, "Master")
        rows = self.scan()
        hits = [r for r in rows if r["name"].lower() == ref.lower()] or \
               [r for r in rows if ref.lower() in r["name"].lower()]
        if not hits:                                           # an empty track (no channel, effect or route yet)
            hits = [r for r in self._all_tracks() if r["name"].lower() == ref.lower()]
        if len(hits) != 1:
            raise ValueError(f"Track {ref!r} is {'ambiguous' if hits else 'unknown'}: {[(r['index'], r['name']) for r in (hits or rows)]}")
        return Track(self, hits[0]["index"], hits[0]["name"])

    def _seconds(self, start: int, end: int, i: dict) -> float:
        """Seconds between two song positions (ticks). With one tempo all through: ticks / PPQ * 60 / tempo. Else
        the song has tempo changes: FLLink adds bar by bar with
        the tempo FL plays there (tempo_at). FLLink looks at the song start, the range's start, middle and end; if
        all play the current tempo, one tempo is used. [Live untested: tempo_at while stopped.]"""
        plain = (end - start) / i["ppq"] * 60 / i["tempo"]
        if i.get("playing"):
            return plain
        try:
            probe = {self.tempo_at(at / i["ppb"] + 1) for at in (0, start, (start + end) // 2, max(start, end - 1))}
        except FLError:
            return plain
        if all(abs(b - i["tempo"]) < 0.01 for b in probe):
            return plain
        total, at = 0.0, start
        while at < end:
            step = min(end, (at // i["ppb"] + 1) * i["ppb"]) - at
            try:
                bpm = self.tempo_at(at / i["ppb"] + 1)
            except FLError:                                    # playing: fall back to one tempo
                return plain
            total += step / i["ppq"] * 60 / bpm
            at += step
        return total

    def _all_tracks(self) -> list[dict]:
        total = self.bridge.call("mixer.trackCount") - 1               # the last one is "Current"
        names = self.bridge.batch([("mixer.getTrackName", [i]) for i in range(total)])
        return [{"index": i, "name": n} for i, n in enumerate(names)]

    def ensure_mixer_track(self, name: str, color=None) -> Track:
        """The mixer track called `name`: the existing one, else the next free insert (no channel, effect or route,
        default name), renamed and coloured. Read back."""
        rows = self._all_tracks()
        hit = [r for r in rows if r["name"].lower() == name.lower()]
        if len(hit) > 1:
            raise ValueError(f"{len(hit)} mixer tracks are called {name!r}: {[r['index'] for r in hit]}")
        if hit:
            index = hit[0]["index"]
        else:
            used = {r["index"] for r in self.scan()}
            free = [r["index"] for r in rows if r["index"] > 0 and r["index"] not in used
                    and re.fullmatch(r"Insert \d+", r["name"] or "Insert 0")]
            if not free:
                raise FLError("No free mixer track left (all have a channel, an effect, a route or a name).")
            index = free[0]
            self.bridge.call("mixer.setTrackName", index, name)
        if color is not None:
            from .arrange import color as to_color
            self.bridge.call("mixer.setTrackColor", index, to_color(color))
        got = self.bridge.call("mixer.getTrackName", index)
        if got != name:
            raise FLError(f"FL kept the name {got!r} for mixer track {index}, not {name!r}.")
        return Track(self, index, got)

    def plugins(self, search: str = "") -> list[str]:
        """Names of installed effects that `track.add()` can load."""
        return sorted(n for n in plugindb.effects() if search.lower() in n.lower())

    def instruments(self, search: str = "") -> list[str]:
        """Names of installed instruments (FL's own and scanned plug-ins) for fl.ensure_channel(name, instrument)."""
        return sorted(n for n in plugindb.instruments() if search.lower() in n.lower())

    def samples(self, search: str = "", measure: bool = False, limit: int = 50) -> list[dict]:
        """Samples in FL's Packs (and folders in the "sample_roots" setting) whose path holds every word of
        `search`: [{"item", "file"}]; item goes to fl.ensure_channel/channel.load. measure=True adds the length,
        loudness, true peak and spectrum (bands_db) of each file, read from disk without FL."""
        rows = plugindb.samples(self.info()["midi_file"], search, limit)
        if measure:
            for r in rows:
                try:
                    s = audio.measure(r["file"])
                    r.update({k: s.get(k) for k in ("seconds", "lufs", "true_peak_db", "bands_db") if k in s})
                except Exception as e:                       # a file soundfile cannot read
                    r["error"] = str(e)[:120]
        return rows

    def presets(self, plugin: str, search: str = "") -> list[str]:
        """Presets that track.add(plugin, preset=...) can load."""
        found = plugindb.presets(plugin, self.info()["midi_file"])
        return sorted(n for n in found if search.lower() in n.lower())

    # ---- listening ----
    @contextmanager
    def _section(self, bars, preroll: float = 0):
        """Set FL up to play `bars` and give a function that records one pass. Puts everything back afterwards.
        Its solo, mute, selection and tap steps are undone here, so the change log leaves them out.
        preroll: bars played before the range and cut off, so reverbs, delays and compressors are already running."""
        with self.changes.quiet(), self.busy("Recording") as update, self._section_steps(bars, preroll, update) as found:
            yield found

    @contextmanager
    def _section_steps(self, bars, preroll: float = 0, update=None):
        i, b = self.info(), self.bridge
        if i["recording"]:
            raise FLError("FL is recording. Stop it first.")
        if bars == "full":
            # song_seconds is whole seconds in FL 26.1 (108 for a song of 108.387 s); song_ms is exact
            start, end = 0, None
            seconds = i["song_ms"] / 1000 if isinstance(i.get("song_ms"), (int, float)) else float(i["song_seconds"])
        else:
            first, last = bars
            if not 1 <= first < last:
                raise ValueError("bars=(start, end) with 1 <= start < end")
            start, end = round((first - 1) * i["ppb"]), round((last - 1) * i["ppb"])
            seconds = self._seconds(start, end, i)
        if seconds <= 0:
            raise FLError("The playlist is empty.")
        if preroll < 0:
            raise ValueError("preroll is a number of bars >= 0")
        pre_ticks = min(start, round(preroll * i["ppb"]))
        pre = self._seconds(start - pre_ticks, start, i) if pre_ticks else 0.0
        if seconds > 20 * 60:
            raise ValueError("At most 20 minutes in one go.")
        rows = self.scan()
        unsolo = [("mixer.muteTrack", [r["index"], int(r["muted"])]) for r in rows]
        unsolo += [("mixer.soloTrack", [r["index"], 1, 3]) for r in rows if r["solo"]]
        selection = b.batch([("arrangement.selectionStart", []), ("arrangement.selectionEnd", [])])

        def record(solo: int | None = None, offset: int | None = None, tracks: list[int] | None = None,
                   inputs: bool = False):
            """(audio, meters, latency). Give the latency of the first pass to line later ones up with it.
            tracks=[...] records these mixer tracks in the same pass (FLLink Tap only): audio is then {index: array}."""
            meters = MeterWatch(b, {r["index"]: r["name"] for r in rows}, i["ppb"], start, end)

            def start_song():
                # transport.start is play/pause: if the user just pressed Play too, it would pause (Tim). So stop a
                # playback that runs, put the position back, start and check that FL plays.
                if b.call("transport.isPlaying"):
                    b.batch([("transport.stop", []), ("transport.setSongPos", [start - pre_ticks, 2])])
                b.call("transport.start")
                if not b.call("transport.isPlaying"):
                    b.batch([("transport.setSongPos", [start - pre_ticks, 2]), ("transport.start", [])])
                meters.start()

            b.call("transport.setSongPos", start - pre_ticks, 2)
            if update:
                update(f"Recording: {_where(bars)}" + (f", track {solo} solo" if solo else ""), pre + seconds + 0.4)
            if solo:
                b.call("mixer.soloTrack", solo, 1, 3)
            from .tap import Interrupted
            try:
                for attempt in range(1, TAKES + 1):
                    try:
                        if inputs:
                            x = self.recorder.record_stems(pre + seconds + 0.4, start_song)
                        elif tracks:
                            x = self.recorder.record_tracks(tracks, pre + seconds + 0.4, start_song)
                        else:
                            x = self.recorder.record(pre + seconds + 0.4, start_song)
                        break
                    except Interrupted as e:          # Tim: user and model pressed Play at the same time
                        meters.stop()
                        b.call("transport.stop")
                        if attempt == TAKES:
                            raise FLError(f"Recording failed {TAKES} times: {e}. FLLink needs FL's transport to "
                                          "itself while it records; nothing was measured.") from e
                        if update:
                            update(f"Playback was interrupted ({e}). Recording again: please do not press Play or "
                                   "Stop in FL.", pre + seconds + 0.4)
                        meters = MeterWatch(b, {r["index"]: r["name"] for r in rows}, i["ppb"], start, end)
                        b.call("transport.setSongPos", start - pre_ticks, 2)
            finally:
                meters.stop()
                b.batch([("transport.stop", [])] + ([("mixer.soloTrack", [solo, 0, 3]), *unsolo] if solo else []))
            if offset is not None:
                found = offset
            else:
                    found = 0 if getattr(self.recorder, "aligned", False) else audio.latency(x, 0.4)
            n, skip = int(seconds * audio.RATE), round(pre * audio.RATE)
            if tracks or inputs:
                return {t: y[skip:][:n] for t, y in x.items()}, meters.result(), 0
            return x[found + skip:][:n], meters.result(), found

        if i["playing"]:
            b.call("transport.stop")
        try:
            if i["loop_mode"] != 1:
                b.call("transport.setLoopMode")               # toggles pattern -> song
            b.call("ui.setFocused", 2)                        # else a focused Edison gets "play"
            if i["can_select"]:
                b.call("arrangement.selectionClear")
                if end is not None:
                    b.call("arrangement.selectionSet", start - pre_ticks, end, False, True, False)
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
        sf.write(path, x, audio.RATE, subtype="FLOAT")      # 32-bit float keeps levels above 0 dBFS as recorded
        peak = float(abs(x).max(initial=0.0))
        stats = {**audio.measure(x), "sample_peak_db": round(20 * math.log10(peak), 2) if peak > 0 else None, **extra}
        if peak > 1.0:
            stats["warning"] = ("Sample peaks above 0 dBFS: a 24-bit WAV or MP3 export clips them. Lower the master "
                                "or set a limiter ceiling before exporting.")
        return audio.Clip(path, label, len(x) / audio.RATE, stats)

    @staticmethod
    def _check(x):
        if len(x) == 0 or abs(x).max() < 1e-4:
            raise FLError("The recording is silent. Check that something plays in this range and that FLLink Tap is "
                          "active in the master's last slot (`fllink doctor`).")

    def listen(self, bars: tuple[float, float] | str = "full", solo: str | int | None = None,
               label: str | None = None, hear: bool = True, preroll: float = 0) -> audio.Clip:
        """Play and record. bars=(17, 25) is bar 17 up to the start of bar 25, "full" is the whole song.
        Recording runs in real time. hear=False only measures and reports nothing.
        stats holds loudness, true peak, spectrum and stereo of the recording, and under "tracks" what
        FL's mixer meters showed for every track during the same playback (FL's display scale, not sample peaks).
        preroll=1 plays one bar before the range and cuts it off, so reverb and delay tails from before are in it."""
        target = self.track(solo) if solo is not None else None
        with self._section(bars, preroll) as (record, *_):
            x, meters, _ = record(target.index if target else None)
        self._check(x)
        clip = self._clip(x, label or _where(bars) + (f", only {target.name}" if target else ""), tracks=meters)
        self._report(clip, bars)
        if hear:
            self.outbox.append(clip)
        return clip

    def _title(self) -> str:
        try:
            return str(self.bridge.call("general.getProjectTitle") or "")
        except FLError:
            return ""

    def export(self, path: str | Path, bars: tuple[float, float] | str = "full", format: str | None = None,
               stems: bool | list[str | int] = False, one_pass: bool = False, preroll: float = 0,
               overwrite: bool = False, offline: bool = False, timeout: float = 900) -> dict:
        """Render audio to files, through FLLink Tap, without FL's export dialog. Plays in real time.

        path: a file for the mixdown ("mix.mp3"), or a folder when stems are wanted.
        bars: (17, 25) is bar 17 up to the start of bar 25; "full" is the whole song.
        format: "wav" (24 bit) or "mp3" (320 kbit/s); by default from the file name, else wav.
        stems=True writes the master and every track that plays, each to its own file; stems=["Bass", "Kick"] only
        these. Each stem is the track soloed and recorded at the master's FLLink Tap: its effects, fader, pan and buses
        are in it, the master's own effects are not. One playback per stem, in real time.
        one_pass=True records all stems in ONE playback instead, but needs FLLink Tap in the LAST slot of every track
        (tracks without it are left out, see "_skipped"); those stems have no pan and no bus effects.
        preroll=1 starts one bar early and cuts it off, so tails of reverb and delay from before the range are in it.
        overwrite=False refuses to replace an existing file. Returns the written files with length, and LUFS and true
        peak MEASURED ON EACH FILE (source_true_peak_db is the recording's), plus a warning if samples clipped.

        offline=True: faster than real time, for long songs. FL renders with its own export and FLLink Tap records
        it. FL's API cannot start that export, so FLLink Tap asks the user to press Ctrl+R and Start, and FLLink
        waits (up to `timeout` seconds) and writes the files itself; same answer as without offline. stems=True
        then needs FLLink Stems in the master's last slot (its aux inputs become the stems)."""
        path = Path(path).expanduser()
        fmt = (format or (path.suffix[1:] if path.suffix and not stems else "wav")).lower()
        if fmt not in ("wav", "mp3"):
            raise ValueError(f"There is no format {fmt!r}: 'wav' or 'mp3'.")
        if offline:
            from .export import offline as off
            if stems not in (False, True):
                raise ValueError("offline=True records all aux inputs of FLLink Stems; stems=True or False.")
            if stems and path.suffix:
                raise ValueError("For single tracks give a folder, not a file.")
            target = path if path.suffix or stems else path / f"{_safe(self._title() or 'FLLink Export')}.{fmt}"
            off.arm(self, target, bars if bars == "full" else list(bars), fmt, bool(stems), overwrite)
            return off.collect(self, timeout)
        where = _where(bars) if bars != "full" else "whole song"
        if not stems:
            target = path if path.suffix else path / f"{_safe(self._title() or 'FLLink Export')}.{fmt}"
            if target.exists() and not overwrite:                 # check before the real-time recording
                raise FileExistsError(f"{target} exists. Choose another name, or pass overwrite=True.")
            clip = self.listen(bars, label=f"Export, {where}", hear=False, preroll=preroll)
            files = {"Master": _write_audio(clip, target, fmt, overwrite)}
        else:
            if path.suffix:
                raise ValueError("For single tracks give a folder, not a file.")
            old = sorted(path.glob(f"[0-9][0-9] *.{fmt}")) if path.is_dir() else []
            if old and not overwrite:
                raise FileExistsError(f"{path} already holds stems ({old[0].name}, ...). Choose another folder, or pass "
                                      "overwrite=True.")
            m = self.multitrack(bars, tracks=None if stems is True else list(stems), hear=False, notes=False,
                                one_pass=one_pass, max_minutes=60, preroll=preroll)
            if m.master is None:
                raise FLError("No recording of the master.")
            files = {"Master": _write_audio(m.master, path / f"00 Master.{fmt}", fmt, overwrite)}
            for n, (label, clip) in enumerate(m.stems.items(), 1):
                files[label] = _write_audio(clip, path / f"{n:02d} {_safe(label)}.{fmt}", fmt, overwrite)
            if m.silent:
                files["_silent"] = m.silent
            if m.skipped:
                files["_skipped"] = m.skipped
        return {"format": fmt, "range": where, "files": files}

    def export_finish(self, timeout: float = 900) -> dict:
        """Second step of export(..., offline=True): wait until FL's export has been rendered through FLLink Tap,
        then write the files (same answer as export). The tap stays armed if nothing arrives in time."""
        from .export import offline as off
        return off.collect(self, timeout)

    def multitrack(self, bars: tuple[float, float], tracks: list[str | int] | None = None, hear: bool | list[str] = True,
                   folder: str | Path | None = None, max_minutes: float = 10,
                   notes: bool | str | Path = True, one_pass: bool = False, preroll: float = 0) -> Multitrack:
        """The master plus every instrument on its own, lined up, measured and compared for overlaps.

        FLLink Tap sits only on the master, in its last slot. FL plays the section once for the master and once per
        track with that track soloed, in real time, so each stem has the track's effects, fader, pan, sends and buses.
        The master's own effects are taken out for the single tracks (a compressor there would react to each alone)
        and put back afterwards. Tracks that are silent in the section are skipped.
        With `folder` the files come from FL's export with "Split mixer tracks" and no playback is needed.
        hear=["Kick", "Bass"] reports only these tracks; all of them are measured.
        notes=True adds the notes from the saved project if it is found, notes="song.mid" or a .flp names the file.
        one_pass=True (option) records the master and all tracks in ONE playback, but only tracks that have FLLink Tap
        in their LAST slot; the others are left out and named in .skipped. Those stems are taken after the track's
        effects, scaled by its fader, without pan and bus effects. The master keeps its effects.
        preroll=1 plays one bar before the range and cuts it off."""
        if bars == "full" and folder is None and not (one_pass and hasattr(self.recorder, "record_tracks")):
            raise ValueError("The whole song as single tracks takes too long. Give bars or use folder=.")
        if folder is not None:
            return self._with_notes(self._from_folder(Path(folder), bars, tracks, hear), bars, notes, hear)
        wanted = [self.track(t).index for t in tracks] if tracks else None
        if one_pass and hasattr(self.recorder, "record_tracks"):
            return self._with_notes(self._one_pass(bars, wanted, hear, preroll), bars, notes, hear)
        stems, quiet, skipped = {}, [], {}
        with self._section(bars, preroll) as (record, seconds, rows, i):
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
                raise ValueError(f"{len(parts)} tracks times {seconds:.0f} s take {minutes:.0f} minutes. Choose a shorter range or "
                                 "tracks=[...], raise max_minutes or use folder=.")
            # Every track is soloed in turn and recorded at the master, so its insert effects, pan, sends and buses
            # are all in it. The master's own effects are taken out meanwhile, because a compressor or limiter there
            # would react to each track alone: FLLink Tap's slot stays, the others go to mix 0 and come back after.
            from .tap import NAME
            own = hasattr(self.recorder, "record_tracks")
            master = next((r for r in rows if r["index"] == 0), {"fx": []})
            dry = [f for f in master.get("fx", []) if f["plugin"] != NAME and (f.get("mix") or 0) > 0] if own else []
            bypass = i["master_fx"] and not own
            if bypass:
                self.bridge.call("mixer.enableTrackSlots", 0, False)
            if dry:
                self.bridge.batch([("mixer.setPluginMixLevel", [0, f["slot"], 0.0]) for f in dry])
            try:
                for index, label in parts:
                    time.sleep(self.pause)                    # let the previous track's reverb die away
                    stems[label] = record(index, offset)[0]
            finally:
                if bypass:
                    self.bridge.call("mixer.enableTrackSlots", 0, True)
                if dry:
                    self.bridge.batch([("mixer.setPluginMixLevel", [0, f["slot"], float(f["mix"])]) for f in dry])
        result = self._bundle(bars, x, stems, hear, quiet, {"tracks": meters})
        result.skipped = skipped
        return self._with_notes(result, bars, notes, hear)

    pause = 0.5

    def stems_sidechain(self, bars: tuple[float, float] | str, hear: bool | list[str] = True,
                        preroll: float = 0) -> Multitrack:
        """PROTOTYPE: master and up to 16 stems in ONE playback through "FLLink Stems" in the master's last slot.
        In FL the tracks must reach the master's plug-in inputs: route or sidechain them to the master, then in
        FLLink Stems' wrapper Processing > Auto map inputs. Input n is the n-th lowest track routed into the master;
        the labels say which track that probably is. Check them by ear before trusting them."""
        if not hasattr(self.recorder, "record_stems"):
            raise FLError("Needs FLLink Tap's recorder.")
        with self._section(bars, preroll) as (record, _seconds, rows, _i):
            found, meters, _ = record(inputs=True)
        x = found.pop(0)
        self._check(x)
        feeding = sorted(r["index"] for r in rows if r["index"] != 0 and any(d == 0 for d, _ in r.get("sends", [])))
        names = {r["index"]: r["name"] for r in rows}
        stems, quiet = {}, []
        for n, y in found.items():
            guess = names.get(feeding[n - 1]) if n - 1 < len(feeding) else None
            label = f"Input {n}" + (f" ({guess}?)" if guess else "")
            if len(y) == 0 or abs(y).max() < 1e-4:
                quiet.append(label)
            else:
                stems[label] = y
        return self._bundle(bars, x, stems, hear, quiet, {"tracks": meters})

    def _one_pass(self, bars, wanted, hear, preroll=0) -> Multitrack:
        with self._section(bars, preroll) as (record, _seconds, rows, _i):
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

    def _with_notes(self, result: Multitrack, bars, notes, hear) -> Multitrack:
        if notes is False:
            return result
        try:
            result.notes = self.notes(bars, file=None if notes is True else notes, hear=hear is not False)
        except (OSError, ValueError, struct.error, IndexError) as e:
            if notes is not True:                             # a file was named, so its failure matters
                raise
            result.notes_problem = f"no notes: {e}"
        return result

    def notes(self, bars: tuple[float, float] | str = "full", file: str | Path | None = None, hear: bool = False) -> score.Notes:
        """The notes that play in the range, per channel, from the saved project or a .flp/.mid file. print() shows them."""
        stale = False
        if file is None:
            file, stale = self._project_file()
        found = score.load(file, bars)
        if stale:
            found.warnings.append("The project has unsaved changes. These notes are from the last save.")
        if hear:
            self.outbox.append(f"{_where(bars)}. {found}")
        return found

    def _project_file(self) -> tuple[Path, bool]:
        """The saved file of the open project and whether FL has unsaved changes. FLLINK_PROJECT overrides."""
        i = self.info()
        if os.environ.get("FLLINK_PROJECT"):
            return Path(os.environ["FLLINK_PROJECT"]).expanduser(), bool(i.get("unsaved"))
        title = i["title"]                                  # FL 26.1's API gives "FL Studio 2026", not the project:
        if ".flp" not in title.lower():                     # on Windows the main window's title names it
            title = platform.fl_window_title() or title
        recent = paths.recent_projects()
        known = [f for f in getattr(self, "_saved", []) if f.is_file()]       # versions FLLink saved itself
        near = [d / name for d in {f.parent for f in known + recent}           # a file named in the title, next to a known one
                for name in re.findall(r"[^\\/:*?\"<>|]+?\.flp", title, re.I) if (d / name).is_file()]
        roots = paths.project_roots()
        names = re.findall(r"[^\\/:*?\"<>|]+?\.flp", title, re.I)
        if names:                                           # the title names the file: every file of that name
            hits = {f.resolve() for f in known + near + recent if f.name.lower() == names[0].lower()}
            for root in roots:
                if root.is_dir():
                    hits |= {f.resolve() for f in root.rglob(names[0]) if "Backup" not in f.parts}
            if len(hits) > 1:
                raise ValueError(f"{names[0]} exists {len(hits)} times: {sorted(map(str, hits))}. Set FLLINK_PROJECT "
                                 "to the open one.")
            if hits:
                return hits.pop(), bool(i.get("unsaved"))
        file = score.find_project(title, roots, known + near + recent)
        if file is None:
            raise ValueError(f"Project file for {title!r} not found in FL's recent files or {[str(r) for r in roots]}. "
                             "Add its folder once with fl.add_project_root(folder) (kept in ~/FLLink/config.json), "
                             "or set FLLINK_PROJECT to the file.")
        return file, bool(i.get("unsaved"))

    def add_project_root(self, folder) -> list[str]:
        """Remember a folder where projects are saved (OneDrive, an external drive), so the open project is found
        there. Kept in ~/FLLink/config.json. Returns all folders searched."""
        return [str(r) for r in paths.add_project_root(folder)]

    def project_header(self) -> str:
        """One line naming the project FL has open: file, FLLink Tap's project id, unsaved changes. Every exec and
        run_python answer starts with it, so the model always knows which project it worked on."""
        try:
            file, unsaved = self._project_file()
            name = file.name
        except Exception:
            name, unsaved = None, bool(self.info().get("unsaved"))
        pid = self.changes.project_id()
        parts = [name or "file unknown (not saved yet, or not found)", f"id {pid}"]
        if unsaved:
            parts.append("unsaved changes")
        return "[FL project: " + " · ".join(parts) + "]"

    # ---- saving ----
    # At most two project files per song: the main project and ONE FLLink project "<main>_fllink.flp" (Tim's
    # rule). Work happens in the main project (snapshot/restore as safety net); the FLLink project only if the user
    # wants changes kept apart. FL's API saves only to the open file (FPT_Save) or to a new numbered one
    # (FPT_SaveNew, "Song_2.flp"), never to a chosen path, so FLLink never creates files: the user saves the
    # FLLink project once by hand, FLLink then only overwrites the file that is open.
    def project_files(self) -> dict:
        """{"main": path, "fllink": path, "open": "main" or "fllink", "fllink_exists": bool} for the open project."""
        try:
            file, unsaved = self._project_file()
        except ValueError:                       # never saved: FLLink Tap asks the user, FLLink waits (Tim)
            file, unsaved = tap.ask_until(self, "Save the project once in FL: File > Save (Ctrl+S), any name and "
                                                "folder. FLLink goes on by itself.", self._project_file_or_none,
                                          self.ask_timeout, what="save the project")
        is_fllink = file.stem.lower().endswith("_fllink")
        main = file.with_name(file.stem[:-7] + file.suffix) if is_fllink else file
        own = main.with_name(main.stem + "_fllink" + main.suffix)
        return {"main": str(main), "fllink": str(own), "open": "fllink" if is_fllink else "main",
                "fllink_exists": own.is_file(), "unsaved": unsaved}

    def use_fllink_project(self) -> dict:
        """Make sure the FLLink project (<name>_fllink.flp) is open. FL's API cannot open or save to a chosen file,
        so FLLink Tap asks the user (open it, or save as it once) and FLLink waits until it is open."""
        p = self.project_files()
        if p["open"] == "fllink":
            return {**p, "ok": True}
        name = Path(p["fllink"]).name
        ask = (f"Open {name} in FL: File > Open ({Path(p['fllink']).parent}). FLLink goes on by itself."
               if p["fllink_exists"] else
               f"Save the project once as {name} in the same folder: File > Save as... FLLink goes on by itself.")

        def is_open():
            now = self.project_files()
            return now if now["open"] == "fllink" else None
        return {**tap.ask_until(self, ask, is_open, self.ask_timeout, what=f"open {name}"), "ok": True}

    def _project_file_or_none(self):
        try:
            return self._project_file()
        except ValueError:
            return None

    def save_new_version(self, timeout: float = 30) -> dict:
        """Not offered: numbered copies ("Song_2.flp") are not allowed. See save() and use_fllink_project()."""
        raise FLError("FLLink does not create numbered project versions: at most the main project and one "
                      "<name>_fllink.flp may exist. Work in the main project and save with fl.save(); use fl.snapshot() "
                      "as undo. For a separate copy call fl.use_fllink_project().")

    def save(self, timeout: float = 30) -> dict:
        """FL's "Save": overwrites the open project file (main or _fllink), never creates another one. Returns the
        checked path and which of the two it was."""
        p = self.project_files()
        file = Path(p["main"] if p["open"] == "main" else p["fllink"])
        if not file.is_file():
            tap.ask_until(self, f"Save the project once in FL: File > Save as... {file.name} in {file.parent}. "
                                "FLLink goes on by itself.", file.is_file, self.ask_timeout, what="save the project")
        before = file.stat().st_mtime_ns
        self.bridge.call("link.save", False, timeout=timeout)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if file.stat().st_mtime_ns != before:
                    time.sleep(0.3)                         # FL may still be writing
                    self._saved = [file, *[f for f in getattr(self, "_saved", []) if f != file][:9]]
                    return {"path": str(file), "project": p["open"], "bytes": file.stat().st_size}
            except OSError:
                pass
            time.sleep(0.1)
        raise FLError(f"FL did not save {file.name} within {timeout:g} s. Is a dialog open in FL?")

    def _from_folder(self, folder: Path, bars, tracks, hear) -> Multitrack:
        files = sorted(folder.glob("*.wav"))
        if not files:
            raise ValueError(f"No .wav files in {folder}")
        shared = os.path.commonprefix([f.stem for f in files]) if len(files) > 1 else ""  # noqa: RUF071 - text prefix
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
            raise ValueError("Nothing is audible in any file in this range.")
        return self._bundle(bars, master, stems, hear, [], {})

    def _bundle(self, bars, master, stems: dict, hear, quiet: list, extra: dict) -> Multitrack:
        where = _where(bars)
        clips = {n: self._clip(x, f"{where}, single track {n}") for n, x in stems.items() if abs(x).max(initial=0) >= 1e-4}
        result = Multitrack(self._clip(master, f"{where}, Master", **extra) if master is not None else None, clips,
                            audio.overlaps({n: stems[n] for n in clips}), quiet + [n for n in stems if n not in clips])
        loud = sorted(clips, key=lambda n: -(clips[n].stats["lufs"] or -99))
        if result.master is not None:
            self._report(result.master, bars)
        if hear is not False:
            unknown = set(hear if isinstance(hear, list) else []) - set(clips)
            if unknown:
                raise ValueError(f"hear: {sorted(unknown)} not included. Recorded: {list(clips)}")
            self.outbox += ([result.master] if result.master else []) + [clips[n] for n in loud if hear is True or n in hear]
        return result

    def master_to(self, lufs: float = -14.0, true_peak: float = -1.0, bars: tuple[float, float] | str = "full",
                  tolerance: float = 0.5, passes: int = 4, hear: bool = True) -> dict:
        """Bring the master to `lufs` (integrated) with true peak at or below `true_peak`: listen, set the master's
        Fruity Limiter (gain, ceiling), listen again. Each pass plays the bars in real time. Set back on failure."""
        from .master import master_to
        return master_to(self, lufs, true_peak, bars, tolerance, passes, hear=hear)

    def dynamics(self, track: str | int = 0, slot: int | None = None, bars: tuple[float, float] | str = "full",
                 bands: dict | tuple | None = None, file: str | Path | None = None, off: dict | str | None = None,
                 preroll: float = 1) -> dict:
        """How much an effect (Maximus, a compressor, a limiter) changes the level, when and in which band. Records
        `bars` with the effect and without it (two real-time passes) and compares 50 ms windows per band.
        slot counts from 0; without it the track's Maximus. bands=(120, 5000) are crossovers in Hz, or
        {"name": (low, high)}; without it Maximus' own, if FL shows them. Returns summary, strongest moments and per-bar values; "files" holds the timeline as
        CSV, SVG picture and JSON (file= names them). change_db includes gain and saturation; reduction_db is the
        change below its resting value, so an effect that never lets go reduces more than it shows.
        off="compression" compares with COMP OFF in every band of a Maximus instead of mix 0: the change is then the
        compression alone. off={"<parameter>": value} does the same with any parameters.
        Effects behind it are at mix 0 meanwhile, a track other than the master plays solo."""
        from . import dynamics
        return dynamics.measure(self, track, slot, bars, bands, file, off, preroll)

    def ab(self, before: audio.Clip, after: audio.Clip) -> dict:
        """Send both clips at equal loudness and return the measured difference."""
        self.outbox = [c for c in self.outbox if c not in (before, after)] + audio.level_matched([before, after])
        return audio.difference(before.stats, after.stats)

    # ---- undo ----
    def snapshot(self, name: str = "snapshot") -> dict:
        """Remember faders, pans, mutes, EQ, sends, plugin parameters, names, colours and channel routing
        of every mixer track, also the unused ones, and every channel's volume, pan, pitch, mute and instrument
        parameters. Not notes, not markers."""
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
        snap = {"labels": self.bridge.call("link.project"), "channels": self._channel_state(), "targets": self.bridge.call("link.targets"), "name": name, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "tracks": rows}
        safe = re.sub(r"[^\w-]+", "_", name)
        (paths.session_dir() / f"{safe}.json").write_text(json.dumps(snap), encoding="utf-8")
        return snap

    def _channel_state(self) -> list[dict]:
        """Volume, pan, pitch, mute and the instrument's parameters of every channel (global index)."""
        b = self.bridge
        n = b.call("channels.channelCount", True)
        rows = []
        for c in range(n):
            vol, pan, pitch, muted, count = b.batch([
                ("channels.getChannelVolume", [c, False, True]), ("channels.getChannelPan", [c, True]),
                ("channels.getChannelPitch", [c, 1, True]), ("channels.isChannelMuted", [c, True]),
                ("plugins.getParamCount", [c, -1, True])])
            values = b.batch([("plugins.getParamValue", [i, c, -1, True]) for i in range(count or 0)]) if count else []
            rows.append({"index": c, "volume": vol, "pan": pan, "pitch": pitch, "muted": bool(muted),
                         "params": list(enumerate(values))})
        return rows

    def restore(self, snap: dict | str | Path) -> dict:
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
                    skipped.append(f"Track {t}, slot {s['slot']}: {s['plugin']} is gone")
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
        chans = {r["index"]: r for r in current.get("channels", [])}
        for old in snap.get("channels", []):                   # snapshots before 0.7.0 have none
            c = chans.get(old["index"])
            if c is None:
                continue
            i = old["index"]
            for key, op in (("volume", ("channels.setChannelVolume", [i, old["volume"], 0, True])),
                            ("pan", ("channels.setChannelPan", [i, old["pan"], 0, True])),
                            ("pitch", ("channels.setChannelPitch", [i, old["pitch"], 1, 0, True])),
                            ("muted", ("channels.muteChannel", [i, int(old["muted"]), True]))):
                if c[key] != old[key]:
                    ops.append(op)
            have = dict(map(tuple, c["params"]))
            ops += [("plugins.setParamValue", [v, p, i, -1, 0, True]) for p, v in old["params"] if have.get(p) != v]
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
