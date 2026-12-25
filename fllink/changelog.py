"""What the AI changed in a project, one JSON line per action, in ~/FLLink/log/<project id>.jsonl.

Every write that goes through the bridge is recorded: mixer and plug-in settings, names, routing, notes, loaded
plug-ins. Reads, playback and FLLink's own recording steps (solo, mute and selection that it puts back, arming the tap)
are left out. An action is one run_python call, one `fllink exec` script or one CLI command; writes outside an action
are logged one batch at a time.

The project id comes from the FLLink Tap on the master: the plug-in keeps a random id in the project file and shows it
as its read-only parameter "Project". So the log follows the project across renames and machines. Without a tap (system
capture) the id is the project's title from FL's project info, else "ohne-id".
"""
from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
from pathlib import Path

from . import paths

# Calls that only read, play, or show something.
_READ = re.compile(r"^(?:\w+\.(?:get|is|has)\w*|link\.(?:info|track|scan|project|targets|peaks|params|param|slots)"
                   r"|transport\.\w+|arrangement\.selection\w*|ui\.(?:setFocused|showWindow|setHintMsg)"
                   r"|mixer\.(?:trackCount|getTrackPeaks|focusEditor)|channels\.(?:channelCount|selectOneChannel)"
                   r"|patterns\.(?:patternMax|patternNumber|patternCount)|playlist\.trackCount)$")
PROJECT_PARAM = 3


def folder() -> Path:
    d = paths.session_dir() / "log"
    d.mkdir(parents=True, exist_ok=True)
    return d


def is_change(name: str) -> bool:
    return not _READ.match(name)


class ChangeLog:
    def __init__(self, fl):
        self.fl = fl
        self._quiet = 0
        self._action: dict | None = None
        self._busy = False

    # ---- scopes ----
    @contextlib.contextmanager
    def quiet(self):
        """FLLink's own temporary changes that it undoes itself (recording)."""
        self._quiet += 1
        try:
            yield
        finally:
            self._quiet -= 1

    @contextlib.contextmanager
    def action(self, source: str, what: str = "", code: str | None = None):
        """Group the writes of one step: source is exec, mcp, cli or python."""
        if self._action is not None:                     # nested: the outer action collects
            yield
            return
        self._action = {"source": source, "what": what, "code": code, "changes": []}
        try:
            yield
        finally:
            entry, self._action = self._action, None
            if entry["changes"]:
                self._write(entry)

    # ---- called by the bridge ----
    def record(self, ops: list) -> None:
        if self._quiet or self._busy:
            return
        changes = [[name, list(args)] for name, args in ops if is_change(name)]
        if not changes:
            return
        if self._action is not None:
            self._action["changes"] += changes
        else:
            self._write({"source": os.environ.get("FLLINK_SOURCE", "python"), "what": "", "code": None,
                         "changes": changes})

    # ---- storage ----
    def project_id(self) -> str:
        """The id the FLLink Tap on the master keeps in the project."""
        from .tap import TAPS
        self._busy = True
        try:
            for s in self.fl.bridge.call("link.slots", 0):
                if s["plugin"] in TAPS:
                    shown = self.fl.bridge.call("link.param", PROJECT_PARAM, 0, s["slot"])[3]
                    if shown and re.fullmatch(r"[0-9a-f]{16}", str(shown).strip()):
                        return str(shown).strip()
            title = self.fl.bridge.call("general.getProjectTitle") or ""
        except Exception:
            title = ""
        finally:
            self._busy = False
        slug = re.sub(r"[^\w.-]+", "_", title).strip("_")
        return f"titel-{slug}" if slug else "ohne-id"

    def path(self) -> Path:
        return folder() / f"{self.project_id()}.jsonl"

    def _write(self, entry: dict) -> None:
        tracks = sorted({a[0] for n, a in entry["changes"] if n.startswith("mixer.") and a and isinstance(a[0], int)})
        line = {"time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), **entry, "mixer_tracks": tracks}
        if line["code"] and len(line["code"]) > 8000:
            line["code"] = line["code"][:8000] + " ..."
        try:
            with self.path().open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass                                          # the log must never stop a change

    def entries(self) -> list[dict]:
        """Everything logged for the open project, oldest first."""
        try:
            return [json.loads(line) for line in self.path().read_text(encoding="utf-8").splitlines() if line.strip()]
        except OSError:
            return []
