"""Record inside FL with our own plug-in "FLLink Tap" instead of the operating system.

The plug-in (plugin/source/fllinktap.cpp) sits in the last slot of the master. FLLink arms it through
its parameters, so recording needs no audio permission, no loopback device and no virtual driver,
and it lines up with the song position sample by sample.
"""
from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

from . import audio

NAME = "FLLink Tap"
RECORD, TAKE, TRACK = 0, 1, 2
ROOT = Path(__file__).resolve().parent.parent


def folder() -> Path:
    """Fixed, because FL's process does not see FLLINK_SESSION."""
    return Path.home() / "FLLink" / "tap"


# ---- build and install ----

def vst3_dir() -> Path:
    if os.environ.get("FLLINK_VST3_DIR"):
        return Path(os.environ["FLLINK_VST3_DIR"]).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Audio" / "Plug-Ins" / "VST3"
    if sys.platform == "win32":                     # per-user folder, no admin rights needed
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / "Common" / "VST3"
    return Path.home() / ".vst3"


def build() -> Path:
    """Build the bundle with CMake. Needs the VST 3 SDK in third_party/vst3sdk."""
    sdk = ROOT / "third_party" / "vst3sdk"
    if not (sdk / "pluginterfaces").is_dir():
        sdk.parent.mkdir(exist_ok=True)
        subprocess.run(["git", "clone", "--depth", "1", "--branch", "v3.8.1_build_84",
                        "https://github.com/steinbergmedia/vst3sdk.git", str(sdk)], check=True)
        subprocess.run(["git", "-C", str(sdk), "submodule", "update", "--init", "--depth", "1",
                        "base", "pluginterfaces", "public.sdk", "cmake"], check=True)
    cmake = shutil.which("cmake") or str(Path(sys.executable).parent / "cmake")
    out = ROOT / "build" / "plugin"
    gen = ["-G", "Ninja"] if shutil.which("ninja") or (Path(sys.executable).parent / "ninja").exists() else []
    subprocess.run([cmake, "-S", str(ROOT / "plugin"), "-B", str(out), *gen, "-DCMAKE_BUILD_TYPE=Release"], check=True)
    subprocess.run([cmake, "--build", str(out), "--config", "Release", "--target", "FLLinkTap"], check=True)
    found = list(out.rglob("FLLinkTap.vst3"))
    if not found:
        raise RuntimeError("Build fertig, aber FLLinkTap.vst3 nicht gefunden.")
    return found[0]


def install(bundle: Path | None = None) -> Path:
    bundle = bundle or next(iter((ROOT / "build" / "plugin").rglob("FLLinkTap.vst3")), None) or build()
    target = vst3_dir() / "FLLinkTap.vst3"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(bundle, target, symlinks=True)
    return target


# ---- recording ----

class PluginTap:
    """A recorder for FL.listen: same interface as audio.LoopbackRecorder, but exact.
    aligned=True tells the caller that the audio already starts at the song position."""
    aligned = True

    def __init__(self, fl):
        self.fl = fl
        self._slot: int | None = None

    def slot(self, track: int = 0) -> int:
        """Slot of the tap on a track, loaded on first use. Skripte cannot remove plug-ins, so it stays."""
        if track == 0 and self._slot is not None:
            return self._slot
        for s in self.fl.bridge.call("link.slots", track):
            if s["plugin"] == NAME:
                found = s["slot"]
                break
        else:
            try:
                found = self.fl.track(track).add(NAME).slot
            except Exception as e:
                raise RuntimeError(f"{NAME} lässt sich nicht laden: {e}. Einmal `fllink install-plugin` ausführen und in FL "
                                   "im Plugin Manager nach neuen Plugins suchen.") from e
        if track == 0:
            self._slot = found
        return found

    def record(self, seconds: float, start) -> np.ndarray:
        return self.record_tracks([0], seconds, start)[0]

    def record_tracks(self, tracks: list[int], seconds: float, start) -> dict[int, np.ndarray]:
        """Record several mixer tracks in one pass. Each gets its own tap in its last slot.
        The tap sits before the track's fader and pan, like every effect slot in FL."""
        b = self.fl.bridge
        slots = {t: self.slot(t) for t in tracks}
        take = random.randint(1, 9999)
        d = folder()
        d.mkdir(parents=True, exist_ok=True)
        for t in tracks:
            for ext in (".f32", ".idx", ".json"):
                (d / f"take{take}-track{t}{ext}").unlink(missing_ok=True)
        b.batch([op for t, s in slots.items() for op in (
            ("plugins.setParamValue", [take / 9999, TAKE, t, s, 0, False]),
            ("plugins.setParamValue", [t / 999, TRACK, t, s, 0, False]))])
        b.batch([("plugins.setParamValue", [1.0, RECORD, t, s, 0, False]) for t, s in slots.items()])
        try:
            start()
            time.sleep(seconds)
        finally:
            b.batch([("plugins.setParamValue", [0.0, RECORD, t, s, 0, False]) for t, s in slots.items()])
        return {t: self._read(d / f"take{take}-track{t}", seconds) for t in tracks}

    @staticmethod
    def _read(base: Path, seconds: float, timeout: float = 10.0) -> np.ndarray:
        meta, deadline = {}, time.monotonic() + timeout
        while not meta.get("done"):
            if time.monotonic() > deadline:
                raise RuntimeError(f"{NAME} hat {base.name} nicht fertig geschrieben. Ist das Plugin aktiv (nicht umgangen)?")
            try:
                meta = json.loads(base.with_suffix(".json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            time.sleep(0.02)
        if meta.get("overflow"):
            raise RuntimeError(f"{NAME}: Puffer übergelaufen, die Platte war zu langsam. Bitte wiederholen.")
        x = np.fromfile(base.with_suffix(".f32"), dtype="<f4").reshape(-1, 2).astype(np.float64)
        idx = np.fromfile(base.with_suffix(".idx"), dtype=[("time", "<i8"), ("frames", "<i4"), ("flags", "<i4")])
        rate = int(meta["rate"])
        offsets = np.concatenate([[0], np.cumsum(idx["frames"])])[:-1]
        playing = np.flatnonzero(idx["flags"] & 1)
        first = int(offsets[playing[0]]) if len(playing) else 0     # FL starts playing a few blocks after arming
        x = x[first:]
        if rate != audio.RATE:
            import math
            g = math.gcd(audio.RATE, rate)
            x = resample_poly(x, audio.RATE // g, rate // g, axis=0)
        for ext in (".f32", ".idx", ".json"):
            base.with_suffix(ext).unlink(missing_ok=True)
        return x[: int(seconds * audio.RATE)]
