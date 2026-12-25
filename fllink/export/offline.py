"""Export faster than real time: FL renders, FLLink Tap records.

FL's script API has no render command, and FL's command line renderer (FL64.exe /R) only runs while FL is closed.
So the user starts FL's own export once (File > Export > WAV, Ctrl+R): FL renders offline, faster than real time,
and FLLink Tap in the master's last slot records that render, because the host tells it (VST3 processMode
kOffline). FLLink arms the tap first (parameter "Offline"), then waits for the finished recording and writes the
files with the same measurement as fl.export. The file FL writes itself is not used.

FL renders the timeline selection if there is one (manual, "Save/export file formats"), so FLLink selects the wanted
bars before it asks, and clears a selection for the whole song. Afterwards the user's selection comes back.

One call; the user acts in between, asked by FLLink Tap (never by the model):
    fl.export("~/Music/mix.wav", offline=True)   # arms the tap, FLLink Tap asks for Ctrl+R, FLLink waits, cuts the
                                                 # bars and writes the files
fl.export_finish() waits again for a render that is still armed (after a timeout).
With FLLink Stems in the master's last slot the same render also gives up to 16 aux inputs as stems.
No operating-system permission and no keystroke from FLLink: the user starts the export.
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import numpy as np

from .. import audio, tap
from ..bridge import FLError

OFFLINE = 4                                    # FLLink Tap parameter: arm for the next offline render
LIVE_BUTTON = "Record live now"


class NotStarted(Exception):
    """Nobody started FL's export in time; the tap is disarmed again and the caller records live."""


def _job_file() -> Path:
    return tap.folder() / "offline-job.json"


def _base(job: dict) -> Path:
    return tap.folder() / f"take{job['take']}-track0"


def _clean(base: Path) -> None:
    for ext in tap.PARTS:
        base.with_suffix(ext).unlink(missing_ok=True)


def arm(fl, path: Path | None, bars, fmt: str, stems: bool, overwrite: bool, preroll: float = 0,
        options: dict | None = None) -> dict:
    """Arm the master's tap for FL's next offline export and remember what to write (path None: nothing, the caller
    takes the audio). Returns the job."""
    rec = tap.PluginTap(fl)
    slot = rec.slots([0])[0]
    plugin = next(s["plugin"] for s in fl.bridge.call("link.slots", 0) if s["slot"] == slot)
    if stems and plugin != tap.STEMS:
        raise RuntimeError(f"Offline stems need {tap.STEMS} in the master's last slot (it has {plugin}). Otherwise "
                           "let FL export with 'Split mixer tracks' and read the folder with fl.multitrack(folder=...).")
    if path is not None:
        target = path / f"00 Master.{fmt}" if stems else path
        if target.exists() and not overwrite:
            raise FileExistsError(f"{target} exists. Choose another name, or pass overwrite=True.")
    if preroll < 0:
        raise ValueError("preroll is a number of bars >= 0")
    take = random.randint(1, 9999)
    tap.folder().mkdir(parents=True, exist_ok=True)
    i = fl.info()
    if i["playing"]:
        fl.bridge.call("transport.stop")
    job = {"take": take, "slot": slot, "path": None if path is None else str(path), "bars": bars, "format": fmt,
           "stems": stems, "overwrite": overwrite, "session": i.get("session"), "tempo": i["tempo"], "ppq": i["ppq"],
           "ppb": i["ppb"], "song_ms": i.get("song_ms"), "song_ticks": i.get("song_ticks"), "time": time.time(),
           "options": options or {}}
    _clean(_base(job))
    if i["can_select"]:
        with fl.changes.quiet():
            job["selection"] = fl.bridge.batch([("arrangement.selectionStart", []), ("arrangement.selectionEnd", [])])
            ops = [("arrangement.selectionClear", [])]
            if bars != "full":
                lo, hi = (round((b - 1) * i["ppb"]) for b in bars)
                job["from_tick"] = max(0, lo - round(preroll * i["ppb"]))
                ops.append(("arrangement.selectionSet", [job["from_tick"], hi, False, True, False]))
            fl.bridge.batch(ops)
    fl.bridge.batch([("plugins.setParamValue", [take / 9999, tap.TAKE, 0, slot, 0, False]),
                     ("plugins.setParamValue", [0.0, tap.TRACK, 0, slot, 0, False]),
                     ("plugins.setParamValue", [1.0, OFFLINE, 0, slot, 0, False])])
    _job_file().write_text(json.dumps(job), encoding="utf-8")
    try:                                         # also say it in FL's hint bar, where the user looks
        fl.bridge.call("ui.setHintMsg", "FLLink: press Ctrl+R and Start to export (any file name)")
    except Exception:
        pass  # the hint bar is a courtesy; the Tap card says the same
    return job


