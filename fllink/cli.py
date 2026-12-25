from __future__ import annotations

import argparse
import os
import re
import json
import sys
from pathlib import Path

from . import audio, paths, plugindb, score
from .fx import specs as fx_specs
from .sdk import FL


def install() -> Path:
    """Put both FL scripts in place. If macOS keeps this program out of Documents, they go to
    ~/FLLink/install with the same folder layout, to be copied by hand."""
    base = paths.exchange_dir().as_posix()
    files = []
    for name, target in (("FLLinkNotes.pyscript", paths.piano_roll_dir()), ("device_FLLink.py", paths.script_dir())):
        source = (Path(__file__).parent / "fl_script" / name).read_text(encoding="utf-8")
        files.append((target, name, source.replace("@@BASE@@", base).replace("@@OWN@@", target.as_posix())))
    try:
        if not paths.user_data().is_dir():
            raise SystemExit(f"FL's data folder is missing: {paths.user_data()}. Start FL once or set FLLINK_USER_DATA.")
        for target, name, text in files:
            target.mkdir(parents=True, exist_ok=True)
            (target / name).write_text(text, encoding="utf-8")
        return paths.script_dir() / "device_FLLink.py"
    except PermissionError:
        stage = paths.session_dir() / "install"
        for target, name, text in files:
            rel = target.relative_to(paths.user_data() / "FL Studio" / "Settings")
            (stage / rel).mkdir(parents=True, exist_ok=True)
            (stage / rel / name).write_text(text, encoding="utf-8")
        print(f"No access to {paths.user_data()}. Copy the contents of {stage} to "
              f"{paths.user_data() / 'FL Studio' / 'Settings'} (Finder: merge the folders).")
        return stage / "Hardware" / "FLLink" / "device_FLLink.py"


def _free_tracks(fl: FL, first: int | None) -> list[int]:
    """Mixer tracks FLLink may fill: they exist in this project (TR: a new FL 2026 project has 18 inserts, so track
    20 does not), hold nothing and keep their default name. first: start there; it must exist."""
    rows = fl._all_tracks()
    if first is not None and not 0 < first < len(rows):
        raise SystemExit(f"Mixer track {first} does not exist in this project: it has inserts 1 to {len(rows) - 1}.")
    used = {r["index"] for r in fl.scan()}
    free = [r["index"] for r in rows if r["index"] > 0 and r["index"] not in used and (first is None or r["index"] >= first)
            and re.fullmatch(r"Insert \d+", r["name"] or "")]
    if not free:
        raise SystemExit("No free mixer track (no channel, effect, route or own name) in this project.")
    return free


