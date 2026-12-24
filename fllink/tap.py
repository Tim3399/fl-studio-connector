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
from contextlib import contextmanager
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

from . import audio
from .platforms import current as platform

NAME = "FLLink Tap"
STEMS = "FLLink Stems"          # prototype: the tap with 16 extra inputs, for stems in one playback
TAPS = (NAME, STEMS)
RECORD, TAKE, TRACK = 0, 1, 2
PARTS = (".f32", ".idx", ".ppq", ".json")   # files of a take; .ppq (beats per block) since 0.7.0
ROOT = Path(__file__).resolve().parent.parent


def folder() -> Path:
    """Fixed, because FL's process does not see FLLINK_SESSION."""
    return Path.home() / "FLLink" / "tap"


def alive(within: float = 15.0) -> int:
    """How many FLLink Tap instances run now: each writes tap/alive/<id>.txt (its time) every 2 s and deletes it
    when FL unloads it. Files older than `within` seconds (FL crashed) are removed."""
    count, now = 0, time.time()
    for f in (folder() / "alive").glob("*.txt"):
        try:
            t = float(f.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            continue
        if now - t <= within:
            count += 1
        else:
            f.unlink(missing_ok=True)
    return count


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
    data.update(fields)
    if set(fields) != {"step"}:                    # a script's step says nothing about FL answering
        data["time"] = round(now, 1)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.stem}-{os.getpid()}.tmp")    # one per process: no Errno 13 between two
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass                                       # only a display; never let it break a command


# ---- open the window when FLLink starts working ----

IDLE = 30.0                     # a job after this many quiet seconds counts as the start of new work
last_job_end = 0.0              # when the connector finished its last job; 0: none yet


def _settings_path() -> Path:
    return folder() / "settings.json"


def settings() -> dict:
    """The plug-in's settings: {"open_on_job": bool (default False), "start_connector": bool (default True)}. start_connector:
    FLLink Tap starts the connector by itself while FL runs and none answers."""
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {"open_on_job": bool(data.get("open_on_job", False)),     # Tim 2026-12-23: no jump for plain work
            "start_connector": bool(data.get("start_connector", True))}


def set_open_on_job(on: bool) -> dict:
    data = settings()
    data["open_on_job"] = bool(on)
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def open_window(fl, track: int = 0) -> int | None:
    """Open (or bring to the front) the window of FLLink Tap on a mixer track, the master by default, wherever the tap
    sits. FL's mixer.focusEditor opens a closed plug-in window too (live test, FL 2026 on Windows, 19 Dec 2026).
    Returns the 0-based slot, or None when the track has no tap."""
    taps = [s["slot"] for s in fl.bridge.call("link.slots", track) if s["plugin"] in TAPS]
    if not taps:
        return None
    fl.bridge.call("mixer.focusEditor", track, taps[-1])
    return taps[-1]


def on_job_start(fl, now: float | None = None) -> bool:
    """Called by the connector when a job starts. Tim (2026-12-23): work without mouse and keyboard only shows a calm
    "FLLink is working" frame in FLLink Tap and the window does not jump to the front; it comes up for a step that
    needs it (fl.busy: keys, recordings, cards). fl.tap_window(open_on_job=True) brings back the old behaviour
    (open after IDLE quiet seconds). Returns whether it opened. Never raises: only a convenience."""
    now = time.time() if now is None else now
    if now - last_job_end <= IDLE or not settings()["open_on_job"]:
        return False
    try:
        return open_window(fl) is not None
    except Exception as e:
        print(f"FLLink Tap window not opened: {e}", flush=True)
        return False


def on_batch_end(fl) -> None:
    """All jobs of a batch are through (Tim): FL and FLLink Tap's window come to the front, where the "Done" card
    shows. Never raises: only a convenience."""
    try:
        open_window(fl)
        platform.bring_fl_to_front()
    except Exception as e:
        print(f"FLLink Tap window not brought to the front: {e}", flush=True)


