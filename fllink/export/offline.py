"""Export faster than real time: FL renders, FLLink Tap records.

FL's script API has no render command, and FL's command line renderer (FL64.exe /R) only runs while FL is closed.
So the user starts FL's own export once (File > Export > WAV, Ctrl+R): FL renders offline, faster than real time,
and FLLink Tap in the master's last slot records that render, because the host tells it (VST3 processMode
kOffline). FLLink arms the tap first (parameter "Offline"), then waits for the finished recording and writes the
files with the same measurement as fl.export. The file FL writes itself is not used.

Two steps, because the user must act in between:
    job = fl.export("~/Music/mix.wav", offline=True)   # arms the tap, returns job["ask_user"]
    ... the user presses Ctrl+R in FL and starts the export ...
    fl.export_finish()                                  # waits for the render, cuts the bars, writes the files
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

OFFLINE = 4                                    # FLLink Tap parameter: arm for the next offline render


def _job_file() -> Path:
    return tap.folder() / "offline-job.json"


def arm(fl, path: Path, bars, fmt: str, stems: bool, overwrite: bool) -> dict:
    """Arm the master's tap for FL's next offline export and remember what to write. Returns the job with ask_user."""
    rec = tap.PluginTap(fl)
    slot = rec.slots([0])[0]
    plugin = next(s["plugin"] for s in fl.bridge.call("link.slots", 0) if s["slot"] == slot)
    if stems and plugin != tap.STEMS:
        raise RuntimeError(f"Offline stems need {tap.STEMS} in the master's last slot (it has {plugin}). Otherwise "
                           "let FL export with 'Split mixer tracks' and read the folder with fl.multitrack(folder=...).")
    targets = [path] if not stems else [path / f"00 Master.{fmt}"]
    for t in targets:
        if t.exists() and not overwrite:
            raise FileExistsError(f"{t} exists. Choose another name, or pass overwrite=True.")
    take = random.randint(1, 9999)
    d = tap.folder()
    d.mkdir(parents=True, exist_ok=True)
    for ext in (".f32", ".idx", ".json"):
        (d / f"take{take}-track0{ext}").unlink(missing_ok=True)
    fl.bridge.batch([("plugins.setParamValue", [take / 9999, tap.TAKE, 0, slot, 0, False]),
                     ("plugins.setParamValue", [0.0, tap.TRACK, 0, slot, 0, False]),
                     ("plugins.setParamValue", [1.0, OFFLINE, 0, slot, 0, False])])
    i = fl.info()
    job = {"take": take, "slot": slot, "path": str(path), "bars": bars, "format": fmt, "stems": stems,
           "overwrite": overwrite, "session": i.get("session"), "tempo": i["tempo"], "ppq": i["ppq"], "ppb": i["ppb"],
           "song_ms": i.get("song_ms"), "time": time.time()}
    _job_file().write_text(json.dumps(job), encoding="utf-8")
    try:                                         # also say it in FL's hint bar, where the user looks
        fl.bridge.call("ui.setHintMsg", "FLLink: press Ctrl+R and Start to export (any file name)")
    except Exception:
        pass
    where = "the whole song" if bars == "full" else f"bars {bars[0]} to {bars[1]}"
    job["ask_user"] = ("Please start FL's export now: File > Export > WAV file (Ctrl+R), mode Song (\"Full song\"), "
                       "then Start. Any file name will do; FLLink records the render itself and writes "
                       f"{path.name} ({where}). Tell me when FL has finished.")
    return job


def collect(fl, timeout: float = 900) -> dict:
    """Wait for the armed render, cut the range and write the files. Returns what fl.export returns."""
    from ..sdk import FLError, _write_audio
    try:
        job = json.loads(_job_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise FLError("No offline export is armed. Call fl.export(..., offline=True) first.") from None
    base = tap.folder() / f"take{job['take']}-track0"
    with tap.busy(fl, "Ctrl+R drücken, dann Start (Dateiname egal): FLLink nimmt den Export auf", timeout, ask=True):
        meta = _wait(base, timeout)
    if meta.get("overflow"):
        raise FLError("FLLink Tap lost audio during the render. Please export again.")
    rate, channels = int(meta["rate"]), int(meta.get("channels", 2))
    x = np.fromfile(base.with_suffix(".f32"), dtype="<f4").reshape(-1, channels).astype(np.float64)
    idx = np.fromfile(base.with_suffix(".idx"), dtype=[("time", "<i8"), ("frames", "<i4"), ("flags", "<i4")])
    x = cut(x, idx, rate, job)
    if rate != audio.RATE:
        from math import gcd
        from scipy.signal import resample_poly
        g = gcd(audio.RATE, rate)
        x = resample_poly(x, audio.RATE // g, rate // g, axis=0)
    path, fmt, over = Path(job["path"]), job["format"], job["overwrite"]
    where = "ganzer Song" if job["bars"] == "full" else f"Takt {job['bars'][0]}-{job['bars'][1]}"
    if not job["stems"]:
        files = {"Master": _write_audio(fl._clip(x[:, :2], f"Offline-Export, {where}"), path, fmt, over)}
    else:
        files, silent = {"Master": _write_audio(fl._clip(x[:, :2], f"Offline-Export, {where}, Master"),
                                                path / f"00 Master.{fmt}", fmt, over)}, []
        for n in range(1, channels // 2):
            s = x[:, 2 * n: 2 * n + 2]
            if np.abs(s).max(initial=0) < 1e-4:
                silent.append(f"Input {n}")
                continue
            files[f"Input {n}"] = _write_audio(fl._clip(s, f"Offline-Export, {where}, Input {n}"),
                                               path / f"{n:02d} Input {n}.{fmt}", fmt, over)
        if silent:
            files["_silent"] = silent
    for ext in (".f32", ".idx", ".json"):
        base.with_suffix(ext).unlink(missing_ok=True)
    _job_file().unlink(missing_ok=True)
    return {"format": fmt, "range": where, "files": files, "offline": True}


def _wait(base: Path, timeout: float) -> dict:
    from ..sdk import FLError
    meta, deadline = {}, time.monotonic() + timeout
    while not (meta.get("done") and meta.get("offline")):
        if time.monotonic() > deadline:
            raise FLError(f"No finished export from FL within {timeout:g} s. Has the user started File > Export? "
                          "The tap stays armed; call fl.export_finish() again after the export.")
        try:
            meta = json.loads(base.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    return meta


def cut(x: np.ndarray, idx: np.ndarray, rate: int, job: dict) -> np.ndarray:
    """The recorded render, from the song position of its first block, cut to job["bars"]."""
    first = int(idx["time"][0]) if len(idx) and idx["time"][0] >= 0 else 0      # samples from song start
    per_tick = 60 / job["tempo"] / job["ppq"] * rate
    if job["bars"] == "full":
        lo, hi = 0, None                                    # with FL's tail after the song (reverb, delay)
    else:
        a, b = job["bars"]
        lo, hi = round((a - 1) * job["ppb"] * per_tick), round((b - 1) * job["ppb"] * per_tick)
    lo, hi = max(0, lo - first), None if hi is None else max(0, hi - first)
    if hi is not None and hi > len(x):
        raise RuntimeError(f"The render ends before the range: FL rendered {len(x) / rate:.1f} s from "
                           f"{first / rate:.1f} s. Export the whole song (mode Song).")
    return x[lo:hi]
