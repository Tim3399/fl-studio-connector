"""Run a list of FL Studio API calls inside FL and return their results."""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any
from collections.abc import Callable

from . import paths


class FLError(RuntimeError):
    pass


class Bridge:
    def __init__(self, wake: Callable[[], None] | None = None, folder: Path | None = None):
        self.folder = folder or paths.exchange_dir()
        self._wake = wake
        self.on_answer: Callable[[], None] | None = None     # e.g. the heartbeat FLLink Tap shows
        self.on_ops: Callable[[list], None] | None = None    # the project's change log

    def ensure_port(self) -> dict:
        """Open the wake-up MIDI port now (creating "FLLink" if it is missing) and keep it for this process. Called by
        `fllink connect` and the MCP server at their start. Returns {"port", "created"}."""
        if self._wake is None:
            from .wake import open_port
            self._wake = open_port()
        return {"port": getattr(self._wake, "name", None), "created": getattr(self._wake, "created", False)}

    def batch(self, ops: list[tuple[str, list]], timeout: float = 10.0) -> list[Any]:
        """Run calls in one FL callback. FL 26.2 shows some writes only after the
        callback ends, so read values back in a second batch."""
        if self._wake is None:
            from .wake import open_port
            self._wake = open_port()
        if not self.folder.is_dir() or not (paths.script_dir() / "device_FLLink.py").is_file():
            raise FLError("The FL script is missing. Run `fllink install` first.")
        rid = uuid.uuid4().hex
        tmp = self.folder / f"command-{os.getpid()}-{rid[:8]}.tmp"   # two processes at once (TR: Errno 13)
        tmp.write_text(json.dumps({"id": rid, "ops": ops}), encoding="utf-8")
        for _ in range(50):                 # Windows refuses while FL reads the old file
            try:
                os.replace(tmp, self.folder / "command.json")
                break
            except PermissionError:
                time.sleep(0.01)
        else:
            tmp.unlink(missing_ok=True)
            raise FLError("command.json is locked.")
        deadline, next_wake = time.monotonic() + timeout, 0.0
        while time.monotonic() < deadline:
            if time.monotonic() >= next_wake:
                self._wake()
                next_wake = time.monotonic() + 0.25
            try:
                data = json.loads((self.folder / "response.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if data.get("id") == rid:
                results = data["results"]
                if self.on_answer:
                    self.on_answer()
                if self.on_ops:
                    self.on_ops([op for op, r in zip(ops, results) if r["ok"]])
                if results and not results[-1]["ok"]:
                    raise FLError(results[-1]["e"])
                return [r["v"] for r in results]
            time.sleep(0.004)
        raise FLError("FL does not answer. Is FL running, is the MIDI input 'FLLink' enabled with controller type "
                      "'FLLink', and is no dialog open?")

    def call(self, name: str, *args, timeout: float = 10.0) -> Any:
        return self.batch([(name, list(args))], timeout)[0]
