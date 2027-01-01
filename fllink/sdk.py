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

from . import audio, paths, plugindb, putback, score, tap
from .arrange import Labelled, ProjectCommands
from .bridge import Bridge, FLError
from .effects import EffectCommands
from .export import files as audio_files
from .export import route
from .export.encode import llm_bitrate
from .export.files import safe_name
from .fx import base as _fx_base
from .fx.base import Effect
from .meters import MeterWatch
from .platforms import current as platform
from .projectfile import ProjectNotFound
from .skills import SkillCommands

_MOVED = {"parse_value"}                                     # lives in fllink.fx.base; old imports keep working


def __getattr__(name: str):
    if name in _MOVED:
        return getattr(_fx_base, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_K = 2.9974                                   # FL's fader curve: 0.8 is 0 dB, 1.0 is +5.6 dB
_UNITY = math.exp(0.8 * _K) - 1
TAKES = 3                                     # recordings before FLLink gives up when FL's playback is interrupted


def fader_to_db(v: float) -> float:
    return 20 * math.log10((math.exp(_K * v) - 1) / _UNITY) if v > 0 else -math.inf


# setter -> (getter, which setter arguments the getter takes, where the value is): restore reads every write back
_READBACK = {
    "mixer.setTrackVolume": ("mixer.getTrackVolume", lambda a: [a[0]], 1),
    "mixer.setTrackPan": ("mixer.getTrackPan", lambda a: [a[0]], 1),
    "mixer.setTrackStereoSep": ("mixer.getTrackStereoSep", lambda a: [a[0]], 1),
    "mixer.setPluginMixLevel": ("mixer.getPluginMixLevel", lambda a: a[:2], 2),
    "mixer.setEqGain": ("mixer.getEqGain", lambda a: a[:2], 2),
    "mixer.setEqFrequency": ("mixer.getEqFrequency", lambda a: a[:2], 2),
    "mixer.setEqBandwidth": ("mixer.getEqBandwidth", lambda a: a[:2], 2),
    "mixer.muteTrack": ("mixer.isTrackMuted", lambda a: [a[0]], 1),
    "plugins.setParamValue": ("plugins.getParamValue", lambda a: [a[1], a[2], a[3], a[5]], 0),
    "channels.setChannelVolume": ("channels.getChannelVolume", lambda a: [a[0], False, True], 1),
    "channels.setChannelPan": ("channels.getChannelPan", lambda a: [a[0], True], 1),
    "channels.muteChannel": ("channels.isChannelMuted", lambda a: [a[0], True], 1),
}


def _verify(b, ops: list, waits=(0.1, 0.3, 0.6, 1.0)) -> tuple[list[str], int]:
    """Read every write of `ops` back that has a getter (TR: a restore reported 3 changes and none had arrived; a
    mute read back too early). Retries with growing waits and sends a write that did not arrive once more.
    ([what did not arrive], how many writes were checked)."""
    todo = [(name, args) for name, args in ops if name in _READBACK]
    if not todo:
        return [], 0
    left = todo
    for n, wait in enumerate(waits):
        time.sleep(wait)
        try:
            got = b.batch([(_READBACK[name][0], _READBACK[name][1](args)) for name, args in left])
        except FLError:
            return [f"FLLink could not read back {len(left)} restored values"], len(todo)
        left = [(name, args) for (name, args), g in zip(left, got)
                if not _same_value(g, args[_READBACK[name][2]])]
        if not left:
            return [], len(todo)
        if n == 1:                                   # once more, in case FL dropped a write
            b.batch(left)
    final = b.batch([(_READBACK[name][0], _READBACK[name][1](args)) for name, args in left])
    return [f"{name.split('.')[1]}{list(args)}: FL shows {g!r}" for (name, args), g in zip(left, final)], len(todo)


def _same_value(got, want) -> bool:
    if isinstance(want, bool) or isinstance(got, bool):
        return bool(got) == bool(want)
    try:
        return abs(float(got) - float(want)) <= 1e-3
    except (TypeError, ValueError):
        return got == want


def db_to_fader(db: float) -> float:
    return min(1.0, math.log(1 + 10 ** (db / 20) * _UNITY) / _K)


class Track(EffectCommands, Labelled):
    module, kind = "mixer", "Track"

    def info(self) -> dict:
        return self.fl.bridge.call("link.track", self.index)

    @property
    def fx(self) -> list[Effect]:
        from . import fx
        found = [fx.wrap(self.fl, self, s["slot"], s["plugin"]) for s in self.fl.bridge.call("link.slots", self.index)]
        for e in found:
            if sum(o.plugin == e.plugin for o in found) > 1:
                e.remember()                                  # two EQs: told apart by their settings, not by the slot
        return found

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
        for _ in range(120):                                 # large VSTs take a while to appear (up to 30 s)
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

    def ensure_tap(self, track: str | int = 0, wait: bool = True, timeout: float | None = None) -> dict:
        """Start check: FLLink Tap in the last slot of the master (or the named track), without moving other plug-ins.
        If FLLink cannot put it there itself, it asks the user (FLLink Tap's card where a tap is loaded, and FL's hint
        bar) and waits until the check passes; wait=False only checks. Returns ok, slot, action, after (effects
        behind the tap), a note and "asked"."""
        from . import tap
        index = self.track(track).index
        r = tap.ensure(self, index)
        if r["ok"] or not wait:
            return {**r, "asked": False}
        try:
            self.bridge.call("ui.setHintMsg", f"FLLink: put {tap.NAME} into the last slot of the master")
        except FLError:
            pass  # the hint bar is a courtesy; the Tap card says the same

        def placed():
            now = tap.ensure(self, index)
            return now if now["ok"] else None
        got = tap.ask_until(self, r["note"], placed, timeout or self.ask_timeout, every=2,
                            what=f"placing {tap.NAME} in the last slot")
        return {**got, "asked": True}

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
    def _section(self, bars, preroll: float = 0, tail: float = 0):
        """Set FL up to play `bars` and give a function that records one pass. Puts everything back afterwards.
        Its solo, mute, selection and tap steps are undone here, so the change log leaves them out.
        preroll: bars played before the range and cut off, so reverbs, delays and compressors are already running.
        tail: seconds recorded after the end of the whole song ("full"), so reverb and delay ring out."""
        with self.changes.quiet(), self.busy("Recording") as update, self._section_steps(bars, preroll, update, tail) as found:
            yield found

    @contextmanager
    def _section_steps(self, bars, preroll: float = 0, update=None, tail: float = 0):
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
        if tail and end is not None:
            raise ValueError('tail is for the whole song (bars="full"); after a range the next bars play.')
        song_end = i.get("song_ticks") if tail > 0 else None
        if not (song_end and i["can_select"]):
            tail = 0
        pre_ticks = min(start, round(preroll * i["ppb"]))
        pre = self._seconds(start - pre_ticks, start, i) if pre_ticks else 0.0
        if seconds > 20 * 60:
            raise ValueError("At most 20 minutes in one go.")
        rows = self.scan()
        unsolo = [("mixer.muteTrack", [r["index"], int(r["muted"])]) for r in rows]
        unsolo += [("mixer.soloTrack", [r["index"], 1, 3]) for r in rows if r["solo"]]
        selection = b.batch([("arrangement.selectionStart", []), ("arrangement.selectionEnd", [])])
        guard, soloed = putback.Guard(self), []

        def record(solo: int | None = None, offset: int | None = None, tracks: list[int] | None = None,
                   inputs: bool = False):
            """(audio, meters, latency). Give the latency of the first pass to line later ones up with it.
            tracks=[...] records these mixer tracks in the same pass (FLLink Tap only): audio is then {index: array}."""
            meters = MeterWatch(b, {r["index"]: r["name"] for r in rows}, i["ppb"], start, end or song_end)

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
                update(f"Recording: {_where(bars)}" + (f", track {solo} solo" if solo else ""), pre + seconds + tail + 0.4)
            from .tap import Interrupted
            try:
                if solo:
                    soloed.append(solo)
                    b.call("mixer.soloTrack", solo, 1, 3)
                for attempt in range(1, TAKES + 1):
                    try:
                        if inputs:
                            x = self.recorder.record_stems(pre + seconds + tail + 0.4, start_song)
                        elif tracks:
                            x = self.recorder.record_tracks(tracks, pre + seconds + tail + 0.4, start_song)
                        else:
                            x = self.recorder.record(pre + seconds + tail + 0.4, start_song)
                        break
                    except Interrupted as e:          # Tim: user and model pressed Play at the same time
                        meters.stop()
                        b.call("transport.stop")
                        if attempt == TAKES:
                            raise FLError(f"Recording failed {TAKES} times: {e}. FLLink needs FL's transport to "
                                          "itself while it records; nothing was measured.") from e
                        if update:
                            update(f"Playback was interrupted ({e}). Recording again: please do not press Play or "
                                   "Stop in FL.", pre + seconds + tail + 0.4)
                        meters = MeterWatch(b, {r["index"]: r["name"] for r in rows}, i["ppb"], start, end or song_end)
                        b.call("transport.setSongPos", start - pre_ticks, 2)
            finally:
                meters.stop()
                guard.run(lambda: b.batch([("transport.stop", [])] + (
                    [("mixer.soloTrack", [solo, 0, 3]), *unsolo] if solo else [])), "the solo of the recording")
            if offset is not None:
                found = offset
            else:
                    found = 0 if getattr(self.recorder, "aligned", False) else audio.latency(x, 0.4)
            n, skip = int((seconds + tail) * audio.RATE), round(pre * audio.RATE)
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
                elif tail:                                    # FL plays on into the empty bars instead of looping
                    b.call("arrangement.selectionSet", 0, song_end + math.ceil(tail * i["tempo"] / 60 * i["ppq"]),
                           False, True, False)
            if tail and hasattr(self.recorder, "tail"):
                self.recorder.tail = tail
            if hasattr(self.recorder, "start_beat"):              # FLLink Tap checks that FL really played from here
                self.recorder.start_beat = (start - pre_ticks) / i["ppq"]
            yield record, seconds, rows, i
        except Exception as e:
            left = self._section_back(guard, i, selection, rows)
            if left:
                raise FLError(f"{e} FLLink also could not put everything back: {'; '.join(left)}.") from e
            raise
        except BaseException:                                 # Ctrl+C: put back, then stop
            for text in self._section_back(guard, i, selection, rows):
                print(f"FLLink could not put back: {text}")
            raise
        else:
            left = self._section_back(guard, i, selection, rows if soloed else [])
            if left:
                raise FLError(f"The recording is done, but FLLink could not put everything back: {'; '.join(left)}.")

    def _section_back(self, guard, i: dict, selection: list, rows: list[dict]) -> list[str]:
        """Time selection, loop mode, position and playback as before a recording, solo and mute of `rows` compared
        with FL. Only in the same project. Returns what could not be put back."""
        b, left = self.bridge, []
        for name, value in (("tail", 0.0), ("start_beat", None)):
            if hasattr(self.recorder, name):
                setattr(self.recorder, name, value)
        try:
            guard.run(guard.check, "FL's state")
        except putback.ProjectChanged as e:
            return [str(e)]
        except FLError as e:
            return [f"FL does not answer ({e}). Check solo, mutes and the time selection in FL"]

        def attempt(step, what):                             # one by one: a failed step must not skip the others
            try:
                return guard.run(step, what)
            except FLError as e:
                left.append(str(e))
        if hasattr(self.recorder, "settle"):
            attempt(self.recorder.settle, "FLLink Tap's Record switch")
        if i["can_select"]:
            ops = [("arrangement.selectionClear", [])]
            if selection[1] > selection[0] >= 0:
                ops.append(("arrangement.selectionSet", [*selection, False, True, False]))
            attempt(lambda: b.batch(ops), "the time selection")

        def loop_mode():                                     # setLoopMode toggles, so look first
            if self.info()["loop_mode"] != i["loop_mode"]:
                b.call("transport.setLoopMode")
        attempt(loop_mode, "pattern or song mode")
        attempt(lambda: b.call("transport.setSongPos", i["pos_ticks"], 2), "the song position")
        if rows:
            left += attempt(lambda: putback.tracks_back(self, guard, rows), "solo and mute") or []

        def play():                                          # it played before: play on from where it was (TR R7)
            if not self.info()["playing"]:
                b.call("transport.start")
        if i["playing"]:
            attempt(play, "the playback")
        return left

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
            stats["warning"] = ("Sample peaks above 0 dBFS: fl.export and the MP3 copy are turned down so that they do "
                                "not clip. Lower the master or set a limiter ceiling.")
        return audio.Clip(path, label, len(x) / audio.RATE, stats)

    @staticmethod
    def _check(x):
        if len(x) == 0 or abs(x).max() < 1e-4:
            raise FLError("The recording is silent. Check that something plays in this range and that FLLink Tap is "
                          "active in the master's last slot (`fllink doctor`).")

    def _render(self, bars, preroll: float, seconds: float):
        """The master from FL's own offline export, or None and the reason when nobody started it in time."""
        from .export import offline as off
        job = off.arm(self, None, bars if bars == "full" else list(bars), "wav", False, False, preroll)
        with self.changes.quiet():
            try:
                return off.render(self, job, start_within=route.patience(seconds))[:, :2], ""
            except off.NotStarted as e:
                return None, str(e)
            except FLError:
                raise
            except RuntimeError as e:                        # the render does not hold these bars
                return None, str(e)

    def _length(self, bars, i: dict) -> float:
        """Seconds of a range or of the whole song."""
        if bars == "full":
            return i["song_ms"] / 1000 if isinstance(i.get("song_ms"), (int, float)) else float(i["song_seconds"])
        first, last = bars
        if not 1 <= first < last:
            raise ValueError("bars=(start, end) with 1 <= start < end")
        return self._seconds(round((first - 1) * i["ppb"]), round((last - 1) * i["ppb"]), i)

    def listen(self, bars: tuple[float, float] | str = "full", solo: str | int | None = None,
               label: str | None = None, hear: bool = True, preroll: float = 0,
               offline: bool | None = None, tail: float = 0) -> audio.Clip:
        """Play and record. bars=(17, 25) is bar 17 up to the start of bar 25, "full" is the whole song.
        hear=False only measures and reports nothing.
        FLLink chooses the way: up to 16 s, or with solo, FL plays the range in real time. Longer ranges come from
        FL's own export, faster than real time: FLLink Tap asks the user for Ctrl+R and Start, and if nobody starts it
        within the length of the range (at most 30 s) FLLink records live. offline=False always records live,
        offline=True waits for the export. stats["route"] says which way it was and why.
        stats holds loudness, true peak, spectrum and stereo of the recording, and under "tracks" what
        FL's mixer meters showed for every track during the same playback (FL's display scale, not sample peaks);
        only live recordings have it.
        preroll=1 plays one bar before the range and cuts it off, so reverb and delay tails from before are in it.
        tail: seconds recorded after the end of the whole song, live (an offline render has FL's own tail)."""
        target = self.track(solo) if solo is not None else None
        if offline and target:
            raise ValueError("offline=True records the master only; solo needs a live recording.")
        seconds = self._length(bars, self.info())
        way, why = route.choose(seconds, offline, isinstance(self.recorder, tap.PluginTap), solo=bool(target))
        x, meters = None, {}
        if way == "offline":
            if offline:
                from .export import offline as off
                job = off.arm(self, None, bars if bars == "full" else list(bars), "wav", False, False, preroll)
                x = off.render(self, job)[:, :2]
            else:
                x, failed = self._render(bars, preroll, seconds)
                if x is None:
                    way, why = "live", failed
        if x is None:
            with self._section(bars, preroll, tail) as (record, *_):
                x, meters, _ = record(target.index if target else None)
        self._check(x)
        clip = self._clip(x, label or _where(bars) + (f", only {target.name}" if target else ""), tracks=meters,
                          route={"way": way, "why": why})
        self._report(clip, bars)
        if hear:
            self.outbox.append(clip)
        return clip

    def _title(self) -> str:
        try:
            return str(self.bridge.call("general.getProjectTitle") or "")
        except FLError:
            return ""

    def _project_name(self) -> str:
        try:
            return self._project_file()[0].stem
        except Exception:                                    # never saved, or not found
            return self._title() or "Unsaved project"

    def export(self, path: str | Path | None = None, bars: tuple[float, float] | str = "full", format: str | None = None,
               stems: bool | list[str | int] = False, one_pass: bool = False, preroll: float = 0,
               overwrite: bool = False, offline: bool | None = None, timeout: float = 900, bits: int | None = None,
               bitrate: int | None = None, clipping: str = "lower", tail: float = 8) -> dict:
        """Render audio to files, through FLLink Tap.

        path: a file for the mixdown ("mix.mp3"), or a folder when stems are wanted. Without a path FLLink writes an
        MP3 made for a model (192 kbit/s, about 10 MB at most) to ~/FLLink/exports/<project>/<time> <bars>.mp3.
        bars: (17, 25) is bar 17 up to the start of bar 25; "full" is the whole song.
        format: "wav", "flac", "aiff", "mp3" or "ogg"; by default from the file name, else wav. bits: 16 (dithered),
        24 (default) or 32 (float; wav and aiff). bitrate: mp3 in kbit/s, 320 by default when you give a path.
        clipping: a recording above 0 dBFS is turned down until nothing clips ("lower"; every file of the export by
        the same "gain_db") or cut as in a DAW export ("clip"). Both are reported as "warning".
        stems=True writes the master and every track that plays, each to its own file; stems=["Bass", "Kick"] only
        these. Each stem is the track soloed and recorded at the master's FLLink Tap: its effects, fader, pan and buses
        are in it, the master's own effects are not. One playback per stem, in real time.
        one_pass=True records all stems in ONE playback instead, but needs FLLink Tap in the LAST slot of every track
        (tracks without it are left out, see "_skipped"); those stems have no pan and no bus effects.
        preroll=1 starts one bar early and cuts it off, so tails of reverb and delay from before the range are in it.
        tail: the whole song is recorded this many seconds beyond its end, so reverb and delay ring out; silence at
        the end is cut off.
        overwrite=False refuses to replace an existing file. Returns route, range and the written files with size,
        length, LUFS, true peak, spectrum and stereo MEASURED ON EACH FILE (source_true_peak_db is the recording's).

        offline: FLLink chooses. Up to 16 s, and stems, are recorded live. Longer mixdowns come from FL's own export,
        faster than real time: FL's API cannot start it, so FLLink Tap asks the user to press Ctrl+R and Start and
        FLLink writes the files itself. If nobody starts it within the length of the range (at most 30 s), FLLink
        records live. offline=False always records live. offline=True waits for the export (up to `timeout` seconds);
        with stems=True it needs FLLink Stems in the master's last slot (its aux inputs become the stems)."""
        own = path is None
        path = None if own else Path(path).expanduser()
        if not own and stems and path.suffix:
            raise ValueError("For single tracks give a folder, not a file.")
        fmt = audio_files.format_of(path, format, bool(stems))
        audio_files.check(fmt, bits, bitrate, clipping)
        if offline and stems not in (False, True):
            raise ValueError("offline=True records all aux inputs of FLLink Stems; stems=True or False.")
        info = self.info()
        seconds = self._length(bars, info)
        where = _where(bars)
        if own:
            path = audio_files.default_path(self._project_name(), where + (" stems" if stems else ""),
                                            None if stems else fmt)
            if fmt == "mp3" and bitrate is None:
                bitrate = llm_bitrate(seconds + (tail if bars == "full" else 0))
        elif not stems and not path.suffix:
            path = path / f"{safe_name(self._title() or 'FLLink Export')}.{fmt}"
        options = {"bits": bits, "bitrate": bitrate, "clipping": clipping,
                   "comment": f"FLLink, {where}, {info['tempo']:g} BPM"}
        way, why = route.choose(seconds, offline, isinstance(self.recorder, tap.PluginTap), stems=bool(stems))
        if not stems and path.exists() and not overwrite:             # check before recording
            raise FileExistsError(f"{path} exists. Choose another name, or pass overwrite=True.")
        result = None
        if way == "offline":
            from .export import offline as off
            off.arm(self, path, bars if bars == "full" else list(bars), fmt, bool(stems), overwrite, preroll, options)
            try:
                result = off.collect(self, timeout, None if offline else route.patience(seconds))
            except off.NotStarted as e:
                way, why = "live", str(e)
            except FLError:
                raise
            except RuntimeError as e:                                 # the render does not hold these bars
                if offline:
                    raise
                way, why = "live", str(e)
        if result is None:
            ring = tail if bars == "full" else 0
            if not stems:
                clip = self.listen(bars, label=f"Export, {where}", hear=False, preroll=preroll, offline=False, tail=ring)
                items, extra = [("Master", clip, path)], {}
            else:
                items, extra = self._live_stems(path, bars, stems, one_pass, preroll, overwrite, fmt, ring)
            song = seconds if bars == "full" else None
            result = {"format": fmt, "range": where,
                      "files": {**audio_files.write_all(items, fmt, overwrite, song_seconds=song, **options), **extra}}
        return {**result, "route": way, "why": why, "tempo": info["tempo"], "beats_per_bar": info["ppb"] / info["ppq"]}

    def _live_stems(self, path, bars, stems, one_pass, preroll, overwrite, fmt, tail) -> tuple[list, dict]:
        old = sorted(path.glob(f"[0-9][0-9] *.{fmt}")) if path.is_dir() else []
        if old and not overwrite:
            raise FileExistsError(f"{path} already holds stems ({old[0].name}, ...). Choose another folder, or pass "
                                  "overwrite=True.")
        m = self.multitrack(bars, tracks=None if stems is True else list(stems), hear=False, notes=False,
                            one_pass=one_pass, max_minutes=60, preroll=preroll, tail=tail)
        if m.master is None:
            raise FLError("No recording of the master.")
        items = [("Master", m.master, path / f"00 Master.{fmt}")]
        items += [(label, clip, path / f"{n:02d} {safe_name(label)}.{fmt}") for n, (label, clip) in enumerate(m.stems.items(), 1)]
        return items, {**({"_silent": m.silent} if m.silent else {}), **({"_skipped": m.skipped} if m.skipped else {})}

    def export_finish(self, timeout: float = 900) -> dict:
        """Second step of export(..., offline=True): wait until FL's export has been rendered through FLLink Tap,
        then write the files (same answer as export). The tap stays armed if nothing arrives in time."""
        from .export import offline as off
        return off.collect(self, timeout)

    def multitrack(self, bars: tuple[float, float] | str, tracks: list[str | int] | None = None, hear: bool | list[str] = True,
                   folder: str | Path | None = None, max_minutes: float = 10,
                   notes: bool | str | Path = True, one_pass: bool = False, preroll: float = 0,
                   tail: float = 0) -> Multitrack:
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
        preroll=1 plays one bar before the range and cuts it off. The whole song (bars="full") needs a raised
        max_minutes; tail then records so many seconds after its end."""
        if bars == "full" and folder is None and max_minutes <= 10 and not (one_pass and hasattr(self.recorder, "record_tracks")):
            raise ValueError("The whole song as single tracks takes too long. Give bars, raise max_minutes or use folder=.")
        if folder is not None:
            return self._with_notes(self._from_folder(Path(folder), bars, tracks, hear), bars, notes, hear)
        wanted = [self.track(t).index for t in tracks] if tracks else None
        if one_pass and hasattr(self.recorder, "record_tracks"):
            return self._with_notes(self._one_pass(bars, wanted, hear, preroll, tail), bars, notes, hear)
        stems, quiet, skipped = {}, [], {}
        with self._section(bars, preroll, tail) as (record, seconds, rows, i):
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
            from .dynamics import _mixes
            guard = putback.Guard(self)
            try:
                if bypass:
                    self.bridge.call("mixer.enableTrackSlots", 0, False)
                with _mixes(self, [(0, f["slot"], float(f["mix"])) for f in dry]):
                    for index, label in parts:
                        time.sleep(self.pause)                # let the previous track's reverb die away
                        stems[label] = record(index, offset)[0]
            finally:
                if bypass:
                    guard.run(lambda: self.bridge.call("mixer.enableTrackSlots", 0, True), "the master's effects")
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

    def _one_pass(self, bars, wanted, hear, preroll=0, tail=0) -> Multitrack:
        with self._section(bars, preroll, tail) as (record, _seconds, rows, _i):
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
                raise ProjectNotFound(f"{names[0]} exists {len(hits)} times: {sorted(map(str, hits))}. Set FLLINK_PROJECT "
                                      "to the open one.", "ambiguous", names[0], sorted(hits))
            if hits:
                return hits.pop(), bool(i.get("unsaved"))
        file = score.find_project(title, roots, known + near + recent)
        if file is None:
            raise ProjectNotFound(f"Project file for {title!r} not found in FL's recent files or {[str(r) for r in roots]}. "
                                  "Add its folder once with fl.add_project_root(folder) (kept in ~/FLLink/config.json), "
                                  "or set FLLINK_PROJECT to the file.", "missing" if names else "unnamed",
                                  names[0].strip() if names else None)
        return file, bool(i.get("unsaved"))

    def project_lookup(self) -> dict:
        """Which file is the open project, without asking the user, saving or waiting for anybody:
        {"state", "name" (as FL's title shows it), "file", "unsaved", "candidates", "detail"}. state: "found"; "unnamed"
        (FL shows no file name: never saved, or FL does not tell, as on macOS); "missing" (FL names a file FLLink does not
        find, such as after its folder was moved); "ambiguous" (several files of that name). "candidates" are files of
        that name elsewhere; FLLink never takes one by itself, since it may be an old copy. Once it is clear which one
        is open, fl.add_project_root(folder) makes FLLink find it from then on."""
        try:
            file, unsaved = self._project_file()
        except ProjectNotFound as e:
            near = e.files or ([str(f) for f in paths.fresh_projects(e.name, 0)] if e.name else [])
            return {"state": e.reason, "name": e.name, "file": None, "unsaved": bool(self.info().get("unsaved")),
                    "candidates": near, "detail": str(e)}
        if not file.is_file():
            return {"state": "missing", "name": file.name, "file": None, "unsaved": unsaved, "candidates": [],
                    "detail": f"FLLINK_PROJECT names {file}, which does not exist."}
        return {"state": "found", "name": file.name, "file": str(file), "unsaved": unsaved, "candidates": [], "detail": ""}

    def add_project_root(self, folder) -> list[str]:
        """Remember a folder where projects are saved (OneDrive, an external drive), so the open project is found
        there. Kept in ~/FLLink/config.json. Returns all folders searched."""
        return [str(r) for r in paths.add_project_root(folder)]

    def project_header(self) -> str:
        """One line naming the project FL has open: file, FLLink Tap's project id, unsaved changes. Every exec and
        run_python answer starts with it, so the model always knows which project it worked on."""
        from .projectfile import open_name
        name, unsaved = open_name(self), bool(self.info().get("unsaved"))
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
        """{"main": path, "fllink": path, "open": "main" or "fllink", "fllink_exists": bool} for the open project.
        A project that was never saved: FLLink Tap asks the user to save it once. FLError if FL names a file that FLLink
        does not find or finds twice; fl.project_lookup() gives the reason as data and never asks."""
        try:
            file, unsaved = self._project_file()
        except ValueError as e:                  # never saved: FLLink Tap asks the user, FLLink waits (Tim)
            if getattr(e, "reason", "unnamed") != "unnamed":      # it HAS a file: a new save could hit another one
                there = self.project_lookup()["candidates"] if e.reason == "missing" else []
                raise FLError(f"{e} Nothing was saved and nobody was asked."
                              + (f" Files of that name elsewhere: {there}." if there else "")) from None
            file, unsaved = self._ask_first_save()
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

    def _first_save(self, since: float, names: list):
        """The open project's file once the user saved it: the usual search, else a .flp with the name in FL's
        window title that was written since the card came up (a new folder, another drive, OneDrive: TR). Its folder
        is remembered as a project root. Several such files: None, FLLink does not guess."""
        got = self._project_file_or_none()
        if got:
            return got
        title = platform.fl_window_title()
        found = re.findall(r"[^\\/:*?\"<>|]+?\.flp", title, re.I)
        if not found:
            return None
        names[:] = found[:1]
        hits = paths.fresh_projects(found[0], since)
        if len(hits) != 1:
            names.append(len(hits))
            return None
        paths.add_project_root(hits[0].parent)
        self._saved = [hits[0], *getattr(self, "_saved", [])][:10]
        return hits[0], bool(self.info().get("unsaved"))

    def _ask_first_save(self):
        """Rule 14: the user saves once on FLLink Tap's card, FLLink finds the file by itself and goes on. If FL's
        title already names a file FLLink cannot find (or finds twice), the card says so at once (no silent wait)."""
        from .bridge import FLError
        ask = "Save the project once in FL: File > Save (Ctrl+S), any name and folder. FLLink goes on by itself."
        since, end, names = time.time(), time.monotonic() + self.ask_timeout, []
        with tap.busy(self, ask, self.ask_timeout, ask=True) as update:
            shown, named_at = ask, None
            while time.monotonic() < end:
                got = self._first_save(since, names)
                if got:
                    return got
                if names and named_at is None:
                    named_at = time.monotonic()
                if names and time.monotonic() - named_at > 6:
                    many = len(names) > 1 and names[1] > 1
                    text = (f"FLLink finds {names[0]} {'more than once' if many else 'nowhere'} in your project "
                            "folders. Save it once more with File > Save as..., into Documents > Image-Line > "
                            "FL Studio > Projects (a new name is fine). FLLink goes on by itself.")
                    if text != shown:
                        update(text)
                        shown = text
                time.sleep(1.5)
        raise FLError(f"FLLink Tap asked the user for {self.ask_timeout:g} s to save the project, and FLLink found no "
                      f"saved file{' named ' + names[0] if names else ''}. Nothing else was changed; run the step again "
                      "to ask once more.")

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
                pass  # FL is still writing the file: look again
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
        self._track_extras(rows)
        snap = {"labels": self.bridge.call("link.project"), "channels": self._channel_state(), "targets": self.bridge.call("link.targets"), "name": name, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "tracks": rows, "song": self._song_state()}
        safe = re.sub(r"[^\w-]+", "_", name)
        (paths.session_dir() / f"{safe}.json").write_text(json.dumps(snap), encoding="utf-8")
        return snap

    def _song_state(self) -> dict:
        """Tempo and main swing (TR: restore left 92.5 BPM and 50 % swing). What FL cannot report is left out."""
        song: dict = {}
        try:
            song["tempo"] = round(self.bridge.call("mixer.getCurrentTempo") / 1000, 3)
        except FLError:
            pass  # tempo stays unknown; the restore then leaves it alone
        if (self.info().get("script") or 0) >= 9:
            try:
                got = self.bridge.call("link.rec", "main_swing", None)
                if got.get("value") is not None and got["value"] >= 0:
                    song["swing"] = round(got["value"] * 100, 1)
            except FLError:                                       # FL records: no swing in the snapshot
                pass
        return song

    def _restore_song(self, old: dict, now: dict, skipped: list) -> int:
        """Tempo and swing back, each read back by tempo() and swing(). Returns how many it set."""
        done = 0
        if "tempo" in old and "tempo" in now and abs(old["tempo"] - now["tempo"]) >= 0.01:
            try:
                if abs(self.tempo(old["tempo"]) - old["tempo"]) < 0.01:
                    done += 1
                else:
                    skipped.append(f"Tempo: wanted {old['tempo']:g} BPM, FL shows another")
            except (FLError, ValueError) as e:
                skipped.append(f"Tempo {old['tempo']:g} BPM: {e}")
        if "swing" in old and "swing" in now and abs(old["swing"] - now["swing"]) > 1:
            try:
                self.swing(old["swing"])
                done += 1
            except (FLError, ValueError) as e:
                skipped.append(f"Swing {old['swing']:g} %: {e}")
        return done

    def _track_extras(self, rows: list[dict]) -> None:
        """Stereo separation and polarity of every track (TR: a snapshot missed a changed stereo separation). An FL
        without these functions leaves them out."""
        try:
            got = self.bridge.batch([op for r in rows for op in (("mixer.getTrackStereoSep", [r["index"]]),
                                                                ("mixer.isTrackRevPolarity", [r["index"]]))])
        except FLError:
            return
        for r, sep, rev in zip(rows, got[0::2], got[1::2]):
            r["stereo"], r["polarity"] = round(float(sep), 4), bool(rev)

    def _channel_state(self) -> list[dict]:
        """Volume, pan, pitch, mute and the instrument's parameters of every channel (global index)."""
        from .arrange import param_numbers
        b = self.bridge
        n = b.call("channels.channelCount", True)
        rows = []
        for c in range(n):
            vol, pan, pitch, muted, name, has = b.batch([
                ("channels.getChannelVolume", [c, False, True]), ("channels.getChannelPan", [c, True]),
                ("channels.getChannelPitch", [c, 1, True]), ("channels.isChannelMuted", [c, True]),
                ("channels.getChannelName", [c, True]), ("plugins.isValid", [c, -1, True])])
            numbers, values = param_numbers(b, c), []
            for at in range(0, len(numbers), 300):
                values += b.batch([("plugins.getParamValue", [i, c, -1, True]) for i in numbers[at: at + 300]])
            rows.append({"index": c, "volume": vol, "pan": pan, "pitch": pitch, "muted": bool(muted), "name": name,
                         "plugin": b.call("plugins.getPluginName", c, -1, False, True) if has else None,
                         "params": list(zip(numbers, values))})
        return rows

    @staticmethod
    def _same_channels(snap: dict, current: dict) -> tuple[dict[int, int], list[str]]:
        """({channel number in the snapshot: number now}, what cannot be matched). Channels added or moved since shift
        the numbers; settings must never land on another instrument."""
        def rows(s):
            plugin = {c["index"]: c.get("plugin", "?") for c in s.get("channels", [])}
            return {i: (n, plugin.get(i, "?")) for i, n, _ in s["labels"]["channels"]}
        old, now = rows(snap), rows(current)
        kinds = [(old[i][1], now[i][1]) for i in old if i in now]
        if len(old) == len(now) and all(a == b or "?" in (a, b) for a, b in kinds):
            return {i: i for i in old}, []                     # at most renamed
        if all(now.get(i) == row for i, row in old.items()):
            return {i: i for i in old}, []                     # new ones at the end only
        found, lost = {}, []
        for i, row in old.items():
            hits = [k for k, r in now.items() if r[0] == row[0] and (r[1] == row[1] or "?" in (r[1], row[1]))]
            if len(hits) == 1 and [r[0] for r in old.values()].count(row[0]) == 1:
                found[i] = hits[0]
            else:
                lost.append(f"Channel {i} {row[0]!r}: the channel rack changed since, FLLink cannot tell it apart")
        return found, lost

    def restore(self, snap: dict | str | Path) -> dict:
        """Set everything back. Plugins added since are bypassed, because scripts cannot remove them."""
        if not isinstance(snap, dict):
            p = Path(snap) if str(snap).endswith(".json") else paths.session_dir() / f"{snap}.json"
            snap = json.loads(p.read_text(encoding="utf-8"))
        current = self.snapshot("_before_restore")
        now = {r["index"]: r for r in current["tracks"]}
        ops: list = []
        moved, skipped = self._same_channels(snap, current)
        for key, what in (("channels", "Channel"), ("patterns", "Pattern"), ("playlist", "Track")):
            have, flags = {i: (n, c) for i, n, c in current["labels"][key]}, [True] * (key == "channels")
            for i, n, c in snap["labels"][key]:
                if key == "channels":
                    if i not in moved:
                        continue
                    i = moved[i]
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
            if "stereo" in old and "stereo" in cur and abs(cur["stereo"] - old["stereo"]) > 1e-3:
                ops.append(("mixer.setTrackStereoSep", [t, float(old["stereo"])]))
            if "polarity" in old and "polarity" in cur and cur["polarity"] != old["polarity"]:
                ops.append(("mixer.revTrackPolarity", [t, bool(old["polarity"])]))
            for b, (o, c) in enumerate(zip(old["eq"], cur["eq"])):
                for key, fn in (("gain", "mixer.setEqGain"), ("freq", "mixer.setEqFrequency"), ("width", "mixer.setEqBandwidth")):
                    if o[key] is not None and c.get(key) != o[key]:
                        ops.append((fn, [t, b, o[key]]))
            slots = {s["slot"]: s for s in cur["fx"]}
            places = putback.follow({s["slot"]: s["plugin"] for s in old["fx"]}, {n: s["plugin"] for n, s in slots.items()})
            for s in old["fx"]:
                at = places[s["slot"]]
                if at is None:
                    twins = [n for n, c in slots.items() if c["plugin"] == s["plugin"]]
                    for n in twins:                            # moved, not added: never switch it off below
                        slots.pop(n)
                    skipped.append(f"Track {t}, slot {s['slot']}: {s['plugin']} " + (
                        "moved, and FLLink cannot tell which one it is now" if twins or sum(
                            o["plugin"] == s["plugin"] for o in old["fx"]) > 1 else "is gone"))
                    continue
                c = slots.pop(at, None)
                if c is None:
                    continue
                if at != s["slot"]:
                    skipped.append(f"Track {t}: {s['plugin']} moved from slot {s['slot']} to {at}; its settings are back, "
                                   "the order is not (scripts cannot move effects)")
                have = dict(map(tuple, c["params"]))
                ops += [("plugins.setParamValue", [v, i, t, at, 0, False]) for i, v in s["params"] if have.get(i) != v]
                if s["mix"] is not None and c["mix"] != s["mix"]:
                    ops.append(("mixer.setPluginMixLevel", [t, at, s["mix"]]))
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
            i = moved.get(old["index"])
            c = chans.get(i)
            if c is None:
                continue
            for key, op in (("volume", ("channels.setChannelVolume", [i, old["volume"], 0, True])),
                            ("pan", ("channels.setChannelPan", [i, old["pan"], 0, True])),
                            ("pitch", ("channels.setChannelPitch", [i, old["pitch"], 1, 0, True])),
                            ("muted", ("channels.muteChannel", [i, int(old["muted"]), True]))):
                if c[key] != old[key]:
                    ops.append(op)
            have = dict(map(tuple, c["params"]))
            if c["plugin"] != old.get("plugin", c["plugin"]) or len(have) != len(old["params"]):
                skipped.append(f"Channel {i} {old.get('name', '')!r}: another instrument than in the snapshot")
                continue
            ops += [("plugins.setParamValue", [v, p, i, -1, 0, True]) for p, v in old["params"] if have.get(p) != v]
        was = {moved[c]: t for c, t in snap.get("targets", []) if c in moved}
        for c, t in current.get("targets", []):
            if c in was and was[c] != t:
                ops.append(("channels.setTargetFxTrack", [c, was[c], True]))
        known = {r["index"] for r in snap["tracks"]}
        for t, cur in now.items():                            # a track that was unused before
            if t not in known:
                ops += [("mixer.setPluginMixLevel", [t, s["slot"], 0.0]) for s in cur["fx"]]
        for n in range(0, len(ops), 100):
            self.bridge.batch(ops[n: n + 100])
        missed, checked = _verify(self.bridge, ops)
        skipped += missed
        if "song" not in snap:                                    # snapshots before this version
            skipped.append("Tempo and swing: this snapshot is older and has none")
            song = 0
        else:
            song = self._restore_song(snap["song"], current.get("song", {}), skipped)
        return {"changes": len(ops) + song, "checked": checked + song, "skipped": skipped}