def on_job_end(now: float | None = None) -> None:
    global last_job_end
    last_job_end = time.time() if now is None else now


# ---- "hands off": the window warns while FLLink presses keys or records ----

UNKNOWN_LIMIT = 600             # a warning without a known end disappears after this many seconds (crash safety)


@contextmanager
def busy(fl, reason: str, seconds: float | None = None, keys: bool = False, ask: bool = False,
         confirm: str | None = None):
    """While the block runs, FLLink Tap's window comes to the front and shows a large warning not to use mouse and
    keyboard, with the reason and the time left. keys=True: FLLink presses shortcuts in FL (Alt+arrow in the mixer),
    so any key the user presses lands in the same place. Yields update(reason=None, seconds=None) to change the text or
    restart the countdown. Nested blocks show the inner one and restore the outer one afterwards.
    ask=True turns it around: FLLink waits for the USER to do the step in `reason` (a blue card "Your turn in FL").
    confirm="Done" adds a button with that label to the blue card; a click writes tap/confirm.txt (see confirmed)."""
    global _busy
    outer = _busy

    def show(text: str, secs: float | None) -> None:
        global _busy
        now = time.time()
        _busy = {"reason": text, "since": round(now, 1), "keys": bool(keys or (outer or {}).get("keys")),
                 "until": round(now + secs, 1) if secs else None, "ask": bool(ask)}
        if confirm:
            _busy["confirm"] = confirm
        status(busy=_busy)

    if keys and not (outer or {}).get("keys"):
        allow_input(fl, reason)                  # once per job, before the first key (Tim)
    if keys:
        _input["used"] = True                    # the "FL is yours again" card only after such jobs (Tim)
    show(reason, seconds)
    if outer is None:
        try:
            open_window(fl)                      # front first: a following ui.setFocused gives FL back the keyboard
        except Exception:                        # noqa: S110 - only a display, never fail the work for it
            pass

    def update(reason: str | None = None, seconds: float | None = None) -> None:
        show(reason or _busy["reason"], seconds)

    try:
        yield update
    finally:
        _busy = outer
        status(busy=outer)
        if outer is None:                        # FL brought the channel rack or piano roll over the window (Tim)
            try:
                open_window(fl)
            except Exception:                    # noqa: S110 - only a display, never fail the work for it
                pass


_busy: dict | None = None


ASK_INPUT = True                                 # tests turn it off: no one there to click
INPUT_TIMEOUT = 180.0
_input = {"ok": False, "used": False}


def new_job() -> None:
    """A new job (one `fllink exec` script, one MCP call) starts: before its first key or mouse click FLLink asks the
    user again (Tim: once per job, the next call needs a new confirmation)."""
    _input["ok"] = _input["used"] = False


def took_keys() -> bool:
    """Did the job that ran last take over mouse and keyboard (a busy(keys=True) step)?"""
    return _input["used"]


def allow_input(fl, what: str) -> None:
    """Before FLLink takes over mouse and keyboard the user allows it once for this job in FLLink Tap, so nobody is
    surprised (Tim). Without a click FLLink presses no key and raises FLError; nothing was changed by this step."""
    if _input["ok"] or not ASK_INPUT:
        return
    from .bridge import FLError
    try:
        ask_until(fl, "FLLink wants to use mouse and keyboard in FL for this job, starting with: "
                      f"{what}. Click Allow, then keep your hands off mouse and keyboard until the orange card is "
                      "gone. FLLink asks again for the next job.", lambda: False, INPUT_TIMEOUT,
                  what="allowing mouse and keyboard", confirm="Allow")
    except FLError:
        raise FLError(f"The user did not allow mouse and keyboard in FLLink Tap within {INPUT_TIMEOUT:g} s, so FLLink "
                      f"pressed no key for: {what}. Nothing of this step was changed. Run the job again to ask once "
                      "more; parts that need no keys work without asking.") from None
    _input["ok"] = True


