"""Playlist sections and tracks: what FL's script API cannot do, done with FL's own keys and checked.

FL's API can set the playlist's time selection but cannot place, copy or delete clips. FL's own keys can, on the
selected time range of every track: Ctrl+B duplicates it to the right, Ctrl+C / Ctrl+V copy it, Delete removes it.
FLLink saves the project before and after and compares the playlist in the saved file with what the step should
give (FL's API cannot read clips). Anything else that changed is undone with FL's undo and reported.
FL's manual (The Playlist): a paste lands at the bar at the LEFT EDGE of the visible playlist, so FLLink scrolls there
first; if the clips land some whole bars off, it undoes the paste, corrects the scroll position and pastes again.
FL's time selection takes every clip that reaches into it WHOLE (TR, round 1), so FLLink refuses a range whose
edges cut through a clip before it presses anything.
[Live untested: Ctrl+V on a time selection, ui.scrollWindow. Live on TR: Delete and Ctrl+B act on whole clips.]
"""
from __future__ import annotations

import math
import shutil
import time
from collections import Counter
from pathlib import Path

from . import paths
from .bridge import FLError
from .platforms import current as platform

PLAYLIST = 2                                   # ui window number of the playlist


class NotAsExpected(FLError):
    """FL's playlist holds something else than the step should give. undone: FLLink took the step back."""

    def __init__(self, text: str, undone: bool, shift: float | None = None):
        super().__init__(text)
        self.undone, self.shift = undone, shift


def _key(c: dict) -> tuple:
    return (c["track"], round(c["bar"], 3), round(c["bars"], 3), c.get("pattern"), c.get("channel"))


def _clips(fl) -> list[dict]:
    """The playlist's clips after a save. Raises where the saved file cannot prove what FL's keys do."""
    from .playlist import arrangement
    fl.save()
    a = arrangement(fl)
    if a["source"].get("warnings"):
        raise FLError(f"FLLink cannot read the playlist in the saved project ({'; '.join(a['source']['warnings'])}), so "
                      "it cannot check a playlist step and does none.")
    if a["arrangements"] > 1:
        raise FLError(f"The project has {a['arrangements']} arrangements. FLLink reads only the first one and cannot see "
                      "which one FL shows, so it changes no playlist here.")
    i = fl.info()
    if abs(i["ppb"] / i["ppq"] - a["beats_per_bar"]) > 1e-6:
        raise FLError(f"FL counts {i['ppb'] / i['ppq']:g} beats per bar, the saved project {a['beats_per_bar']:g}. FLLink "
                      "would hit the wrong bars, so it changes no playlist here.")
    return a["clips"]


def backup(fl) -> Path:
    """A copy of the project as it was saved before FLLink's keys change the playlist, in FLLink's own folder (one per
    project, replaced by the next step): to check a step FLLink must save it, right or wrong."""
    held = getattr(fl, "_backup", None)                # fl.arrange keeps the state before its first step
    if held:
        return held
    file = fl._project_file()[0]
    folder = paths.session_dir() / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(file, folder / f"{file.name}.before"))


def _count(clips: list[dict]) -> Counter:
    return Counter(map(_key, clips))


def inserted(before: list, after: list) -> int | None:
    """Where one row was added to a list that is otherwise the same; None if anything else changed."""
    hits = [k for k in range(len(after)) if after[:k] + after[k + 1:] == before]
    return hits[-1] if hits else None


def _inside(c: dict, first: float, last: float) -> bool:
    return first - 1e-6 <= c["bar"] < last - 1e-6


def scroll_to(fl, bar: float, track: int | None = None) -> None:
    """Scroll the playlist so that `bar` is at its left edge (and `track` in view)."""
    if fl.info()["script"] < 8:
        raise FLError("FLLink's script in FL is too old to scroll the playlist. Run `fllink install` and restart FL. "
                      "Nothing was changed by this step.")
    ops = [("ui.scrollWindow", [PLAYLIST, int(bar), 1])]
    if track is not None:
        ops.append(("ui.scrollWindow", [PLAYLIST, int(track), 0]))
    fl.bridge.batch(ops)


