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


# ---- what the plug-in's window shows ----

_beat = 0.0


def status(**fields) -> None:
    """Write ~/FLLink/tap/status.json for the plug-in's window: "time" (last answer from FL, for the green light) and
    "last" (the latest recording). Without fields it is a heartbeat, written at most every 2 s."""
    global _beat
    now = time.time()
    if not fields and now - _beat < 2:
        return
    _beat = now
    path = folder() / "status.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data.update(fields, time=round(now, 1))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass                                       # only a display; never let it break a command


def report(clip, where: str) -> None:
    """Show a recording in the plug-in's window: range, length, file, loudness and true peak."""
    s = clip.stats
    status(last={"where": where, "seconds": round(clip.seconds, 1), "file": Path(clip.path).name,
                 "lufs": s.get("lufs"), "true_peak_db": s.get("true_peak_db")})


# ---- build and install ----

def vst3_dir() -> Path:
    if os.environ.get("FLLINK_VST3_DIR"):
        return Path(os.environ["FLLINK_VST3_DIR"]).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Audio" / "Plug-Ins" / "VST3"
    if sys.platform == "win32":
        # FL 2026 (26.1.6) scans VST3 only in the system folder; extra search paths are scanned as VST2 only, so the
        # per-user folder %LOCALAPPDATA%\Programs\Common\VST3 is never found. Writing here needs admin rights.
        return Path(os.environ.get("COMMONPROGRAMFILES", r"C:\Program Files\Common Files")) / "VST3"
    return Path.home() / ".vst3"


def build() -> Path:
    """Build the bundle with CMake from a checkout of the repository. Fetches the VST 3 SDK into third_party/vst3sdk."""
    if not (ROOT / "plugin" / "CMakeLists.txt").is_file():
        raise RuntimeError("The plug-in sources are missing: build from a checkout of the repository, installed with "
                           "`pip install -e \".[plugin]\"`.")
    cmake = shutil.which("cmake") or next((str(p) for p in [Path(sys.executable).parent / "cmake"] if p.exists()), None)
    if cmake is None:
        raise RuntimeError("CMake is missing: `pip install -e \".[plugin]\"` installs CMake and Ninja; a C++ compiler "
                           "(Xcode command line tools, or Visual Studio Build Tools on Windows) is needed too.")
    sdk = ROOT / "third_party" / "vst3sdk"
    if (sdk / "pluginterfaces").is_dir() and not (sdk / "vstgui4" / "vstgui").is_dir():     # older checkout
        subprocess.run(["git", "-C", str(sdk), "submodule", "update", "--init", "--depth", "1", "vstgui4"], check=True)
    if not (sdk / "pluginterfaces").is_dir():
        sdk.parent.mkdir(exist_ok=True)
        subprocess.run(["git", "clone", "--depth", "1", "--branch", "v3.8.1_build_84",
                        "https://github.com/steinbergmedia/vst3sdk.git", str(sdk)], check=True)
        subprocess.run(["git", "-C", str(sdk), "submodule", "update", "--init", "--depth", "1",
                        "base", "pluginterfaces", "public.sdk", "cmake", "vstgui4"], check=True)
    out = ROOT / "build" / "plugin"
    ninja = shutil.which("ninja") or next((str(p) for p in [Path(sys.executable).parent / "ninja"] if p.exists()), None)
    if sys.platform == "win32" and not os.environ.get("VSCMD_VER"):
        ninja = None                                # outside a VS developer shell Ninja finds no compiler
    gen = ["-G", "Ninja", f"-DCMAKE_MAKE_PROGRAM={ninja}"] if ninja else []
    subprocess.run([cmake, "-S", str(ROOT / "plugin"), "-B", str(out), *gen, "-DCMAKE_BUILD_TYPE=Release"], check=True)
    subprocess.run([cmake, "--build", str(out), "--config", "Release", "--target", "FLLinkTap"], check=True)
    found = list(out.rglob("FLLinkTap.vst3"))
    if not found:
        raise RuntimeError("Build finished, but FLLinkTap.vst3 was not found.")
    return found[0]


