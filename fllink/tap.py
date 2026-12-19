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

def ensure(fl, track: int = 0) -> dict:
    """Put FLLink Tap into the LAST effect slot of a mixer track (slot 10 on the master in FL 26.1), so it hears
    every effect before it, without moving any of the user's plug-ins.

    FL 2026 can load an effect into a given slot (its module ilmcp, which FL's own assistant uses). Scripts still
    cannot move a plug-in to another slot, so:
      - the last slot is free: the tap goes there; an older tap in another slot is removed (it holds no settings),
      - the last slot holds another plug-in: the tap goes into the highest free slot and `after` names the
        plug-ins behind it, whose effect the recording misses (moving them would lose their settings),
      - every slot is full: nothing is loaded.
    Older FL versions only load into the next free slot; the result then says so as well.
    Returns {"ok", "slot" (0-based or None), "visual" (1-based), "action", "after", "note"}."""
    b = fl.bridge
    i = fl.info()
    count = i.get("slots") or 10
    last = count - 1
    placed = bool(i.get("place"))
    rack = {s["slot"]: s["plugin"] for s in b.call("link.slots", track)}
    taps = sorted(s for s, name in rack.items() if name == NAME)
    where = "Master" if track == 0 else f"Insert {track}"

    def result(slot, action, note):
        after = [rack[s] for s in sorted(rack) if slot is not None and s > slot and rack[s] != NAME]
        ok = slot is not None and not after
        return {"ok": ok, "slot": slot, "visual": None if slot is None else slot + 1, "action": action,
                "after": after, "note": note}

    def wait(slot):
        for _ in range(40):                       # large plug-ins take a moment to appear
            now = {s["slot"]: s["plugin"] for s in b.call("link.slots", track)}
            if now.get(slot) == NAME:
                rack.clear(); rack.update(now)
                return True
            time.sleep(0.25)
        return False

    if last in taps:
        return result(last, "ok", f"{NAME} sitzt schon im letzten Slot ({last + 1}) von {where}.")
    free = [s for s in range(count) if s not in rack]
    if not placed:
        if taps:
            return result(taps[-1], "old_fl", f"{NAME} sitzt in Slot {taps[-1] + 1} von {where}. Dieses FL kann "
                                               "Plugins nicht gezielt platzieren.")
        if not free:
            return result(None, "full", f"Alle {count} Slots von {where} sind belegt. Einen freimachen, dann neu prüfen.")
        found = fl.track(track).add(NAME).slot
        rack[found] = NAME
        return result(found, "added", f"{NAME} in Slot {found + 1} von {where} geladen (nächster freier Slot; "
                                      "dieses FL kann Plugins nicht gezielt platzieren).")
    target = last if last not in rack else (free[-1] if free else None)
    if target is None:
        if taps:
            return result(taps[-1], "full", f"Alle Slots von {where} sind belegt, {NAME} sitzt in Slot {taps[-1] + 1}.")
        return result(None, "full", f"Alle {count} Slots von {where} sind belegt. Einen freimachen, dann neu prüfen.")
    if taps and taps[-1] > target:
        target = taps[-1]                          # the existing tap already sits further back
        return result(target, "ok", f"{NAME} sitzt in Slot {target + 1} von {where}; Slot {last + 1} ist belegt.")
    b.call("link.place", NAME, track, target, timeout=60)
    if not wait(target):
        return result(taps[-1] if taps else None, "failed",
                      f"FL hat {NAME} nicht geladen. `fllink install-plugin` ausführen und in FL im Plugin Manager "
                      "nach neuen Plugins suchen.")
    for old in taps:                               # an older tap further up the chain: ours, no settings
        b.call("link.clear", track, old, NAME)
        rack.pop(old, None)
    moved = f", alter Tap aus Slot {', '.join(str(t + 1) for t in taps)} entfernt" if taps else ""
    if target == last:
        return result(target, "placed", f"{NAME} in den letzten Slot ({last + 1}) von {where} gesetzt{moved}.")
    return result(target, "placed", f"Slot {last + 1} von {where} ist belegt. {NAME} sitzt in Slot {target + 1}{moved}. "
                                    "Was danach kommt, fehlt in der Aufnahme.")


# ---- recording ----

class PluginTap:
    """A recorder for FL.listen: same interface as audio.LoopbackRecorder, but exact.
    aligned=True tells the caller that the audio already starts at the song position."""
    aligned = True

    def __init__(self, fl):
        self.fl = fl
        fl.bridge.on_answer = status
        self._slots: dict[int, int] = {}

    def slot(self, track: int = 0) -> int:
        """Slot of the tap on a track. ensure() puts it into the last slot on first use."""
        if track in self._slots:
            return self._slots[track]
        found = ensure(self.fl, track)
        if found["slot"] is None:
            raise RuntimeError(found["note"])
        self._slots[track] = found["slot"]
        return found["slot"]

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