def _focused(fl, tries: int = 10) -> bool:
    """Is the playlist FL's focused window? FL's edit keys go to the focused one: Delete in the piano roll would
    delete notes."""
    b = fl.bridge
    for _ in range(tries):
        on, caption = b.batch([("ui.getFocused", [PLAYLIST]), ("ui.getFocusedFormCaption", [])])
        if on or (caption or "").lower().startswith("playlist"):
            return True
        b.batch([("ui.showWindow", [PLAYLIST]), ("ui.setFocused", [PLAYLIST])])
        time.sleep(0.1)
    return False


def _press(fl, key: str, reselect=None) -> None:
    """One of FL's edit keys in the playlist. If FL is not in front, FLLink Tap asks for one click into FL; that
    click clears the time selection, so reselect() sets it again and checks it."""
    from . import tap
    tap.check_input(f"the playlist key {key!r}")           # the user's Allow first (TR), then the focus
    if not _focused(fl):
        asked = tap.focus_for_keys(fl, PLAYLIST, lambda: _focused(fl, 1), f"the playlist key {key!r}", strict=True)
        if asked and reselect:
            reselect()
    if not _focused(fl, 2):
        raise FLError(f"FL does not focus its playlist, so FLLink did not press the key for {key!r}: it would have gone "
                      "to another window.")
    if platform.press_edit(key):
        return

    def again():
        return _focused(fl, 2) and platform.press_edit(key)
    tap.ask_until(fl, "Click once on FL's title bar: FL must be in front so that FLLink can press its playlist keys. "
                      f"{platform.KEYSTROKE_HINT}".strip(), again, fl.ask_timeout, what="bringing FL to the front")


def _landed(before: Counter, after: Counter, want: Counter) -> float | None:
    """How many bars off the new clips are, if exactly the wanted ones arrived with one common shift."""
    new, asked = sorted((after - before).elements(), key=repr), sorted((want - before).elements(), key=repr)
    if before - after or not new or len(new) != len(asked):
        return None
    off = min(k[1] for k in new) - min(k[1] for k in asked)
    moved = Counter((k[0], round(k[1] + off, 2), *k[2:]) for k in asked)
    return off if moved == Counter((k[0], round(k[1], 2), *k[2:]) for k in new) else None


def crossing(clips: list[dict], first: float, last: float) -> list[dict]:
    """Clips that reach over an edge of bars (first, last): they start before `first` and end after it, or start
    inside and end after `last`. FL's time selection takes such clips WHOLE (TR R2: Delete on bars 33-35 removed a
    hat starting at 32.94 and a 65-bar audio clip from bar 1; R5: Ctrl+B on 1-5 put the copies at bar 37), so its
    keys would delete, copy or shift them whole."""
    e = 1e-3
    return [c for c in clips if (c["bar"] < first - e < c["bar"] + c["bars"] - e) or
            (first - e <= c["bar"] < last - e and c["bar"] + c["bars"] > last + e)]


def clean_edges(clips: list[dict]) -> list[int]:
    """Whole bars no clip reaches over (a clip may start or end there): where a range for FL's playlist keys can
    begin or end. From bar 1 to the bar after the last clip."""
    end = max((c["bar"] + c["bars"] for c in clips), default=1)
    return [b for b in range(1, math.ceil(end - 1e-3) + 1) if not any(c["bar"] < b - 1e-3 < c["bar"] + c["bars"] - 2e-3 for c in clips)]


def _overhang(c: dict, first: float, last: float) -> str:
    """", only 0.013 bars over bar 81" for a short drum hit just before an edge: FL deletes it too, so it counts."""
    end = c["bar"] + c["bars"]
    edge = first if c["bar"] < first < end else last
    over = min(end - edge, edge - c["bar"])
    return f", only {over:.3g} bars over bar {edge:g}" if over < 0.1 else ""


def _near(edges: list[int], bar: float) -> str:
    below = [e for e in edges if e <= bar + 1e-6][-2:]
    above = [e for e in edges if e > bar + 1e-6][:2]
    return ", ".join(f"{e:g}" for e in below + above) or "none"


