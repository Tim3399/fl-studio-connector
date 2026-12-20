from __future__ import annotations

import argparse
import os
import json
import sys
from pathlib import Path

from . import audio, effects, paths, plugindb, score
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
            raise SystemExit(f"FLs Datenordner fehlt: {paths.user_data()}. FL einmal starten oder FLLINK_USER_DATA setzen.")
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
        print(f"Kein Zugriff auf {paths.user_data()}. Bitte den Inhalt von {stage} nach "
              f"{paths.user_data() / 'FL Studio' / 'Settings'} kopieren (Finder: Ordner zusammenführen).")
        return stage / "Hardware" / "FLLink" / "device_FLLink.py"


def learn(fl: FL, first_track: int, only: list[str] | None = None) -> Path:
    """Load every effect once and write down what its parameters are called and show.
    only=["Pitcher", "Gross Beat"] learns these plug-ins instead (for new plug-in classes)."""
    report, n = {"fl": fl.info()}, 0
    specs = {**effects.SPECS, "parametric_eq": effects.Spec("Fruity Parametric EQ 2", {
        k: effects.Control((f"Band 1 {k}",)) for k in ("freq", "level", "width", "type", "order")})}
    if only:
        specs = {name: effects.Spec(name) for name in only}
    for kind, spec in specs.items():
        try:
            fx = fl.track(first_track + n // 8).add(spec.plugin)
        except Exception as e:
            print(f"FEHLT   {kind}: {e}")
            report[kind] = {"plugin": spec.plugin, "error": str(e)}
            continue
        n += 1
        names = fx.names()
        found = {k: effects.match(c, names) for k, c in spec.controls.items()}
        values = {}
        for i, name in fx._names[: 400 if only else 120]:
            start = fx._read(i)["value"]
            values[name] = [fx._write(i, v)["display"] for v in (0, .25, .5, .75, 1)]
            fx._write(i, start)
        fx.bypass()
        missing = [k for k, v in found.items() if v is None]
        print(f"{'OK     ' if not missing else 'LÜCKE  '} {kind}: {len(names)} Parameter" + (f", nicht zugeordnet: {missing}" if missing else ""))
        report[kind] = {"plugin": spec.plugin, "found": found, "values": values}
    path = paths.session_dir() / ("plugins-learned.json" if only else "effekte.json")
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
            print(f"FEHLER  {name}: {e}")
            return False

    step("Effekte in der Plugin-Datenbank", lambda: len(plugindb.effects()))
    have = {n.lower() for n in plugindb.effects()}
    missing = [s.plugin for s in effects.SPECS.values() if s.plugin.lower() not in have]
    print(f"{'FEHLT ' if missing else 'OK    '}  FL-Effekte für die Befehle: {missing or 'alle da'}")
    if step("Verbindung zu FL", lambda: {k: fl.info()[k] for k in ("api", "tempo", "song_bars")}):
        step("Mixer lesen", lambda: [t["name"] for t in fl.scan()])
        step("FLLink Tap im Master", lambda: (lambda r: r["note"] if r["ok"] else _fail(r["note"]))(fl.ensure_tap()))
        step("2 Takte aufnehmen", lambda: fl.listen(bars=(1, 3), hear=False).stats)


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
    s = sub.add_parser("install-plugin", help="Plugin FLLink Tap bauen und installieren")
    s.add_argument("--rebuild", action="store_true")
    s.add_argument("--bundle", help="fertiges FLLinkTap.vst3 installieren, z. B. aus dem Release-Paket")
    sub.add_parser("doctor", help="Verbindung, Plugins und Aufnahme prüfen")
    s = sub.add_parser("log", help="Änderungslog des offenen Projekts zeigen")
    s.add_argument("--json", action="store_true", help="roh, eine Zeile pro Schritt")
    s = sub.add_parser("check", help="Startcheck: FLLink Tap in den letzten Slot des Masters setzen")
    s.add_argument("track", nargs="?", default="0")
    s = sub.add_parser("tap-window", help="FLLink Tap's window: open it now, or switch opening it on job start")
    s.add_argument("auto", nargs="?", choices=["on", "off"], help="open the window when a job starts (default on)")
    sub.add_parser("scan", help="Mixer anzeigen")
    sub.add_parser("api", help="list every function FL's script modules offer in this FL version (writes ~/FLLink/fl_api.json)")
    s = sub.add_parser("learn", help="Alle Effekte einmal laden und ihre Parameter notieren (nur in einem leeren Projekt)")
    s.add_argument("--track", type=int, default=20, help="erste freie Mixer-Spur")
    s.add_argument("--plugin", action="append", help="learn only this plug-in (repeatable), e.g. --plugin Pitcher")
    s = sub.add_parser("plugins", help="Effekte suchen"); s.add_argument("search", nargs="?", default="")
    s = sub.add_parser("listen", help="Aufnehmen und messen")
    s.add_argument("bars", nargs="?", default="full", help="z. B. 17-25, sonst ganzer Song"); s.add_argument("--solo")
    s = sub.add_parser("multitrack", help="Master und Einzelspuren aufnehmen und vergleichen")
    s.add_argument("bars", help="z. B. 17-25"); s.add_argument("--folder", help="Ordner mit FLs Split-mixer-tracks-Export")
    s = sub.add_parser("notes", help="Noten eines Bereichs zeigen")
    s.add_argument("bars", nargs="?", default="full"); s.add_argument("--file", help=".flp oder .mid; sonst das offene Projekt")
    s = sub.add_parser("run", help="Python-Datei mit `fl` ausführen"); s.add_argument("file")
    s = sub.add_parser("restore", help="Snapshot laden"); s.add_argument("name", nargs="?", default="start")
    s = sub.add_parser("exec", help="run a whole Python script against FL in one go (stdin or file), print results")
    s.add_argument("file", nargs="?", default="-"); s.add_argument("-m", "--purpose", default="", help="for the change log")
    sub.add_parser("connect", help="start the connector after FL: runs scripts sent by sandboxed apps (ChatGPT, Codex); keep it open")
    s = sub.add_parser("docs", help="print the API guide for models; --write DIR puts it into DIR/AGENTS.md")
    s.add_argument("--write", metavar="DIR")
    a = p.parse_args(argv)
    if a.cmd == "install":
        from .connector import launcher, write_shims
        write_shims()                                   # exec.sh / exec.cmd exist before the first `fllink connect`
        print(f"Connector starten: {launcher()} (oder der Knopf in FLLink Tap)")
        print(f"Installiert: {install()}\nJetzt in FL: Options > MIDI settings > Input 'FLLink' aktivieren, "
              "Controller type 'FLLink' wählen. Danach: fllink doctor")
        return
    if a.cmd == "mcp":
        from .mcp_server import main as serve
        serve()
        return
    if a.cmd == "install-plugin":
        from . import tap
        target = tap.install(tap.build() if a.rebuild else Path(a.bundle) if a.bundle else None)
        print(f"Installiert: {target}")
        print("Jetzt in FL: Options > Manage plugins > Find plugins, dann ist 'FLLink Tap' als Effekt verfügbar.")
        return
    if a.cmd == "tap-window" and a.auto == "off":          # only a setting: works without FL
        from . import tap
        print(tap.set_open_on_job(False))
        return
    if a.cmd == "connect":
        from .connector import serve
        serve()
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
    fl = FL()
    if a.cmd == "log":
        _command(fl, a)
        return
    with fl.changes.action("cli", "fllink " + " ".join(argv if argv is not None else sys.argv[1:]),
                           Path(a.file).read_text(encoding="utf-8") if a.cmd == "run" else None):
        _command(fl, a)


def _command(fl: FL, a) -> None:
    if a.cmd == "log":
        print(f"Log: {fl.changes.path()}")
        for e in fl.changes.entries():
            if a.json:
                print(json.dumps(e, ensure_ascii=False))
                continue
            print(f"{e['time']}  {e['source']:<6} {e['what'] or '-'}  ({len(e['changes'])} Änderungen, "
                  f"Mixer {e['mixer_tracks'] or '-'})")
            for name, args in e["changes"][:12]:
                print(f"      {name}{tuple(args)}")
            if len(e["changes"]) > 12:
                print(f"      ... {len(e['changes']) - 12} weitere")
    elif a.cmd == "notes":
        bars = "full" if a.bars == "full" else tuple(float(x) for x in a.bars.split("-"))
        print(score.load(a.file, bars) if a.file else fl.notes(bars))
    elif a.cmd == "doctor":
        doctor(fl)
    elif a.cmd == "check":
        r = fl.ensure_tap(int(a.track) if a.track.isdigit() else a.track)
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
        what = f"{len(a.plugin)} Plugin(s)" if a.plugin else "14 Effekte"
        if input(f"Das lädt {what}, die Skripte nicht wieder löschen können. Ist ein leeres Projekt offen? [j/n] ").lower() in ("j", "ja"):
            print(f"Bericht: {learn(fl, a.track, a.plugin)}")
    elif a.cmd == "plugins":
        print("\n".join(fl.plugins(a.search)))
    elif a.cmd == "listen":
        bars = "full" if a.bars == "full" else tuple(float(x) for x in a.bars.split("-"))
        c = fl.listen(bars, solo=a.solo)
        print(c.path, json.dumps(c.stats, indent=2, ensure_ascii=False), sep="\n")
    elif a.cmd == "multitrack":
        bars = "full" if a.bars == "full" else tuple(float(x) for x in a.bars.split("-"))
        m = fl.multitrack(bars, folder=a.folder)
        print(json.dumps(m.summary(), indent=1, ensure_ascii=False))
    elif a.cmd == "run":
        exec(compile(Path(a.file).read_text(encoding="utf-8"), a.file, "exec"),
             {"fl": fl, "measure": audio.measure, "difference": audio.difference})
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
        text, ok = connector.submit(code, a.purpose, source)
    else:
        try:
            fl = FL()
        except PermissionError as e:                 # a sandbox that hides itself (Windows): FL's folder is off limits
            print(f"{e}\n{connector.NOT_RUNNING}")
            raise SystemExit(2) from None
        text, ok = connector.run(fl, {}, code, a.purpose, source)
    print(text)
    if not ok:
        raise SystemExit(1)                          # the calling agent sees the failure in the exit code


if __name__ == "__main__":
    main()