def _restore_selection(fl, job: dict) -> None:
    if "selection" not in job or fl.info().get("session") != job["session"]:
        return
    ops, (lo, hi) = [("arrangement.selectionClear", [])], job["selection"]
    if hi > lo >= 0:
        ops.append(("arrangement.selectionSet", [lo, hi, False, True, False]))
    with fl.changes.quiet():
        fl.bridge.batch(ops)


def disarm(fl, job: dict) -> None:
    """Take the arm back: a later export by the user must not be recorded. Only if the same project is still open and
    the tap still sits in its slot. FLError when FL does not answer (its export dialog is open)."""
    now, rack = fl.bridge.batch([("link.info", []), ("link.slots", [0])])
    if now.get("session") == job["session"] and any(
            s["slot"] == job["slot"] and s["plugin"] in tap.TAPS for s in rack):
        fl.bridge.call("plugins.setParamValue", 0.0, OFFLINE, 0, job["slot"], 0, False)
        _restore_selection(fl, job)


def load_job() -> dict:
    try:
        return json.loads(_job_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise FLError("No offline export is armed. Call fl.export(..., offline=True) first.") from None


def render(fl, job: dict, timeout: float = 900, start_within: float | None = None) -> np.ndarray:
    """Wait for the armed render and return its audio at 48 kHz, cut to the job's bars (all channels of the tap).
    start_within: raise NotStarted if the render has not begun after so many seconds or the user clicks the card's
    button; without it wait for the whole `timeout`."""
    base = _base(job)
    where = "the whole song" if job["bars"] == "full" else f"bars {job['bars'][0]:g} to {job['bars'][1]:g}"
    name = Path(job["path"]).name if job["path"] else "its own file"
    text = (f"Start FL's export: File > Export > WAV file (Ctrl+R), mode Song, then Start. Any file name will do; "
            f"FLLink records the render and writes {name} ({where}) itself.")
    if start_within is not None:
        text += " Without it FLLink records live when the time is up."
    with tap.busy(fl, text, start_within or timeout, ask=True,
                  confirm=LIVE_BUTTON if start_within is not None else None) as update:
        try:
            meta = _wait(fl, job, base, timeout, start_within, update)
        except NotStarted:
            raise                                           # disarmed already
        except BaseException as e:
            # only a timed-out fl.export stays armed, for fl.export_finish(); else the user's next export would be
            # recorded and their selection would stay changed
            if job["path"] is None or not isinstance(e, FLError):
                try:
                    disarm(fl, job)
                    _job_file().unlink(missing_ok=True)
                except FLError:                             # FL is in its export dialog
                    pass
            raise
    if meta.get("overflow"):
        raise FLError("FLLink Tap lost audio during the render. Please export again.")
    rate, channels = int(meta["rate"]), int(meta.get("channels", 2))
    x = np.fromfile(base.with_suffix(".f32"), dtype="<f4").reshape(-1, channels).astype(np.float64)
    idx = np.fromfile(base.with_suffix(".idx"), dtype=[("time", "<i8"), ("frames", "<i4"), ("flags", "<i4")])
    try:
        beats = np.fromfile(base.with_suffix(".ppq"), dtype="<f8")
    except OSError:                                         # FLLink Tap built before 0.7.0
        beats = None
    _clean(base)
    _job_file().unlink(missing_ok=True)
    _restore_selection(fl, job)
    x = cut(x, idx, rate, job, beats)
    if rate != audio.RATE:
        from math import gcd
        from scipy.signal import resample_poly
        g = gcd(audio.RATE, rate)
        x = resample_poly(x, audio.RATE // g, rate // g, axis=0)
    return x


def collect(fl, timeout: float = 900, start_within: float | None = None) -> dict:
    """Wait for the armed render, cut the range and write the files. Returns what fl.export returns."""
    from . import files as out
    job = load_job()
    if job["path"] is None:
        raise FLError("The armed render belongs to fl.listen. Call fl.listen again.")
    x = render(fl, job, timeout, start_within)
    fl._check(x[:, :2])
    path, fmt = Path(job["path"]), job["format"]
    where = "whole song" if job["bars"] == "full" else f"bars {job['bars'][0]:g}-{job['bars'][1]:g}"
    silent = []
    if not job["stems"]:
        items = [("Master", fl._clip(x[:, :2], f"Offline export, {where}"), path)]
    else:
        items = [("Master", fl._clip(x[:, :2], f"Offline export, {where}, Master"), path / f"00 Master.{fmt}")]
        for n in range(1, x.shape[1] // 2):
            s = x[:, 2 * n: 2 * n + 2]
            if np.abs(s).max(initial=0) < 1e-4:
                silent.append(f"Input {n}")
                continue
            items.append((f"Input {n}", fl._clip(s, f"Offline export, {where}, Input {n}"),
                          path / f"{n:02d} Input {n}.{fmt}"))
    song = job["song_ms"] / 1000 if job["bars"] == "full" and job.get("song_ms") else None
    files = out.write_all(items, fmt, job["overwrite"], song_seconds=song, **job.get("options", {}))
    if silent:
        files["_silent"] = silent
    return {"format": fmt, "range": where, "files": files, "offline": True}


def _wait(fl, job: dict, base: Path, timeout: float, start_within: float | None = None, update=None) -> dict:
    began = time.monotonic()
    deadline = began + timeout
    ask_end = None if start_within is None else began + start_within
    while True:
        try:
            meta = json.loads(base.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        if meta.get("done") and meta.get("offline"):
            return meta
        if meta and ask_end is not None:                    # the render runs: no way back to live
            ask_end = None
            if update:
                update("FL is rendering and FLLink records it. Please wait.", None)
        now = time.monotonic()
        if ask_end is not None and (now >= ask_end or tap.confirmed()):
            try:
                disarm(fl, job)
            except FLError:                                 # FL is in its export dialog: the user is on it
                ask_end = time.monotonic() + 5
            else:
                time.sleep(0.2)
                if not base.with_suffix(".json").exists():  # else the render began at the last moment
                    _job_file().unlink(missing_ok=True)
                    raise NotStarted(f"nobody started FL's export within {now - began:.0f} s")
                ask_end = None
        if now > deadline:
            raise FLError(f"No finished export from FL within {timeout:g} s. Has the user started File > Export? "
                          + ("The tap stays armed; call fl.export_finish() again after the export." if job["path"] else
                             "Record live with offline=False."))
        time.sleep(0.2)


def cut(x: np.ndarray, idx: np.ndarray, rate: int, job: dict, beats: np.ndarray | None = None) -> np.ndarray:
    """The recorded render cut to job["bars"]. beats: the song position of each block in quarter notes as FL
    reported it, so tempo changes are followed exactly; without it (older FLLink Tap) one tempo is assumed."""
    if job["bars"] == "full":
        return x                                            # with FL's tail after the song (reverb, delay)
    ticks = [round((b - 1) * job["ppb"]) for b in job["bars"]]
    starts = np.concatenate([[0], np.cumsum(idx["frames"])])[:-1].astype(float)
    song = (job.get("song_ms") or 0) / 1000
    base = job.get("from_tick", 0)
    if beats is not None and len(beats) == len(idx) > 1 and beats[0] >= 0 and (np.diff(beats) > 0).all():
        first = beats[0] * job["ppq"]
        last = (beats[-1] - beats[-2]) / idx["frames"][-2] * idx["frames"][-1]      # the final block's own length
        beats, starts = np.append(beats, beats[-1] + last), np.append(starts, len(x))

        def frame(tick):
            return float(np.interp(tick / job["ppq"], beats, starts))
        end = beats[-1] * job["ppq"]
    else:
        ticks_ms = (job.get("song_ticks") or 0) / job["ppq"] * 60 / job["tempo"]
        if song and ticks_ms and abs(ticks_ms / song - 1) > 0.02:
            raise RuntimeError("The song changes its tempo, and this FLLink Tap does not report beats, so the bars "
                               "cannot be cut exactly. Update it with `fllink install-plugin --rebuild`, or use "
                               "offline=False.")
        per_tick = 60 / job["tempo"] / job["ppq"] * rate
        t0 = int(idx["time"][0]) if len(idx) and idx["time"][0] >= 0 else 0      # samples from song start
        first = t0 / per_tick

        def frame(tick):
            return tick * per_tick - t0
        end = first + len(x) / per_tick
    # FL rendered only the selection but counts from 0: shorter than the song, although it "starts" before our bars
    if base and first < 1 and song and len(x) / rate < song - 0.5:
        ticks = [t - base for t in ticks]
    if ticks[0] < first - 1 or ticks[1] > end + 1:
        raise RuntimeError(f"The render does not hold the whole range: FL rendered {len(x) / rate:.1f} s from bar "
                           f"{first / job['ppb'] + 1:.1f}. Export with mode Song.")
    lo, hi = (max(0, round(frame(t))) for t in ticks)
    if hi > len(x) + 1:
        raise RuntimeError(f"The render ends before the range: FL rendered {len(x) / rate:.1f} s. Export with mode Song.")
    return x[lo:hi]