def _edit(fl, what: str, first: float, last: float, keys: list[str], expect, at: float | None = None) -> dict:
    if not 1 <= first < last:
        raise ValueError("bars=(first, last) with 1 <= first < last; last is the first bar NOT included")
    b = fl.bridge
    before = _clips(fl)                                # checks first: no "Allow" card for a step with nothing to do
    over = crossing(before, first, last)
    want = expect(before)
    old, should = _count(before), _count(want)
    if over:                                       # checked before any key: nothing changes (rule 15)
        edges = clean_edges(before)
        show = [f"track {c['track']}, bar {c['bar']:g}, {c['bars']:g} bars" + _overhang(c, first, last) for c in over[:8]]
        raise NotAsExpected(f"{what}: {len(over)} clip(s) reach over the edge of bars {first:g}-{last:g} ({'; '.join(show)}"
                      f"{' ...' if len(over) > 8 else ''}). FL's time selection takes such clips whole, so its keys "
                      "would also delete, copy or shift them. FLLink pressed no key; nothing was changed. Pick bars "
                      f"at the borders of these clips (clean bar edges near {first:g}: {_near(edges, first)}; near "
                      f"{last:g}: {_near(edges, last)}), or shorten or split the clips first.", True)
    if old == should and not over:                     # no clip there: a key could only hit something else
        return {"done": what, "clips": len(before), "changed": [], "note": "No clip starts in these bars."}
    kept = backup(fl)
    file = fl._project_file()[0]
    with fl.busy(f"{what} with FL's playlist keys. FLLink saves the project ({file.name}) before and after to check "
                 f"the step; the project as it was before is kept as {kept}", keys=True):
        ends = [fl._ticks(first), fl._ticks(last)]

        def select() -> None:
            b.batch([("ui.showWindow", [PLAYLIST]), ("ui.setFocused", [PLAYLIST]), ("arrangement.selectionClear", []),
                     ("arrangement.selectionSet", [*ends, False, True, False])])
            if b.batch([("arrangement.selectionStart", []), ("arrangement.selectionEnd", [])]) != ends:
                raise FLError(f"{what}: FL did not take the time selection. Without one its keys act on ALL clips, so "
                              "FLLink pressed none. Nothing was changed.")
        try:
            select()
            selected = True
            for k in keys:
                if k == "goto":
                    b.batch([("transport.setSongPos", [fl._ticks(at), 2]), ("arrangement.selectionClear", [])])
                    scroll_to(fl, at + getattr(fl, "_paste_shift", 0))
                    selected = False
                else:
                    # a click into the playlist clears the time selection (TR): set it again before the key
                    _press(fl, k, select if selected else None)
                time.sleep(fl.edit_wait)
        finally:
            b.call("arrangement.selectionClear")
        after = _clips(fl)
        got = _count(after)
        if got == should:
            added, removed = sorted((got - old).elements(), key=repr), sorted((old - got).elements(), key=repr)
            return {"done": what, "clips": len(after), "added": len(added), "removed": len(removed),
                    "changed": (added + removed)[:40], "saved": str(file), "before": str(kept),
                    "note": "FLLink saved the project to check the step; FL's undo (Ctrl+Z) takes the step back in FL, "
                            "the saved file keeps it until the next save. The project as it was before: " + str(kept)}
        if got == old:                                 # an undo now would take back the user's last step
            raise NotAsExpected(f"{what}: FL's playlist did not take the keys {keys}; it is as before.", True)
        b.call("general.undoUp")                       # take FL's step back, then check it is gone
        time.sleep(fl.edit_wait)
        back = _count(_clips(fl))
        if back not in (old, got):                     # that was not FLLink's step: give it back
            b.call("general.undoDown")
        raise NotAsExpected(f"{what}: FL's playlist did not change as expected (unexpected: "
                            f"{sorted((got - should), key=repr)[:6]}, missing: {sorted((should - got), key=repr)[:6]}; "
                            "key: track, bar, bars, pattern, channel). "
                            + ("FLLink undid the step; the playlist is as before." if back == old else
                               "FLLink's undo did not bring the playlist back: check it, FL's undo history (Ctrl+Z) "
                               f"has the step. The project as it was before: {kept}"), back == old, _landed(old, got, should))