_WINDOWS = {0: "mixer", 1: "channel rack", 2: "playlist", 3: "piano roll", 4: "browser"}


def focus_for_keys(fl, window: int, check=None, what: str = "its keys", strict: bool = False) -> bool:
    """Give FL window `window` (0 mixer, 1 channel rack, 2 playlist, 3 piano roll, 4 browser) the keyboard before
    FLLink presses keys there: ask FL (showWindow + setFocused) a few times; if FL still focuses another window, FLLink
    Tap asks the user for one click into that window and waits. check(): the caller's own test, else ui.getFocused.
    strict=False: only when FL names FLLink Tap's window as the focused one does FLLink ask the user; any other state
    is left to the caller's own checks (the browser and channel rack worked live without this). No plug-in window is
    closed: FL's focused-window title can be stale (TR), so hiding "the focused plug-in" could hit the user's.
    Returns True if the user was asked (a click into the playlist also clears its time selection), and prints which
    way it went into the job's answer."""
    b = fl.bridge
    name = _WINDOWS.get(window, f"window {window}")

    def ok() -> bool:
        try:
            return bool(check() if check else b.call("ui.getFocused", window))
        except Exception:                        # a check that fails now may pass in a moment
            return False

    def ask_fl(tries: int) -> bool:
        for _ in range(tries):
            if ok():
                return True
            b.batch([("ui.showWindow", [window]), ("ui.setFocused", [window])])
            time.sleep(0.1)
        return ok()

    if ask_fl(5):
        return False
    try:
        tap_has_it = (b.call("ui.getFocusedFormCaption") or "").lower().startswith("fllink tap")
    except Exception:
        tap_has_it = False
    if not tap_has_it and not strict:
        return False
    try:
        open_window(fl)                          # the card must be visible
    except Exception:  # noqa: S110
        pass
    print(f"FLLink: FL did not give the {name} the keyboard; FLLink Tap asked the user for one click into it.")
    ask_until(fl, f"Click once into FL's {name} (an empty spot), then keep your hands off: FLLink presses {what} "
                  f"there and FL must have the keyboard.", lambda: ask_fl(1), fl.ask_timeout,
              what=f"a click into the {name}")
    return True


def check_input(what: str) -> None:
    """The last guard before a key press: allowed in this job? Asking happens in busy(keys=True)."""
    if ASK_INPUT and not _input["ok"]:
        from .bridge import FLError
        raise FLError(f"FLLink pressed no key for {what}: the user has not allowed mouse and keyboard for this job "
                      "(FLLink asks in FLLink Tap inside fl.busy(..., keys=True)).")


def confirmed() -> bool:
    """Did the user click the button of the blue card that shows now? tap/confirm.txt holds the card's start."""
    if not _busy:
        return False
    try:
        return abs(float((folder() / "confirm.txt").read_text(encoding="utf-8")) - _busy["since"]) < 0.05
    except (OSError, ValueError):
        return False