def learn(fl: FL, first_track: int | None = None, only: list[str] | None = None) -> Path:
    """Load every effect once and write down what its parameters are called and show. first_track None: the first
    free mixer tracks of the open project, 8 effects each. only=["Pitcher", "Gross Beat"] learns these plug-ins
    instead (for new plug-in classes)."""
    free = _free_tracks(fl, first_track)
    report, n = {"fl": fl.info()}, 0
    specs = {**fx_specs.SPECS, "parametric_eq": fx_specs.Spec("Fruity Parametric EQ 2", {
        k: fx_specs.Control((f"Band 1 {k}",)) for k in ("freq", "level", "width", "type", "order")})}
    if only:
        specs = {name: fx_specs.Spec(name) for name in only}
    for kind, spec in specs.items():
        try:
            if n // 8 >= len(free):
                raise RuntimeError(f"no free mixer track left for it ({len(free)} free tracks hold 8 effects each)")
            fx = fl.track(free[n // 8]).add(spec.plugin)
        except Exception as e:
            print(f"MISSING {kind}: {e}")
            report[kind] = {"plugin": spec.plugin, "error": str(e)}
            continue
        n += 1
        names = fx.names()
        found = {k: fx_specs.match(c, names) for k, c in spec.controls.items()}
        values = {}
        for i, name in fx._names[: 400 if only else 120]:
            start = fx._raw(i)
            values[name] = [fx._write(i, v)["display"] for v in (0, .25, .5, .75, 1)]
            fx._write(i, start)
        fx.bypass()
        missing = [k for k, v in found.items() if v is None]
        print(f"{'OK     ' if not missing else 'GAP    '} {kind}: {len(names)} parameters" + (f", not matched: {missing}" if missing else ""))
        report[kind] = {"plugin": spec.plugin, "found": found, "values": values}
    path = paths.session_dir() / ("plugins-learned.json" if only else "effects.json")
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return path


def _fail(text: str):
    raise RuntimeError(text)


def doctor(fl: FL) -> None:
    def step(name, fn):
        try:
            print(f"OK      {name}: {fn()}")
            return True
        except Exception as e:
            print(f"ERROR   {name}: {e}")
            return False

    step("Effects in the plug-in database", lambda: len(plugindb.effects()))
    have = {n.lower() for n in plugindb.effects()}
    missing = [s.plugin for s in fx_specs.SPECS.values() if s.plugin.lower() not in have]
    print(f"{'MISSING' if missing else 'OK     '} FL effects for the commands: {missing or 'all there'}")
    if step("Connection to FL", lambda: {k: fl.info()[k] for k in ("api", "tempo", "song_bars")}):
        step("Read the mixer", lambda: [t["name"] for t in fl.scan()])
        step("FLLink Tap on the master", lambda: (lambda r: r["note"] if r["ok"] else _fail(r["note"]))(fl.ensure_tap(wait=False)))
        step("Record 2 bars", lambda: fl.listen(bars=(1, 3), hear=False).stats)


def _utf8_output() -> None:
    """Windows consoles default to cp1252: printing a Cyrillic file name or an emoji then raised UnicodeEncodeError
    AFTER the script had run, which hid the real answer and invited running the script again. Write UTF-8 and replace
    what the console cannot show instead of failing."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):     # not a text stream we can change (tests, pipes replaced)
            pass


def main(argv: list[str] | None = None) -> None:
    from . import __version__
    _utf8_output()
    p = argparse.ArgumentParser(prog="fllink")
    p.add_argument("--version", action="version", version=f"fllink {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("install", help="FL-Skript einrichten")
    sub.add_parser("mcp", help="optional MCP server (stdio) for apps without a shell; prefer `fllink exec`")
    s = sub.add_parser("install-plugin", help="build and install the plug-in FLLink Tap")
    s.add_argument("--rebuild", action="store_true")
    s.add_argument("--bundle", help="install a built FLLinkTap.vst3, e.g. from the release package")
    sub.add_parser("doctor", help="check the connection, plug-ins and recording")
    s = sub.add_parser("log", help="show the change log of the open project")
    s.add_argument("--json", action="store_true", help="raw, one line per step")
    s = sub.add_parser("check", help="start check: put FLLink Tap into the master's last slot")
    s.add_argument("track", nargs="?", default="0")
    s = sub.add_parser("tap-window", help="FLLink Tap's window: open it now, or switch opening it on job start")
    s.add_argument("auto", nargs="?", choices=["on", "off"], help="open the window when a job starts (default on)")
    sub.add_parser("scan", help="Mixer anzeigen")
    sub.add_parser("api", help="list every function FL's script modules offer in this FL version (writes ~/FLLink/fl_api.json)")
    s = sub.add_parser("learn", help="load every effect once and note its parameters (in an empty project only)")
    s.add_argument("--track", type=int, default=None, help="first mixer track to use (default: the first free one)")
    s.add_argument("--plugin", action="append", help="learn only this plug-in (repeatable), e.g. --plugin Pitcher")
    s.add_argument("--yes", action="store_true", help="an empty project is open: skip the question (no terminal)")
    s = sub.add_parser("plugins", help="search effects"); s.add_argument("search", nargs="?", default="")
    s = sub.add_parser("listen", help="record and measure")
    s.add_argument("bars", nargs="?", default="full", help="e.g. 17-25, else the whole song"); s.add_argument("--solo")
    s = sub.add_parser("export", help="write the mix to a file; without a path an MP3 for a model in ~/FLLink/exports")
    s.add_argument("path", nargs="?", help="mix.wav, .flac, .aiff, .mp3 or .ogg"); s.add_argument("--bars", default="full", help="e.g. 17-25")
    s.add_argument("--live", action="store_true", help="record in real time, never ask for FL's export")
    s = sub.add_parser("multitrack", help="record and compare the master and single tracks")
    s.add_argument("bars", help="e.g. 17-25"); s.add_argument("--folder", help="folder with FL's split mixer tracks export")
    s = sub.add_parser("dynamics", help="how much an effect (default: Maximus) reduces per band over time, as CSV, SVG, JSON")
    s.add_argument("track", nargs="?", default="0"); s.add_argument("bars", nargs="?", default="full", help="e.g. 17-25")
    s.add_argument("--slot", type=int, help="slot of the effect, from 0; default: the track's Maximus")
    s.add_argument("--bands", help="crossovers in Hz, e.g. 120,5000"); s.add_argument("--out", help="file name of the timeline")
    s.add_argument("--compression", action="store_true", help="Maximus: compare with COMP OFF instead of mix 0")
    s = sub.add_parser("reference", help="compare the master with a finished song at equal loudness")
    s.add_argument("song", help="WAV, FLAC, AIFF, OGG or MP3"); s.add_argument("bars", nargs="?", default="full", help="e.g. 17-25")
    s.add_argument("--at", help="passage of the song in seconds, e.g. 60-75, or full; default: the loudest, or all of it")
    s.add_argument("--mix", help="compare this audio file instead of recording; works without FL")
    s = sub.add_parser("notes", help="show the notes of a range")
    s.add_argument("bars", nargs="?", default="full"); s.add_argument("--file", help=".flp or .mid; else the open project")
    s = sub.add_parser("run", help="run a Python file with `fl`"); s.add_argument("file")
    s = sub.add_parser("restore", help="load a snapshot"); s.add_argument("name", nargs="?", default="start")
    s = sub.add_parser("exec", help="run a whole Python script against FL in one go (stdin or file), print results")
    s.add_argument("file", nargs="?", default="-"); s.add_argument("-m", "--purpose", default="", help="for the change log")
    s.add_argument("--project", default="", help="the project the script is for, e.g. Song.flp; else its '# project:' line")
    s = sub.add_parser("connect", help="start the connector after FL: runs scripts sent by sandboxed apps (ChatGPT, Codex); keep it open")
    s.add_argument("--with-tap", action="store_true", help="end when no FLLink Tap runs any more (how FLLink Tap starts it)")
    s = sub.add_parser("docs", help="print the API guide for models; --write DIR puts it into DIR/AGENTS.md")
    s.add_argument("--write", metavar="DIR")
    a = p.parse_args(argv)
    if a.cmd == "install":
        from .connector import launcher, write_shims
        write_shims()                                   # exec.sh / exec.cmd exist before the first `fllink connect`
        print(f"Start the connector: {launcher()} (or the button in FLLink Tap)")
        print(f"Installed: {install()}\nNow in FL: Options > MIDI settings > enable the input 'FLLink', "
              "choose controller type 'FLLink'. Then: fllink doctor")
        return
    if a.cmd == "mcp":
        from .mcp_server import main as serve
        serve()
        return
    if a.cmd == "install-plugin":
        from . import tap
        target = tap.install(tap.build() if a.rebuild else Path(a.bundle) if a.bundle else None)
        print(f"Installed: {target}")
        print("Now in FL: Options > Manage plugins > Find plugins; then 'FLLink Tap' is available as an effect.")
        return
    if a.cmd == "tap-window" and a.auto == "off":          # only a setting: works without FL
        from . import tap
        print(tap.set_open_on_job(False))
        return
    if a.cmd == "connect":
        from .connector import serve
        serve(with_tap=a.with_tap)
        return
    if a.cmd == "docs":
        from .guide import INSTRUCTIONS
        if a.write:
            path = Path(a.write).expanduser() / "AGENTS.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# FLLink\n\n```\n" + INSTRUCTIONS + "\n```\n", encoding="utf-8")
            from .connector import add_workspace
            print(path)
            print(f"Mailbox for sandboxed agents working here: {add_workspace(path.parent)} "
                  "(served by `fllink connect`, restart it once)")
        else:
            print(INSTRUCTIONS)
        return
    if a.cmd == "exec":
        _exec(a)
        return
    if a.cmd == "reference" and a.mix:                     # two files: works without FL
        from .skills.reference import compare_files
        print(json.dumps(compare_files(a.mix, a.song, _at(a.at)), indent=1, ensure_ascii=False))
        return
    fl = FL()
    if a.cmd == "log":
        _command(fl, a)
        return
    with fl.changes.action("cli", "fllink " + " ".join(argv if argv is not None else sys.argv[1:]),
                           Path(a.file).read_text(encoding="utf-8") if a.cmd == "run" else None):
        _command(fl, a)


def _at(text: str | None):
    return text if text in (None, "full") else tuple(float(x) for x in text.split("-"))


def _command(fl: FL, a) -> None:
    if a.cmd == "log":
        print(f"Log: {fl.changes.path()}")
        for e in fl.changes.entries():
            if a.json:
                print(json.dumps(e, ensure_ascii=False))
                continue
            print(f"{e['time']}  {e['source']:<6} {e['what'] or '-'}  ({len(e['changes'])} changes, "
                  f"Mixer {e['mixer_tracks'] or '-'})")
            for name, args in e["changes"][:12]:
                print(f"      {name}{tuple(args)}")
            if len(e["changes"]) > 12:
                print(f"      ... {len(e['changes']) - 12} more")
    elif a.cmd == "notes":
        bars = "full" if a.bars == "full" else tuple(float(x) for x in a.bars.split("-"))
        print(score.load(a.file, bars) if a.file else fl.notes(bars))
    elif a.cmd == "doctor":
        doctor(fl)
    elif a.cmd == "check":
        r = fl.ensure_tap(int(a.track) if a.track.isdigit() else a.track, wait=False)
        print(("OK      " if r["ok"] else "WARNING ") + r["note"])
    elif a.cmd == "api":
        found = fl.bridge.call("link.api", timeout=30)
        path = paths.session_dir() / "fl_api.json"
        path.write_text(json.dumps({"fl": fl.info().get("api"), "modules": found}, indent=1), encoding="utf-8")
        for name, names in found.items():
            print(f"{name:<16} {len(names) if isinstance(names, list) else names}")
        print(f"Written: {path}")
    elif a.cmd == "tap-window":
        print(fl.tap_window(True if a.auto == "on" else None))
    elif a.cmd == "scan":
        for t in fl.scan():
            vol = f"{t['volume_db']:.1f}" if t['volume_db'] is not None else "?"
            print(f"{t['index']:>3} {t['name']:<24} {vol:>7} dB  {[f['plugin'] for f in t['fx']]}")
    elif a.cmd == "learn":
        what = f"{len(a.plugin)} plug-in(s)" if a.plugin else "14 effects"
        if a.yes:
            ok = True                                    # the user confirmed on the command line; the check stays
        else:
            try:
                ok = input(f"This loads {what}, which scripts cannot remove again. Is an empty project open? [y/n] "
                           ).lower() in ("y", "yes", "j", "ja")
            except EOFError:                            # no terminal (a sandbox, a pipe): never load unasked
                raise SystemExit(f"fllink learn loads {what} into the open project and asks first. Without a "
                                 "terminal, confirm with --yes that an empty project is open.") from None
        if ok:
            busy = [t["name"] for t in fl.scan() if t["index"] != 0 and t["fx"]]
            if busy:
                raise SystemExit(f"Not an empty project: mixer tracks {busy[:8]} hold effects. "
                                 "Open an empty project for fllink learn.")
            print(f"Report: {learn(fl, a.track, a.plugin)}")
    elif a.cmd == "plugins":
        print("\n".join(fl.plugins(a.search)))
    elif a.cmd == "listen":
        bars = "full" if a.bars == "full" else tuple(float(x) for x in a.bars.split("-"))
        c = fl.listen(bars, solo=a.solo)
        print(c.path, json.dumps(c.stats, indent=2, ensure_ascii=False), sep="\n")
    elif a.cmd == "export":
        bars = "full" if a.bars == "full" else tuple(float(x) for x in a.bars.split("-"))
        print(json.dumps(fl.export(a.path, bars, offline=False if a.live else None), indent=2, ensure_ascii=False))
    elif a.cmd == "multitrack":
        bars = "full" if a.bars == "full" else tuple(float(x) for x in a.bars.split("-"))
        m = fl.multitrack(bars, folder=a.folder)
        print(json.dumps(m.summary(), indent=1, ensure_ascii=False))
    elif a.cmd == "dynamics":
        bars = "full" if a.bars == "full" else tuple(float(x) for x in a.bars.split("-"))
        bands = tuple(float(x) for x in a.bands.split(",")) if a.bands else None
        print(json.dumps(fl.dynamics(int(a.track) if a.track.isdigit() else a.track, a.slot, bars, bands, a.out,
                                     "compression" if a.compression else None),
                         indent=1, ensure_ascii=False))
    elif a.cmd == "reference":
        bars = "full" if a.bars == "full" else tuple(float(x) for x in a.bars.split("-"))
        print(json.dumps(fl.compare_reference(a.song, bars, _at(a.at), hear=False), indent=1, ensure_ascii=False))
    elif a.cmd == "run":
        from . import check
        code, env = Path(a.file).read_text(encoding="utf-8"), {"fl": fl, "measure": audio.measure, "difference": audio.difference}
        if refused := check.refusal(code, check.find(code, env)):
            raise SystemExit(refused)
        exec(compile(code, a.file, "exec"), env)
    elif a.cmd == "restore":
        print(fl.restore(a.name))


def _exec(a) -> None:
    """One script, many steps: the way a model in a desktop app or a coding agent talks to FL. When `fllink connect`
    runs (always the case inside a sandbox) the script runs there, with variables kept between scripts."""
    from . import connector
    code = sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8-sig")   # Windows editors add a BOM
    code = code.lstrip("\ufeff")
    source = os.environ.get("FLLINK_SOURCE", "exec")
    if connector.running() or connector.needed():
        text, ok = connector.submit(code, a.purpose, source, project=a.project)
    else:
        try:
            fl = FL()
        except PermissionError as e:                 # a sandbox that hides itself (Windows): FL's folder is off limits
            print(f"{e}\n{connector.NOT_RUNNING}")
            raise SystemExit(2) from None
        text, ok = connector.run(fl, {}, code, a.purpose, source, project=a.project)
    print(text)
    if not ok:
        raise SystemExit(1)                          # the calling agent sees the failure in the exit code


if __name__ == "__main__":
    main()