def duplicate(fl, bars: tuple[float, float]) -> dict:
    """Duplicate the clips that start in bars (first, last) on every track to right after `last` (Ctrl+B)."""
    first, last = bars
    span = last - first

    def expect(before):
        return before + [{**c, "bar": c["bar"] + span} for c in before if _inside(c, first, last)]
    return _edit(fl, f"Duplicating bars {first:g}-{last:g}", first, last, ["duplicate"], expect)


def copy(fl, bars: tuple[float, float], to: float) -> dict:
    """Copy the clips that start in bars (first, last) on every track so that `first` lands on bar `to`
    (Ctrl+C, scroll to `to`, Ctrl+V). Clips already at the target stay."""
    first, last = bars
    if to < 1:
        raise ValueError("to is a bar number >= 1")

    def expect(before):
        return before + [{**c, "bar": c["bar"] - first + to} for c in before if _inside(c, first, last)]
    def paste():
        return _edit(fl, f"Copying bars {first:g}-{last:g} to bar {to:g}", first, last, ["copy", "goto", "paste"],
                     expect, at=to)
    old = getattr(fl, "_paste_shift", 0)
    try:
        return paste()
    except NotAsExpected as e:
        if not e.undone or e.shift is None or abs(e.shift - round(e.shift)) > 1e-3 or old - round(e.shift) + to < 0:
            raise
        fl._paste_shift = old - round(e.shift)            # FL counts bars differently than assumed: learned once
        try:
            return paste()
        except FLError:
            fl._paste_shift = old
            raise


def delete(fl, bars: tuple[float, float]) -> dict:
    """Delete the clips that start in bars (first, last) on every track (Delete on the time selection)."""
    first, last = bars

    def expect(before):
        return [c for c in before if not _inside(c, first, last)]
    return _edit(fl, f"Deleting the clips in bars {first:g}-{last:g}", first, last, ["delete"], expect)


def ensure_track(fl, name: str, color=None):
    """The playlist track named `name` (exact, case-insensitive); else the first track after every named track and
    every track with clips in the saved file, renamed to `name` (and coloured). FL's playlist has
    playlist.trackCount() tracks; "adding" one means taking the next free one."""
    from .playlist import arrangement
    rows = fl.bridge.call("link.project")["playlist"]
    hit = [r for r in rows if r[1].lower() == name.lower()]
    if len(hit) > 1:
        raise FLError(f"{len(hit)} playlist tracks are named {name!r}: {[r[0] for r in hit]}. Rename one first.")
    if hit:
        t = fl.playlist_track(hit[0][0])
    else:
        used = {r[0] for r in rows if r[1] != f"Track {r[0]}"}
        try:
            used |= {c["track"] for c in arrangement(fl)["clips"]}
        except FLError:
            pass  # no saved arrangement yet: no track is in use
        free = max(used, default=0) + 1
        if free > len(rows):
            raise FLError(f"All {len(rows)} playlist tracks are named or hold clips; none is free for {name!r}.")
        t = fl.playlist_track(free).rename(name)
    if color is not None:
        t.color(color)
    return t


def _has(clips: list[dict], bar: float, track: int, pattern: int | None = None, channel: int | None = None) -> bool:
    return any(abs(c["bar"] - bar) < 1e-3 and c["track"] == track and
               (pattern is None or c.get("pattern") == pattern) and (channel is None or c.get("channel") == channel)
               for c in clips)


def _track(fl, track):
    return ensure_track(fl, track) if isinstance(track, str) else fl.playlist_track(track)