def _sleep(seconds: float) -> None:
    """time.sleep in short steps: on Windows a stop from another thread (_thread.interrupt_main) only takes effect
    between steps, not inside one long sleep (TR: 21 s until a recording stopped)."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        time.sleep(min(0.1, left))


def ask_until(fl, steps: str, done, timeout: float = 300, every: float = 0.5, what: str = "this step",
              confirm: str | None = None):
    """The general way for a step FLLink cannot do itself (Tim: never the LLM's job): FLLink Tap shows the user
    `steps` on a blue card, FLLink checks done() every `every` seconds and goes on by itself as soon as it returns
    something true, which is returned. After `timeout` seconds without it: FLError saying FLLink asked.
    confirm="Done": for a step FLLink cannot see (a choice inside a plug-in window) the card gets a button, and a
    click counts as done (returns True); the caller then checks the result itself."""
    from .bridge import FLError
    end = time.monotonic() + timeout
    with busy(fl, steps, timeout, ask=True, confirm=confirm):
        while True:
            if confirm and confirmed():
                return True
            try:
                got = done()
            except Exception:                    # a check that fails now may pass in a moment
                got = None
            if got:
                return got
            if time.monotonic() >= end:
                break
            time.sleep(every)
    raise FLError(f"FLLink Tap asked the user for {timeout:g} s to do {what} ({steps}), and it did not happen. "
                  "Nothing else was changed; run the step again to ask once more.")


def report(clip, where: str) -> None:
    """Show a recording in the plug-in's window: range, length, file, loudness and true peak."""
    s = clip.stats
    status(last={"where": where, "seconds": round(clip.seconds, 1), "file": Path(clip.path).name,
                 "lufs": s.get("lufs"), "true_peak_db": s.get("true_peak_db")})


# ---- build and install ----

def vst3_dir() -> Path:
    if os.environ.get("FLLINK_VST3_DIR"):
        return Path(os.environ["FLLINK_VST3_DIR"]).expanduser()
    return platform.vst3_dir()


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
    if not platform.ninja_finds_compiler():
        ninja = None                                # Windows outside a VS developer shell
    gen = ["-G", "Ninja", f"-DCMAKE_MAKE_PROGRAM={ninja}"] if ninja else []
    subprocess.run([cmake, "-S", str(ROOT / "plugin"), "-B", str(out), *gen, "-DCMAKE_BUILD_TYPE=Release"], check=True)
    subprocess.run([cmake, "--build", str(out), "--config", "Release", "--target", "FLLinkTap"], check=True)
    if platform.TAP_LOADER:                         # Windows: the loader for the system VST3 folder, too
        subprocess.run([cmake, "--build", str(out), "--config", "Release", "--target", "FLLinkTapLoader"], check=True)
    found = _built()
    if found is None:
        raise RuntimeError("Build finished, but FLLinkTap.vst3 was not found.")
    return found


LOADER_VERSION = "1"            # plugin/CMakeLists.txt writes it into the loader bundle; raise both together
KEEP_BUILDS = 3                 # FLLink Tap builds kept in ~/FLLink/tap/core: the new one and two to fall back to


def _built(loader: bool = False) -> Path | None:
    """The FLLinkTap.vst3 bundle (a folder) in build/plugin: FLLink Tap, or with loader=True the Windows loader."""
    out = ROOT / "build" / "plugin"
    if not out.is_dir():
        return None
    for p in out.rglob("FLLinkTap.vst3"):
        if p.is_dir() and ("loader" in p.relative_to(out).parts[:-1]) == loader:
            return p
    return None


def install(bundle: Path | None = None, loader: Path | None = None) -> Path:
    """Install FLLink Tap. Where FL's VST3 folder is the user's own (macOS) the bundle goes there. On Windows FL
    finds VST3 only in the system folder, which needs admin rights (Tim: no admin prompt per update). There a small
    loader goes into the system folder ONCE (one admin prompt, again only if the loader itself changes), and FLLink
    Tap itself into ~/FLLink/tap/core/<build>, which the loader loads when FL starts (plugin/loader/tap_loader.cpp).
    Returns the folder FL reads the plug-in from."""
    bundle = bundle or _built() or build()
    if not platform.TAP_LOADER or os.environ.get("FLLINK_VST3_DIR"):
        return _copy_bundle(Path(bundle), vst3_dir() / "FLLinkTap.vst3")
    install_core(Path(bundle))
    target = vst3_dir() / "FLLinkTap.vst3"
    if loader_version(target) != LOADER_VERSION:
        packaged = Path(bundle).parent / "loader" / "FLLinkTap.vst3"     # the release zip: loader/FLLinkTap.vst3
        loader = loader or (packaged if packaged.is_dir() else None) or _built(loader=True) or packaged
        if not (Path(loader) / "Contents").is_dir():
            raise RuntimeError(f"The FLLink Tap loader is missing at {loader}: rebuild with `fllink install-plugin "
                               "--rebuild` (it is built together with FLLink Tap on Windows).")
        _copy_bundle(Path(loader), target)                     # the only step with an admin prompt, once
    return target


def loader_version(target: Path) -> str:
    """The loader version in the system folder, "" if a full FLLink Tap (before 0.7.0) or nothing is there."""
    try:
        return (target / "Contents" / "Resources" / "fllink-loader.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _copy_bundle(bundle: Path, target: Path) -> Path:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(bundle, target, symlinks=True)
    except PermissionError:
        if not platform.copy_as_admin(Path(bundle), target):       # Windows: the system VST3 folder, UAC prompt
            raise
    return target


def core_dir() -> Path:
    return folder() / "core"


def _fingerprint(bundle: Path) -> str:
    """The build's name in core/: the version and a hash of the binary, letters and digits only (the loader
    refuses anything that could leave the folder)."""
    import hashlib
    from . import __version__
    h = hashlib.sha256()
    for f in sorted(p for p in bundle.rglob("*") if p.is_file()):
        h.update(f.relative_to(bundle).as_posix().encode())
        h.update(f.read_bytes())
    return f"v{__version__.replace('.', '_')}-{h.hexdigest()[:12]}"


def install_core(bundle: Path) -> dict:
    """Put a FLLink Tap build into ~/FLLink/tap/core/<name> and first in order.txt; no admin rights. A build FL
    has loaded is never overwritten (Windows locks it): every build gets its own folder. The loader takes the
    first build in order.txt that loads, so a broken one falls back to the one before. Old builds beyond
    KEEP_BUILDS are removed unless FL has one loaded. {"name", "new", "order"}."""
    core = core_dir()
    name = _fingerprint(bundle)
    dest = core / name / "FLLinkTap.vst3"
    new = not dest.is_dir()
    if new:
        tmp = core / f"{name}-incoming"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(bundle, tmp / "FLLinkTap.vst3", symlinks=True)
        os.replace(tmp, core / name)                              # whole or not at all
    order = [name] + [n for n in _order(core) if n != name]
    keep, drop = order[:KEEP_BUILDS], order[KEEP_BUILDS:]
    loaded = _loaded(core)
    for n in drop:
        if n in loaded:
            keep.append(n)
        else:
            shutil.rmtree(core / n, ignore_errors=True)
    tmp = core / "order.txt.tmp"
    tmp.write_text("".join(f"{n}\r\n" for n in keep), encoding="ascii")
    os.replace(tmp, core / "order.txt")
    return {"name": name, "new": new, "order": keep}


def _order(core: Path) -> list[str]:
    try:
        return [n.strip() for n in (core / "order.txt").read_text(encoding="ascii").splitlines() if n.strip()]
    except (OSError, UnicodeError):
        return []


def _loaded(core: Path, days: float = 7) -> set[str]:
    """Builds an FL process has loaded (the loader writes loaded-<pid>.txt); notes older than `days` are dropped."""
    names = set()
    for note in core.glob("loaded-*.txt"):
        try:
            if time.time() - note.stat().st_mtime > days * 86400:
                note.unlink()
                continue
            names.add(note.read_text(encoding="ascii").strip())
        except (OSError, UnicodeError):
            continue
    return names


def update_core() -> dict | None:
    """At the start of the connector: where the loader is installed and a newer FLLink Tap was built in this
    checkout, install it into ~/FLLink/tap/core, without admin rights; FL uses it from its next start (Tim: an update
    is part of the start). None when there is nothing to do."""
    if not platform.TAP_LOADER or os.environ.get("FLLINK_VST3_DIR"):
        return None
    if loader_version(vst3_dir() / "FLLinkTap.vst3") != LOADER_VERSION:
        return None                                               # `fllink install-plugin` installs the loader once
    bundle = _built()
    if bundle is None:
        return None
    if _order(core_dir())[:1] == [_fingerprint(bundle)]:
        return None
    return install_core(bundle)


# ---- start check ----

def _where(track: int) -> str:
    return "Master" if track == 0 else f"Insert {track}"


def ensure(fl, track: int = 0, info: dict | None = None, slots: list | None = None) -> dict:
    """See _ensure. Also tells the plug-in's window whether the tap sits where it must."""
    r = _ensure(fl, track, info, slots)
    status(slot={"ok": r["ok"], "visual": r["visual"], "where": _where(track), "action": r["action"]})
    return r


def _ensure(fl, track: int = 0, info: dict | None = None, slots: list | None = None) -> dict:
    """FLLink Tap must sit in the LAST effect slot of a mixer track (slot 10 in FL 26.1), so it hears every effect
    and an effect added later cannot land behind it. Anything else is refused: never measure before an effect.
    It never moves or removes the user's plug-ins. info and slots (link.info, link.slots of this track) save a call.

    With ilmcp (FL builds that offer it to scripts) the tap is placed into the free last slot. Without it (FL 26.1.7)
    FL loads into the FIRST free slot, so FLLink only loads the tap when that IS the last slot; otherwise the user
    drags FLLink Tap into the last slot once and it stays there.
    Returns {"ok", "slot" (0-based or None), "visual" (1-based), "action", "after", "note"}."""
    b = fl.bridge
    i = info or fl.info()
    count = i.get("slots") or 10
    last = count - 1
    rack = {s["slot"]: s["plugin"] for s in (slots if slots is not None else b.call("link.slots", track))}
    taps = sorted(s for s, name in rack.items() if name in TAPS)
    where = _where(track)
    howto = (f"Load {NAME} into the last slot ({last + 1}) of {where} by hand (FL: click the slot, choose {NAME}) "
             "or drag it there; it stays. FLLink does not move plug-ins, because that would lose their settings.")

    def result(slot, action, note):
        after = [rack[s] for s in sorted(rack) if slot is not None and s > slot and rack[s] not in TAPS]
        return {"ok": slot == last, "slot": slot, "visual": None if slot is None else slot + 1, "action": action,
                "after": after, "note": note}

    def wait(slot):
        for _ in range(40):                       # large plug-ins take a moment to appear
            now = {s["slot"]: s["plugin"] for s in b.call("link.slots", track)}
            if now.get(slot) in TAPS:
                rack.clear(); rack.update(now)
                return True
            time.sleep(0.25)
        return False

    if last in taps:
        return result(last, "ok", f"{rack[last]} sits in the last slot ({last + 1}) of {where}.")
    if last in rack:
        wrong = f" {NAME} in slot {taps[-1] + 1} is not used." if taps else ""
        return result(taps[-1] if taps else None, "blocked",
                      f"The last slot ({last + 1}) of {where} holds {rack[last]}, so {NAME} cannot go there.{wrong} "
                      f"Free the last slot, then {howto[0].lower() + howto[1:]}")
    free = [s for s in range(count) if s not in rack]
    if i.get("place"):
        b.call("link.place", NAME, track, last, timeout=60)
        if not wait(last):
            return result(None, "failed", f"FL did not load {NAME}. Run `fllink install-plugin`, then in FL "
                                          "Options > Manage plugins > Find plugins.")
        for old in taps:                           # an older tap further up the chain: ours, no settings
            b.call("link.clear", track, old, rack[old])
            rack.pop(old, None)
        moved = f", old tap in slot {', '.join(str(t + 1) for t in taps)} removed" if taps else ""
        return result(last, "placed", f"{NAME} placed into the last slot ({last + 1}) of {where}{moved}.")
    if free == [last]:                             # FL's first free slot is the last one
        found = fl.track(track).add(NAME).slot
        rack[found] = NAME
        if found == last:
            return result(last, "added", f"{NAME} loaded into the last slot ({last + 1}) of {where}.")
        return result(found, "failed", f"FL put {NAME} into slot {found + 1}, not the last one. {howto}")
    wrong = f"{NAME} sits in slot {taps[-1] + 1} of {where}, not in the last slot. " if taps else \
            f"{where} has no {NAME} in its last slot ({last + 1}). "
    return result(taps[-1] if taps else None, "missing", wrong + "This FL loads plug-ins only into the first free "
                  f"slot, so FLLink cannot put it there itself. {howto}")


# ---- recording ----

class Interrupted(RuntimeError):
    """The playback was paused, stopped or moved while FLLink Tap recorded (Tim: he and the model pressed Play at
    the same time). The take is unusable; the caller records again."""


class PluginTap:
    """The recorder for FL.listen: record(seconds, start) returns the audio of FLLink Tap's take.
    aligned=True tells the caller that the audio already starts at the song position."""
    aligned = True

    def __init__(self, fl):
        self.fl = fl
        fl.bridge.on_answer = status
        self.tail = 0.0                            # seconds of the next recordings that lie after the song's end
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
            for ext in PARTS:
                (d / f"take{take}-track{t}{ext}").unlink(missing_ok=True)
        b.batch([op for t, s in slots.items() for op in (
            ("plugins.setParamValue", [take / 9999, TAKE, t, s, 0, False]),
            ("plugins.setParamValue", [t / 999, TRACK, t, s, 0, False]))])
        b.batch([("plugins.setParamValue", [1.0, RECORD, t, s, 0, False]) for t, s in slots.items()])
        session = self.fl.info().get("session")
        try:
            start()
            _sleep(seconds)
        finally:
            self._disarm(slots, session)
        return {t: self._read(d / f"take{take}-track{t}", seconds, tail=self.tail)[:, :2] for t in slots}

    def _disarm(self, slots: dict[int, int], session) -> None:
        """Stop the taps, but only if FL still has the same project and the taps where they were: after a project
        was opened during the recording, these slots belong to another project and must not be touched."""
        b = self.fl.bridge
        try:
            now = b.batch([("link.info", [])] + [("link.slots", [t]) for t in slots])
        except Exception as e:
            raise RuntimeError(f"FL did not answer at the end of the recording ({e}). Recording discarded.") from None
        moved = [t for t, rack in zip(slots, now[1:])
                 if not any(r["slot"] == slots[t] and r["plugin"] in TAPS for r in rack)]
        if now[0].get("session") != session or moved:
            raise RuntimeError("FL's project or FLLink Tap changed during the recording (a project was opened or the "
                               "plug-in moved). Recording discarded; nothing was sent to the slots of the new project. "
                               "Scan again (fl.scan()) before the next step.")
        b.batch([("plugins.setParamValue", [0.0, RECORD, t, s, 0, False]) for t, s in slots.items()])

    def record_stems(self, seconds: float, start) -> dict[int, np.ndarray]:
        """FLLink Stems in the master's last slot: {0: master, 1..16: its aux inputs} from ONE playback.
        Aux input n carries whatever FL's wrapper maps to it (Processing > Auto map inputs: the n-th lowest
        mixer track routed or sidechained into the master)."""
        b = self.fl.bridge
        slot = self.slots([0])[0]
        if b.call("link.slots", 0)[-1]["plugin"] != STEMS:
            raise RuntimeError(f"The master's last slot holds {NAME}, not {STEMS}. Replace it with {STEMS} for "
                               "stems in one playback.")
        take = random.randint(1, 9999)
        d = folder()
        d.mkdir(parents=True, exist_ok=True)
        b.batch([("plugins.setParamValue", [take / 9999, TAKE, 0, slot, 0, False]),
                 ("plugins.setParamValue", [0.0, TRACK, 0, slot, 0, False])])
        b.call("plugins.setParamValue", 1.0, RECORD, 0, slot, 0, False)
        session = self.fl.info().get("session")
        try:
            start()
            _sleep(seconds)
        finally:
            self._disarm({0: slot}, session)
        x = self._read(d / f"take{take}-track0", seconds, tail=self.tail)
        return {n: x[:, 2 * n: 2 * n + 2] for n in range(x.shape[1] // 2)}

    @staticmethod
    def _read(base: Path, seconds: float, timeout: float = 10.0, tail: float = 0.0) -> np.ndarray:
        meta, deadline = {}, time.monotonic() + timeout
        while not meta.get("done"):
            if time.monotonic() > deadline:
                raise RuntimeError(f"{NAME} did not finish writing {base.name}. Is the plug-in active (not bypassed)?")
            try:
                meta = json.loads(base.with_suffix(".json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            time.sleep(0.02)
        if meta.get("overflow"):
            raise RuntimeError(f"{NAME}: buffer overflow, the disk was too slow. Please try again.")
        channels = int(meta.get("channels", 2))
        x = np.fromfile(base.with_suffix(".f32"), dtype="<f4").reshape(-1, channels).astype(np.float64)
        idx = np.fromfile(base.with_suffix(".idx"), dtype=[("time", "<i8"), ("frames", "<i4"), ("flags", "<i4")])
        rate = int(meta["rate"])
        offsets = np.concatenate([[0], np.cumsum(idx["frames"])])[:-1]
        playing = np.flatnonzero(idx["flags"] & 1)
        first = int(offsets[playing[0]]) if len(playing) else 0     # FL starts playing a few blocks after arming
        x = x[first:]
        try:
            if len(playing):
                PluginTap._check_playback(idx[playing[0]:], rate, int((seconds - tail - 0.5) * rate))
                if tail:                                    # FL jumped back to bar 1: that is not the tail any more
                    x = x[:PluginTap._until_jump(idx[playing[0]:], rate, int((seconds - tail - 0.5) * rate))]
        finally:
            for ext in PARTS:
                base.with_suffix(ext).unlink(missing_ok=True)
        if rate != audio.RATE:
            import math
            g = math.gcd(audio.RATE, rate)
            x = resample_poly(x, audio.RATE // g, rate // g, axis=0)
        return x[: int(seconds * audio.RATE)]

    @staticmethod
    def _until_jump(idx, rate: int, start: int) -> int:
        """Frames until FL plays from another song position, looked for after `start` frames. A stopped transport is
        fine: effects ring out then."""
        done, end = 0, None
        for t, frames, flags in zip(idx["time"].tolist(), idx["frames"].tolist(), idx["flags"].tolist()):
            if flags & 1 and t >= 0:
                if end is not None and done > start and abs(t - end) > rate // 1000:
                    return done
                end = t + frames
            done += frames
        return done

    @staticmethod
    def _check_playback(idx, rate: int, need: int) -> None:
        """Raise Interrupted unless FL played without a break for the first `need` samples: every block flagged
        playing and each block's song position following on the previous one (1 ms tolerance). The last half second
        (the tail after the range, where FL may stop at the song's end) is not checked."""
        done, end = 0, None
        for t, frames, flags in zip(idx["time"].tolist(), idx["frames"].tolist(), idx["flags"].tolist()):
            if done >= need:
                return
            if not flags & 1:
                raise Interrupted(f"FL paused or stopped the playback {done / rate:.1f} s into the recording "
                                  "(Play or Stop was pressed in FL)")
            if end is not None and t >= 0 and end >= 0 and abs(t - end) > rate // 1000:
                raise Interrupted(f"FL's song position jumped by {(t - end) / rate:+.1f} s, "
                                  f"{done / rate:.1f} s into the recording (the position was moved or Play pressed)")
            end = t + frames if t >= 0 else -1
            done += frames
