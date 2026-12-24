"""`fllink connect`: the connector process you start after FL.

Apps that run commands in a sandbox (the ChatGPT desktop app, Codex) cannot reach MIDI there, and may write only
their workspace and the user's temp folder. So `fllink exec` inside such a sandbox drops the script into a mailbox in
the temp folder; the connector, started by the user outside the sandbox, runs it against FL and puts the answer back.
No configuration, no paths to enter, no network. The connector keeps one session, so variables survive between
scripts. Outside a sandbox `fllink exec` uses the connector too when it runs, else it runs the script itself.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .wake import sandboxed

BEAT = 1.0                  # the connector writes its heartbeat this often
STALE = 5.0                 # without a heartbeat for this long it counts as gone
BATCH_GAP = 10.0            # jobs less than this apart count as one batch (one progress bar in FLLink Tap)


_halt = threading.Event()   # ends every serve() loop; tests use it so no connector outlives its test
WORKSPACE_BOX = ".fllink"     # a mailbox inside an agent's working folder, made by `fllink docs --write DIR`


def _ensure(d: Path) -> Path:
    (d / "jobs").mkdir(parents=True, exist_ok=True)
    (d / "done").mkdir(parents=True, exist_ok=True)
    return d


def temp_mailbox() -> Path:
    """Per user: macOS's TMPDIR and Windows' %TEMP% belong to the user alone, and sandboxes may write there."""
    return _ensure(Path(os.environ.get("FLLINK_MAILBOX") or Path(tempfile.gettempdir()) / "fllink"))


def _registry() -> Path:
    from . import paths
    return paths.session_dir() / "workspaces.json"


def workspaces() -> list[Path]:
    """Agent folders registered by `fllink docs --write`; the connector serves a mailbox in each."""
    try:
        found = [Path(p) for p in json.loads(_registry().read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []
    return [p for p in found if p.is_dir()]


def add_workspace(folder: Path) -> Path:
    """Give an agent's working folder its own mailbox, DIR/.fllink. A sandbox may always write its working folder,
    while its temp folder can differ per command (seen in the ChatGPT app's sandbox on Windows)."""
    folder = folder.expanduser().resolve()
    box = _ensure(folder / WORKSPACE_BOX)
    write_shims(box)
    known = [str(p) for p in workspaces()]
    if str(folder) not in known:
        _registry().write_text(json.dumps([*known, str(folder)], ensure_ascii=False), encoding="utf-8")
    return box


def mailbox() -> Path:
    """The mailbox a client should use: the nearest DIR/.fllink above the current folder whose connector is alive,
    else the temp one."""
    if not os.environ.get("FLLINK_MAILBOX"):
        here = Path.cwd()
        for d in (here, *here.parents):
            box = d / WORKSPACE_BOX
            if _alive(box):
                return box
    return temp_mailbox()


def boxes() -> list[Path]:
    """Every mailbox the connector serves."""
    found = [temp_mailbox()]
    for folder in workspaces():
        try:
            found.append(_ensure(folder / WORKSPACE_BOX))
        except OSError:
            pass
    return found


def _write(path: Path, data: dict) -> None:
    """Atomic: readers see the old or the new file, never half of one. On Windows the rename fails while another
    process has the file open (sharing violation), so it is retried briefly."""
    tmp = path.with_name(f"{path.name}-{os.getpid()}-{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.01)


def _read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _beat(box: Path) -> float | None:
    """Time of the connector's last heartbeat, or None if the file is missing or cannot be read right now."""
    state = _read(box / "connector.json")
    try:
        return float(state["time"]) if state else None
    except (KeyError, TypeError, ValueError):
        return None


def _alive(box: Path) -> bool:
    beat = _beat(box)
    return beat is not None and time.time() - beat < STALE


def state(box: Path | None = None) -> dict:
    """Why a mailbox is not served, told apart: "running" (served), "elsewhere" (a connector runs, but serves other
    mailboxes, such as a workspace registered after its start), "stopped" (connector.json names a process that no
    longer beats) or "never" (no connector.json). "message" names the next step."""
    box = box or mailbox()
    if _alive(box):
        return {"state": "running", "message": ""}
    old = _read(box / "connector.json") or {}
    for other in [temp_mailbox(), *[f / WORKSPACE_BOX for f in workspaces()]]:
        if other != box and _alive(other):
            pid = (_read(other / "connector.json") or {}).get("pid")
            return {"state": "elsewhere", "pid": pid, "message": (
                f"`fllink connect` runs (process {pid}) but does not serve {box}. It picks up new workspaces within "
                "a few seconds; if this stays, end it (Ctrl+C) and start `fllink connect` again.")}
    if old.get("pid"):
        return {"state": "stopped", "pid": old["pid"], "message": (
            f"The FLLink connector (process {old['pid']}) stopped. " + NOT_RUNNING)}
    return {"state": "never", "message": NOT_RUNNING}


def running() -> bool:
    return _alive(mailbox())


def needed() -> bool:
    return sandboxed()


# No "ask the user" (Tim): FLLink Tap starts the connector by itself while FL runs (it checks every 10 s), and the
# shims wait 30 s for it, so this is only left when FL Studio with FLLink Tap is not running at all.
NOT_RUNNING = ("FLLink is not connected: no FLLink connector answered within 30 s, so nothing ran. FLLink Tap starts "
               "the connector by itself while FL Studio runs with FLLink Tap on the master, so FL Studio is not "
               "running here, or its master has no FLLink Tap. Running the script again retries.")
WAIT_START = 30.0               # how long a job waits for a connector that FLLink Tap is starting

# The mailbox protocol is plain files, so a sandbox without Python (Codex on Windows) can use it with the shell:
#   jobs/<id>.py     the script; written as <id>.tmp and renamed. Optional first lines "# purpose: ...",
#                    "# project: Song.flp" and "# source: ..."
#   done/<id>.txt    the answer, then an empty done/<id>.ok or done/<id>.err once it is complete
#   connector.json   heartbeat, rewritten every second while the connector runs
# exec.sh, exec.ps1 and exec.cmd, written by the connector into the mailbox, do exactly this.

SH = r"""#!/bin/sh
# FLLink: send a script to `fllink connect`. Usage: sh exec.sh script.py   or   sh exec.sh < script.py
box=$(cd "$(dirname "$0")" && pwd)
id=$(date +%s)$$
if [ "${1:--}" = "-" ]; then cat > "$box/jobs/$id.tmp"; else cat "$1" > "$box/jobs/$id.tmp" || exit 1; fi
mv "$box/jobs/$id.tmp" "$box/jobs/$id.py"
last=$(cat "$box/connector.json" 2>/dev/null); n=0; miss=0
while :; do
  for k in ok err; do
    if [ -f "$box/done/$id.$k" ]; then
      cat "$box/done/$id.txt"; rm -f "$box/done/$id.txt" "$box/done/$id.$k"
      [ $k = ok ] && exit 0 || exit 1
    fi
  done
  n=$((n + 1))
  if [ $n -ge 100 ]; then
    n=0; now=$(cat "$box/connector.json" 2>/dev/null)
    if [ -z "$now" ] || [ "$now" = "$last" ]; then miss=$((miss + 1)); else miss=0; last=$now; fi
    if [ $miss -ge 12 ]; then rm -f "$box/jobs/$id.py"; printf '%s\n' '@@NOT_RUNNING@@'; exit 2; fi
  fi
  sleep 0.025
done
"""

PS1 = r"""# FLLink: send a script to `fllink connect`. Usage: & ".fllink\exec.cmd" script.py (or the one in %TEMP%\fllink)
param([string]$File = "-")
$box = Split-Path -Parent $MyInvocation.MyCommand.Path
$code = if ($File -eq "-") { [Console]::In.ReadToEnd() } else { [IO.File]::ReadAllText((Resolve-Path $File)) }
$id = [guid]::NewGuid().ToString("N")
$tmp = Join-Path $box "jobs\$id.tmp"
[IO.File]::WriteAllText($tmp, $code, (New-Object Text.UTF8Encoding $false))
Move-Item -LiteralPath $tmp -Destination (Join-Path $box "jobs\$id.py")
$hb = Join-Path $box "connector.json"
function Beat { if (Test-Path $hb) { try { [IO.File]::ReadAllText($hb) } catch { "busy" + [guid]::NewGuid() } } else { "" } }
$last = Beat; $miss = 0; $next = (Get-Date).AddSeconds(2.5)
[Console]::OutputEncoding = [Text.Encoding]::UTF8
while ($true) {
  foreach ($k in "ok", "err") {
    $mark = Join-Path $box "done\$id.$k"
    if (Test-Path $mark) {
      $txt = Join-Path $box "done\$id.txt"
      [Console]::Out.Write([IO.File]::ReadAllText($txt))
      Remove-Item -LiteralPath $txt, $mark
      if ($k -eq "ok") { exit 0 } else { exit 1 }
    }
  }
  if ((Get-Date) -ge $next) {
    $now = Beat
    if (-not $now -or $now -eq $last) { $miss++ } else { $miss = 0; $last = $now }
    if ($miss -ge 12) {
      Remove-Item -LiteralPath (Join-Path $box "jobs\$id.py") -ErrorAction SilentlyContinue
      Write-Output '@@NOT_RUNNING@@'; exit 2
    }
    $next = (Get-Date).AddSeconds(2.5)
  }
  Start-Sleep -Milliseconds 25
}
"""

CMD = '@powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0exec.ps1" %*\r\n'


def write_shims(box: Path | None = None) -> None:
    box = box or mailbox()
    for name, text in (("exec.sh", SH), ("exec.ps1", PS1)):
        (box / name).write_text(text.replace("@@NOT_RUNNING@@", NOT_RUNNING), encoding="utf-8", newline="\n")
    (box / "exec.cmd").write_text(CMD, encoding="ascii", newline="")
    os.chmod(box / "exec.sh", 0o755)                   # noqa: S103 - a script the user runs


def launcher() -> Path:
    """~/FLLink/connect.command (macOS: opens in Terminal) or connect.cmd (Windows): starts the connector in its own
    window. FLLink Tap's button opens this file, so the plug-in needs to know no program paths."""
    from . import paths
    from .platforms import current as platform
    return platform.write_launcher(paths.session_dir(), Path(sys.executable))


def _header(code: str) -> dict:
    """purpose, source and project from the comment block at the top; the script's own line wins over submit()'s."""
    found = {}
    for line in code.splitlines():
        if line.strip() and not line.startswith("#"):
            break
        if line.startswith("# ") and ":" in line:
            key, value = line[2:].split(":", 1)
            if key.strip() in ("purpose", "source", "project"):
                found[key.strip()] = value.strip()
    return found


def _script(code: str) -> str:
    """The script without the lines submit() put on top, so that line numbers in errors are the sender's."""
    lines = code.splitlines(keepends=True)
    for n, line in enumerate(lines[:3]):
        if line.startswith("# source: "):
            return "".join(lines[n + 1:])
    return code


def submit(code: str, purpose: str = "", source: str = "exec", timeout: float | None = None,
           project: str = "") -> tuple[str, bool]:
    """Hand a script to the connector and wait for its answer, the same way the shell shims do. Waits as long as the
    connector is alive, because a recording of the whole song takes as long as the song."""
    box = mailbox()
    end = time.monotonic() + WAIT_START
    alive = running()
    while not alive and time.monotonic() < end:         # FLLink Tap may be starting it right now
        time.sleep(0.5)
        alive = running()
    if not alive:
        return state(box)["message"], False
    job = uuid.uuid4().hex
    head = "".join(f"# {key}: {' '.join(value.split())}\n" for key, value in
                   (("purpose", purpose), ("project", project), ("source", source)) if value)
    tmp = box / "jobs" / f"{job}.tmp"
    tmp.write_text(head + code, encoding="utf-8")
    os.replace(tmp, box / "jobs" / f"{job}.py")
    start = last_ok = time.monotonic()                      # when the connector last looked alive
    while True:
        for mark, ok in (("ok", True), ("err", False)):
            if (box / "done" / f"{job}.{mark}").exists():
                text = (box / "done" / f"{job}.txt").read_text(encoding="utf-8")
                (box / "done" / f"{job}.txt").unlink(missing_ok=True)
                (box / "done" / f"{job}.{mark}").unlink(missing_ok=True)
                return text, ok
        if _alive(box):
            last_ok = time.monotonic()
        elif time.monotonic() - last_ok >= STALE:           # one unreadable heartbeat (Windows: file being replaced)
            (box / "jobs" / f"{job}.py").unlink(missing_ok=True)   # is no reason; only STALE seconds without one
            return "The FLLink connector stopped before the script finished. " + NOT_RUNNING, False
        if timeout is not None and time.monotonic() - start > timeout:
            return "No answer from the FLLink connector in time.", False
        time.sleep(0.02)


def _project_line(fl) -> str:
    try:
        return fl.project_header()
    except Exception as e:                                    # FL gone: say so, never hide the script's output
        return f"[FL project: unknown, FL did not answer: {e}]"


def run(fl, env: dict, code: str, purpose: str = "", source: str = "exec", progress=None,
        project: str = "") -> tuple[str, bool]:
    """Run one script against FL. Returns the text for the model and whether it ran without an error. A script with
    certain errors, or for another project than the open one (project, or its "# project:" line), does not start.
    progress(done, total, name) follows the script's top-level steps (FLLink Tap's "Step 2 of 14")."""
    import numpy as np
    from . import audio, browser, guide, tap
    tap.new_job()                                   # first: a refused job must not carry the last job's keys (TR)
    if "fl" not in env:
        from .knowledge import ask
        env.update(fl=fl, measure=audio.measure, difference=audio.difference, np=np, knowledge=ask)
    refused, hints = guide.before(code, env, project)
    if refused:
        return f"{_project_line(fl)}\n{refused}", False
    with fl.changes.action(source, purpose, code):
        try:
            out = guide.run_code(code, env, progress)
        finally:
            browser.after_job()                     # no search text left in FL's browser, also after an error (TR)
    parts = [_project_line(fl), out, *([hints] if hints else []), *(guide.describe(item) for item in guide.drain(fl))]
    # run_code prints the traceback after whatever the script printed before it failed
    return "\n".join(p.rstrip("\n") for p in parts), "Traceback (most recent call last):" not in out


def short_error(text: str) -> str:
    """One sentence for FLLink Tap: what did not work, without the traceback (Tim took a traceback for a bug the code
    check should have caught). The model still gets the whole text."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if "Traceback (most recent call last):" in text:
        tail = lines[lines.index("Traceback (most recent call last):"):]
        last = next((ln for ln in reversed(tail) if not ln.startswith((" ", "\t")) and ":" in ln), tail[-1])
        kind, _, msg = last.partition(": ")
        name = kind.rsplit(".", 1)[-1]
        where = next((ln.strip() for ln in reversed(tail) if ln.strip().startswith('File "<')), "")
        line = where.split("line ", 1)[1].split(",", 1)[0] if "line " in where else ""
        if name in ("FLError", "NotAsExpected"):
            return msg.strip() or name
        return (f"The script stopped with {name}{f' in line {line}' if line else ''}: {msg.strip()}"
                if msg else f"The script stopped with {name}.")
    refused = next((ln for ln in lines if ln.startswith("NOTHING RAN")), None)
    if refused:                                       # TR: refused jobs did not show in FLLink Tap at all
        reason = refused.split(":", 1)[1].strip() or next((ln.strip() for ln in lines[lines.index(refused) + 1:]), "")
        return f"Not started, nothing changed: {reason}"[:300]
    body = [ln for ln in lines if not ln.startswith("Project:")]
    return (" ".join(body) or text).strip()[:600]


def _indent(text: str) -> str:
    return "\n".join("    " + ln for ln in text.rstrip().splitlines())


TAP_GRACE = 90.0               # with_tap: how long FL may take to load the tap that started the connector
TAP_GONE = 20.0                # with_tap: no tap for this long (FL closed or crashed, tap removed): the connector ends


def serve(fl=None, once: bool = False, with_tap: bool = False) -> None:
    """The connector loop. Jobs run one after another, oldest first. with_tap (FLLink Tap starts it so, without a
    window): the connector ends when no FLLink Tap has been alive for TAP_GONE seconds (Tim)."""
    from .sdk import FL
    served = boxes()
    states = [b / "connector.json" for b in served]
    other = _read(states[0])
    if _alive(served[0]) and other and other.get("pid") != os.getpid():
        raise SystemExit(f"FLLink connector already runs (process {other.get('pid')}).")
    fl = fl or FL()
    for b in served:
        write_shims(b)
    launcher()
    try:                                                      # Tim: a new FLLink Tap is part of the start, no admin
        from . import tap as _tap
        got = _tap.update_core()
        if got:
            print(f"FLLink connector: installed FLLink Tap {got['name']}; FL uses it from its next start.", flush=True)
    except Exception as e:                                    # never block the start for it
        print(f"FLLink connector: could not update FLLink Tap: {e}", flush=True)
    env: dict = {}
    try:                                                      # the MIDI port first: FL needs it to hear FLLink
        port = fl.bridge.ensure_port()
        if port["created"]:
            print(f"FLLink connector: created the MIDI port '{port['port']}'; it exists while the connector runs.",
                  flush=True)
    except Exception as e:
        print(f"FLLink connector: MIDI port problem: {e}", flush=True)
    try:
        info = fl.info()
        print(f"FLLink connector: connected to FL (script v{info.get('script', '?')}).", flush=True)
    except Exception as e:                                    # FL not started yet: serve anyway, each job tries again
        print(f"FLLink connector: FL does not answer yet ({e}). Scripts will try again when they come.", flush=True)
    for b in served[1:]:
        print(f"Also serving {b}", flush=True)
    print("Started by FLLink Tap without a window; it ends when no FLLink Tap runs any more." if with_tap else
          "Leave this window open; Ctrl+C ends it.", flush=True)
    import signal
    stop = threading.Event()

    def _end(*_):
        raise KeyboardInterrupt                               # closing the terminal or kill: still clean up

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _end)

    from . import paths
    seen = paths.session_dir() / "tap" / "connector.json"            # FLLink Tap shows whether the connector runs
    seen.parent.mkdir(parents=True, exist_ok=True)

    from . import __version__, tap
    live: dict = {"job": None, "queue": 0, "last": None, "done": 0,  # what FLLink Tap shows about the jobs
                  "batch": None,       # jobs that came in a row: one progress bar for all of them (Tim)
                  "finished": None}    # the last batch that is through: FLLink Tap's "Done" card
    ended = [0.0]

    def heartbeat():                                         # also during a long recording
        while not stop.is_set():
            beat = {"pid": os.getpid(), "time": time.time(), "jobs": str(served[0] / "jobs"), "version": __version__,
                    **live}
            for state in (*states, seen):
                try:
                    _write(state, beat)
                except Exception:  # noqa: S110                # a workspace that went away, a file held open:
                    pass                                     # never let the heartbeat thread die
            stop.wait(BEAT)

    threading.Thread(target=heartbeat, daemon=True).start()
    looked = time.monotonic()
    tap_seen, tap_checked = time.monotonic() + TAP_GRACE - TAP_GONE, 0.0
    try:
        while True:
            if with_tap and time.monotonic() - tap_checked > 2:
                tap_checked = time.monotonic()
                if tap.alive():
                    tap_seen = tap_checked
                elif tap_checked - tap_seen > TAP_GONE:
                    print("FLLink connector: no FLLink Tap is running any more (FL closed or the tap removed).",
                          flush=True)
                    return
            if time.monotonic() - looked > 3:                # a workspace registered after the start (Astra: its
                looked = time.monotonic()                    # exec.cmd said "not connected" while the connector ran)
                for b in boxes():
                    if b not in served:
                        try:
                            write_shims(b)
                        except OSError:
                            continue
                        served.append(b)
                        states.append(b / "connector.json")
                        print(f"Also serving {b}", flush=True)
            jobs = []
            for b in served:
                try:
                    jobs += [(p.stat().st_mtime, p) for p in (b / "jobs").glob("*.py")]
                except OSError:
                    pass
            live["queue"] = len(jobs)
            if live["batch"] and not jobs and time.time() - ended[0] > BATCH_GAP:
                b = live["batch"]                            # all through: a "Done" card in front (Tim), but only
                live["batch"] = None                         # if the batch took mouse and keyboard (Tim 2026-12-23)
                if b.get("keys"):
                    live["finished"] = {**b, "ended": round(ended[0], 1), "seconds": round(ended[0] - b["since"], 1)}
                    tap.on_batch_end(fl)
            for n, (_, path) in enumerate(sorted(jobs)):
                box = path.parent.parent
                try:
                    code = path.read_text(encoding="utf-8-sig")
                except OSError:                              # still being written or already gone
                    continue
                path.unlink(missing_ok=True)
                head = _header(code)
                purpose, source = head.get("purpose", ""), head.get("source", "exec")
                print(f"{time.strftime('%H:%M:%S')}  {source}: {purpose or '(script)'}", flush=True)
                started = time.time()
                tap.on_job_start(fl, started)                # new work after a quiet spell: show the window
                live.update(job={"purpose": purpose, "source": source, "started": round(started, 1)},
                            queue=len(jobs) - n - 1)
                batch = live["batch"] or {"since": round(started, 1), "done": 0, "total": 0}
                batch["total"] = max(batch["total"], batch["done"] + 1 + live["queue"])
                live["batch"] = batch
                def progress(done, total, name, job=live["job"]):
                    job["step"] = {"done": done, "total": total, "name": name}

                try:
                    text, ok = run(fl, env, _script(code), purpose, source, progress, head.get("project", ""))
                except Exception as e:                      # FL gone, port lost: report, keep serving
                    text, ok = f"{type(e).__name__}: {e}", False
                tap.on_job_end()
                ended[0] = time.time()
                live["batch"]["done"] += 1
                keys = tap.took_keys()
                live["batch"]["keys"] = bool(live["batch"].get("keys") or keys)
                live["batch"]["failed"] = live["batch"].get("failed", 0) + (not ok)
                live.update(job=None, done=live["done"] + 1,
                            last={"purpose": purpose, "source": source, "ok": ok,
                                  "seconds": round(time.time() - started, 1), "ended": round(time.time(), 1),
                                  # FLLink Tap shows one clear sentence; the traceback goes to the model and
                                  **({} if ok else {"error": short_error(text),
                                                    "not_started": "NOTHING RAN" in text})})   # the log (Tim, TR)
                if not ok:                                   # TR: connector.log had only the start of the job
                    print(f"{time.strftime('%H:%M:%S')}  failed: {short_error(text)}\n{_indent(text)}", flush=True)
                (box / "done" / f"{path.stem}.txt").write_text(text + "\n", encoding="utf-8")
                (box / "done" / f"{path.stem}.{'ok' if ok else 'err'}").touch()
                if keys and n == len(jobs) - 1:              # TR: the Done card came only after later jobs without
                    b = live["batch"]                        # keys; the user gets FL back right after this one
                    live["batch"] = None
                    live["finished"] = {**b, "ended": round(ended[0], 1), "seconds": round(ended[0] - b["since"], 1)}
                    tap.on_batch_end(fl)
            live["queue"] = 0
            if once or _halt.is_set():
                return
            time.sleep(0.02)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for f in (*states, seen):
            if (_read(f) or {}).get("pid") == os.getpid():
                f.unlink(missing_ok=True)
        print("FLLink connector stopped.", flush=True)