def install(bundle: Path | None = None) -> Path:
    bundle = bundle or next(iter((ROOT / "build" / "plugin").rglob("FLLinkTap.vst3")), None) or build()
    target = vst3_dir() / "FLLinkTap.vst3"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(bundle, target, symlinks=True)
    except PermissionError:
        if sys.platform != "win32":
            raise
        _copy_elevated(Path(bundle), target)
    return target


def _copy_elevated(source: Path, target: Path) -> None:
    """Copy the bundle with admin rights; Windows shows its UAC prompt. robocopy /MIR replaces an older copy."""
    args = f'"{source}" "{target}" /MIR /NFL /NDL /NJH /NJS'
    ps = (f"$p = Start-Process robocopy.exe -ArgumentList '{args}' -Verb RunAs -Wait -PassThru; "
          "exit $p.ExitCode")
    code = subprocess.run(["powershell", "-NoProfile", "-Command", ps]).returncode
    if code >= 8 or not (target / "Contents").is_dir():    # robocopy: 0-7 is success
        raise PermissionError(f"Kopieren nach {target} fehlgeschlagen (robocopy {code}). Als Administrator "
                              "ausführen oder FLLINK_VST3_DIR auf einen Ordner setzen, den FL als VST3 durchsucht.")


# ---- start check ----

def _where(track: int) -> str:
    return "Master" if track == 0 else f"Insert {track}"


def ensure(fl, track: int = 0, info: dict | None = None, slots: list | None = None) -> dict:
    """Put FLLink Tap BEHIND every effect of a mixer track, so it hears what the track really sends on.
    It never moves or removes the user's plug-ins. info and slots (link.info, link.slots of this track) save a call.

    With ilmcp (FL builds that offer it to scripts) the tap goes straight into the last slot. Without it (FL 26.1.7)
    FL loads into the FIRST FREE slot, so the tap is only loaded when that slot lies behind every effect.
    A tap with an effect behind it is never used: the recording would miss that effect. Then `ok` is False,
    `after` names the effects behind it and `note` says what the user can do.
    Returns {"ok", "slot" (0-based or None), "visual" (1-based), "action", "after", "note"}."""
    b = fl.bridge
    i = info or fl.info()
    count = i.get("slots") or 10
    last = count - 1
    rack = {s["slot"]: s["plugin"] for s in (slots if slots is not None else b.call("link.slots", track))}
    taps = sorted(s for s, name in rack.items() if name == NAME)
    where = _where(track)

    def behind(slot):
        return [rack[s] for s in sorted(rack) if s > slot and rack[s] != NAME]

    def result(slot, action, note):
        after = behind(slot) if slot is not None else []
        return {"ok": slot is not None and not after, "slot": slot, "visual": None if slot is None else slot + 1,
                "action": action, "after": after, "note": note}

    def wait(slot):
        for _ in range(40):                       # large plug-ins take a moment to appear
            now = {s["slot"]: s["plugin"] for s in b.call("link.slots", track)}
            if now.get(slot) == NAME:
                rack.clear(); rack.update(now)
                return True
            time.sleep(0.25)
        return False

    good = [t for t in taps if not behind(t)]
    if last in taps or (good and not i.get("place")):
        slot = last if last in taps else good[-1]
        return result(slot, "ok", f"{NAME} sits behind every effect of {where} (slot {slot + 1}).")
    free = [s for s in range(count) if s not in rack]
    effects = [s for s, name in rack.items() if name != NAME]
    top = max(effects, default=-1)                # the tap must sit behind this slot
    fix = (f"Drag {NAME} into the last slot ({last + 1}) of {where} by hand, or free a slot behind the effects. "
           "FLLink does not move plug-ins, because that would lose their settings.")
    if not free:
        if taps:
            return result(taps[-1], "full", f"All {count} slots of {where} are in use and {NAME} (slot {taps[-1] + 1}) "
                                            f"sits before {', '.join(behind(taps[-1]))}. {fix}")
        return result(None, "full", f"All {count} slots of {where} are in use. Free the last slot, then check again.")
    if not i.get("place"):                        # FL loads into the first free slot
        if free[0] < top:
            note = (f"{NAME} would land in slot {free[0] + 1} of {where}, before {', '.join(behind(free[0]))}, "
                    f"because FL loads plug-ins into the first free slot. Not loaded. {fix}")
            if taps:
                note = (f"{NAME} in slot {taps[-1] + 1} of {where} sits before {', '.join(behind(taps[-1]))}. "
                        f"A new one would land in slot {free[0] + 1}, also too early. {fix}")
            return {**result(taps[-1] if taps else None, "blocked", note), "ok": False}
        found = fl.track(track).add(NAME).slot
        rack[found] = NAME
        old = f" The old {NAME} in slot {taps[-1] + 1} sits before effects; you can delete it." if taps else ""
        return result(found, "added", f"{NAME} loaded into slot {found + 1} of {where}, behind every effect.{old}")
    target = last if last not in rack else free[-1]
    if target < top:
        note = f"Slot {last + 1} of {where} holds {rack[last]} and every free slot lies before it. Not loaded. {fix}"
        return {**result(taps[-1] if taps else None, "blocked", note), "ok": False}
    b.call("link.place", NAME, track, target, timeout=60)
    if not wait(target):
        return {**result(None, "failed", f"FL did not load {NAME}. Run `fllink install-plugin`, then in FL "
                                         "Options > Manage plugins > Find plugins."), "ok": False}
    for old in taps:                               # an older tap further up the chain: ours, no settings
        b.call("link.clear", track, old, NAME)
        rack.pop(old, None)
    moved = f", old tap in slot {', '.join(str(t + 1) for t in taps)} removed" if taps else ""
    return result(target, "placed", f"{NAME} placed into slot {target + 1} of {where}, behind every effect{moved}.")