def place_pattern(fl, pattern, bar: float, track, timeout: float | None = None) -> dict:
    """Pattern `pattern` on playlist track `track` (number, or name: created as with ensure_track) at `bar`. FL's
    API cannot place clips and no key does it, so FLLink selects the pattern, shows the playlist at that bar and
    FLLink Tap asks the user to click there; FLLink saves and checks the saved file until the clip is there.
    {"placed", "already", "other_changes"}. [Live untested.]"""
    p = fl.pattern(pattern)
    t = _track(fl, track)
    before = _clips(fl)
    if _has(before, bar, t.index, pattern=p.index):
        return {"placed": False, "already": True, "other_changes": []}
    b = fl.bridge
    b.batch([("patterns.jumpToPattern", [p.index]), ("ui.showWindow", [PLAYLIST]), ("ui.setFocused", [PLAYLIST]),
             ("transport.setSongPos", [fl._ticks(bar), 2]), ("arrangement.selectionClear", []),
             ("arrangement.selectionSet", [fl._ticks(bar), fl._ticks(bar + 1), False, True, False])])
    found: list = []

    def done():
        if not fl.info().get("unsaved"):
            return None
        clips = _clips(fl)
        if _has(clips, bar, t.index, pattern=p.index):
            found[:] = clips
            return True
        return None
    from . import tap
    try:
        tap.ask_until(fl, f"Place pattern '{p.name}' in FL's playlist on track {t.index} ('{t.name}') at bar {bar:g}: "
                          f"FL has selected the pattern and marked bar {bar:g}; click there with the pencil. FLLink "
                          "sees it by itself.", done, timeout or fl.ask_timeout, every=2, what=f"placing {p.name!r}")
    finally:
        b.call("arrangement.selectionClear")
    new = next(c for c in found if _has([c], bar, t.index, pattern=p.index))
    other = sorted((_count(found) - _count(before) - Counter([_key(new)])).elements(), key=repr)
    return {"placed": True, "already": False, "other_changes": other}


AUTOMATION = 5                                  # midi.CT_AutoClip


def ensure_automation(fl, name: str, what: str, timeout: float | None = None) -> dict:
    """The automation clip channel `name`. FL's API cannot create one, so FLLink Tap asks the user to right-click
    `what` ("the Cutoff knob of the channel 'Bass'") > Create automation clip; FLLink waits for the new automation
    channel, names it `name` and checks in the saved file that its clip is on the playlist (FL puts it there when it
    creates it; if not, FLLink Tap asks to drag it in). {"index", "name", "created", "in_playlist"}.
    Its curve cannot be set by script. [Live untested.]"""
    from . import tap
    b = fl.bridge

    def channels():
        n = b.call("channels.channelCount", True)
        rows = b.batch([op for i in range(n) for op in (("channels.getChannelName", [i, True]),
                                                         ("channels.getChannelType", [i, True]))])
        return list(zip(rows[::2], rows[1::2]))
    have = channels()
    hit = [i for i, (n, kind) in enumerate(have) if kind == AUTOMATION and n.lower() == name.lower()]
    created = not hit
    if hit:
        index = hit[0]
    else:
        def new_one():
            now = channels()
            at = inserted(have, now)                        # FL may put it between the others
            return at + 1 if at is not None and now[at][1] == AUTOMATION else None      # +1: channel 0 is an answer
        index = tap.ask_until(fl, f"Create an automation clip for {what} in FL: right-click that control > "
                                  f"'Create automation clip'. FLLink names it '{name}' and goes on by itself.",
                              new_one, timeout or fl.ask_timeout, every=1, what=f"creating the automation {name!r}") - 1
        b.call("channels.setChannelName", index, name, True)
    clips = _clips(fl)
    there = any(c.get("channel") == index for c in clips)
    if not there:
        def placed():
            return any(c.get("channel") == index for c in _clips(fl)) if fl.info().get("unsaved") else None
        there = bool(tap.ask_until(fl, f"Drag the automation clip '{name}' from the channel rack into an empty "
                                       "playlist track. FLLink sees it by itself.", placed,
                                   timeout or fl.ask_timeout, every=2, what=f"placing the automation {name!r}"))
    return {"index": index, "name": b.call("channels.getChannelName", index, True), "created": created,
            "in_playlist": there}
