"""Experiment: load a sample or plug-in by dropping its file onto FL's channel rack, without FL's browser.

FL's manual describes it for samples ("drag and drop the sample from the Browser or Windows Explorer onto Channel
Rack"). Not known yet, hence this test: which places in the rack take a file from another program, which of them add a
channel instead of replacing one, and whether a plug-in's .fst file works too. ensure_channel does not use it.
"""
from __future__ import annotations

import time
from pathlib import Path

from .bridge import FLError
from .browser import RACK, _channels, _drop_clone, _plain
from .platforms import current as platform

ACROSS, DOWN = (0.1, 0.35, 0.7), (0.97, 0.93, 0.88, 0.8, 0.6, 0.4, 0.2)   # places in the rack, from the bottom up
WAIT = 20.0                                                        # seconds for a dropped plug-in to appear


def _file(fl, item: str) -> Path:
    from . import plugindb
    path = Path(item).expanduser()
    if path.is_file():
        return path
    for name, file in plugindb.instruments().items():
        if _plain(name) == _plain(item):
            return file
    want = item.replace("\\", "/").lower()
    hits = [h["file"] for h in plugindb.samples(fl.info().get("midi_file"), Path(want).stem)
            if want in (h["item"].lower(), Path(h["file"]).name.lower(), Path(h["file"]).stem.lower())]
    if len(hits) != 1:
        raise FLError(f"{item!r}: " + (f"several files, give one path: {hits[:6]}" if hits else "no such file, sample "
                      "or instrument on disk."))
    return Path(hits[0])


def _rack() -> tuple[dict, list[dict]]:
    windows = platform.fl_windows()
    found = [w for w in windows if "channel rack" in w["title"].lower()]
    if not found:
        titles = sorted({f"{w['title']} [{w['kind']}]" for w in windows if w["title"]})[:40]
        raise FLError(f"No window named 'Channel rack' among FL's windows. Seen: {titles}")
    return found[0], windows


def drop_test(fl, item: str, drop: bool = False, at=None, keep: bool = False) -> dict:
    file = _file(fl, item)
    with fl.busy(f"Testing whether the channel rack takes {file.name!r} (moves the mouse)", keys=True):
        rows = _channels(fl)
        fl.bridge.batch([("ui.showWindow", [RACK]), ("ui.setFocused", [RACK])])
        time.sleep(0.5)
        rack, windows = _rack()
        left, top, right, bottom = rack["box"]
        titles = {w["id"]: w["title"] or w["kind"] for w in windows}
        spots, takes = [], []
        for across, down in ([tuple(at)] if at else [(a, d) for d in DOWN for a in ACROSS]):
            x, y = round(left + across * (right - left)), round(top + down * (bottom - top))
            chain = platform.window_at(x, y)
            if rack["id"] not in chain:                           # another window lies over it: never drop there
                spots.append({"at": [across, down], "covered_by": titles.get(chain[0], "?") if chain else "nothing"})
                continue
            got = platform.drop_file(str(file), x, y, False)
            spots.append({"at": [across, down], "accepted": got["accepted"]})
            if got["accepted"]:
                takes.append((x, y, across, down))
        out = {"file": str(file), "rack": {k: rack[k] for k in ("title", "kind", "box")}, "spots": spots,
               "unchanged_by_hovering": _channels(fl) == rows}
        if not drop or not takes:
            return out
        x, y, across, down = takes[0]
        out["drop"] = {"at": [across, down], **platform.drop_file(str(file), x, y, True)}
        after, end = rows, time.monotonic() + WAIT
        while after == rows and time.monotonic() < end:
            time.sleep(0.2)
            after = _channels(fl)
        out["channels_before"], out["channels_after"] = rows, after
        out["result"] = ("nothing changed" if after == rows else "added a channel" if len(after) == len(rows) + 1 else
                         "changed a channel" if len(after) == len(rows) else "something else")
        if after != rows and not keep:
            new = next((i for i, r in enumerate(after) if i >= len(rows) or r != rows[i]), 0)
            out["undo"] = _drop_clone(fl, rows, after, new)
        return out