# ---- recording ----

class PluginTap:
    """A recorder for FL.listen: same interface as audio.LoopbackRecorder, but exact.
    aligned=True tells the caller that the audio already starts at the song position."""
    aligned = True

    def __init__(self, fl):
        self.fl = fl
        fl.bridge.on_answer = status
        self.problems: dict[int, str] = {}         # tracks the last record_tracks left out, with the reason

    def slots(self, tracks: list[int]) -> dict[int, int]:
        """Slot of a tap behind every effect, per track. Checked before every recording, since the user may have
        added effects since. Tracks without one go to self.problems; the master must have one."""
        found = self.fl.bridge.batch([("link.info", [])] + [("link.slots", [t]) for t in tracks])
        info, ready = found[0], {}
        self.problems = {}
        for t, rack in zip(tracks, found[1:]):
            r = ensure(self.fl, t, info, rack)
            if r["ok"]:
                ready[t] = r["slot"]
            else:
                self.problems[t] = r["note"]
        if 0 in self.problems:
            raise RuntimeError(self.problems[0])
        return ready

    def record(self, seconds: float, start) -> np.ndarray:
        return self.record_tracks([0], seconds, start)[0]

    def record_tracks(self, tracks: list[int], seconds: float, start) -> dict[int, np.ndarray]:
        """Record several mixer tracks in one pass. Each gets its own tap behind its effects.
        The tap sits before the track's fader and pan, like every effect slot in FL.
        A track whose tap cannot sit behind its effects is left out and named in self.problems."""
        b = self.fl.bridge
        slots = self.slots(tracks)
        if not slots:
            raise RuntimeError(" ".join(self.problems.values()))
        take = random.randint(1, 9999)
        d = folder()
        d.mkdir(parents=True, exist_ok=True)
        for t in slots:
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
        return {t: self._read(d / f"take{take}-track{t}", seconds) for t in slots}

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
