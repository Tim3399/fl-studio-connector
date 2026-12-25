"""Putting FL back after a step, also when FL did not answer for a while or something moved meanwhile.

Three rules (seen on Windows with 0.7.0: FL did not answer while FLLink disarmed its recorder, and effects had changed
slots during a session):
- Nothing is sent to another project. Before anything is put back FLLink checks that FL still has the project open that
  it changed.
- FL not answering is no reason to leave a solo or a bypassed effect behind: FLLink asks again a few times.
- A slot number is not an effect. Before a slot's mix is put back FLLink checks which effect sits there now.
"""
from __future__ import annotations

import re
import time

from .bridge import FLError

WAITS = (0.0, 1.0, 3.0)                         # seconds before each try; a try itself waits for FL's answer
_TAP_ID = re.compile(r"[0-9a-f]{16}")


class ProjectChanged(FLError):
    """FL has another project open than the one FLLink worked on. Nothing was sent to it."""


class Guard:
    """Remembers which project a step works on; run() sends calls only while that project is still open."""

    def __init__(self, fl, waits: tuple[float, ...] | None = None):
        self.fl, self.waits = fl, WAITS if waits is None else waits
        self.session, self.project = fl.info().get("session"), fl.changes.project_id()

    def _other(self) -> bool:
        """Is another project open now? A tap id that cannot be read for a moment is read again."""
        if self.fl.info().get("session") != self.session:
            return True
        for wait in (0.0, 0.3):
            time.sleep(wait)
            now = self.fl.changes.project_id()
            if now == self.project:
                return False
            if _TAP_ID.fullmatch(now) and _TAP_ID.fullmatch(self.project):
                return True                      # two different ids: no doubt
        return True

    def check(self) -> None:
        if self._other():
            raise ProjectChanged("FL has another project open than at the start of this step, or its script was "
                                 "reloaded. FLLink sent nothing to it. Scan again (fl.scan()) before the next step.")

    def run(self, step, what: str):
        """step() with the project checked first; again if FL does not answer. step must be safe to repeat: it sets
        values, it never toggles. Returns what step returned."""
        error: Exception | None = None
        for wait in self.waits:
            time.sleep(wait)
            try:
                self.check()
                return step()
            except ProjectChanged:
                raise
            except FLError as e:
                error = e
        raise FLError(f"FLLink could not put back {what}: {error}")


def racks(fl, tracks) -> dict[int, dict[int, str]]:
    """{track: {slot: plug-in}} as FL shows it now."""
    tracks = sorted(set(tracks))
    if not tracks:
        return {}
    return {t: {s["slot"]: s["plugin"] for s in rack}
            for t, rack in zip(tracks, fl.bridge.batch([("link.slots", [t]) for t in tracks]))}


def follow(before: dict[int, str], now: dict[int, str]) -> dict[int, int | None]:
    """{old slot: slot of the same effect now}. None where FLLink cannot tell: the effect is gone, or two of the same
    plug-in moved."""
    found: dict[int, int | None] = {s: s for s, name in before.items() if now.get(s) == name}
    for s, name in before.items():
        if s not in found:
            old = [k for k, n in before.items() if n == name and k not in found]
            new = [k for k, n in now.items() if n == name and found.get(k) != k]
            found[s] = new[0] if len(old) == len(new) == 1 else None
    return found


def put_mixes_back(fl, guard: Guard, was: list[tuple[int, int, float]], before: dict[int, dict[int, str]]) -> None:
    """Give each (track, slot, mix) its mix back, on the effect that sat there before, wherever it is now. Read back."""
    def step():
        now = racks(fl, [t for t, _, _ in was])
        ops, lost = [], []
        for t, s, m in was:
            name = before.get(t, {}).get(s)
            at = follow(before.get(t, {}), now.get(t, {})).get(s)
            if at is None:
                lost.append(f"{name or 'the effect'} from slot {s} of track {t} (mix {m:g})")
            else:
                ops.append((t, at, m))
        if ops:
            fl.bridge.batch([("mixer.setPluginMixLevel", [t, s, m]) for t, s, m in ops])
            got = fl.bridge.batch([("mixer.getPluginMixLevel", [t, s]) for t, s, _ in ops])
            wrong = [o for o, g in zip(ops, got) if abs(g - o[2]) > 0.01]
            if wrong:
                raise FLError(f"FL did not take these slots' mix back, (track, slot, mix): {wrong}")
        return lost
    lost = guard.run(step, "the mix of the effects it switched off")
    if lost:
        raise FLError("The effects changed places while FLLink had some at mix 0, and it cannot tell where these are "
                      f"now: {lost}. Set their mix by hand.")


def tracks_back(fl, guard: Guard, rows: list[dict]) -> list[str]:
    """Solo and mute of every mixer track as in `rows` (fl.scan() from before). Returns what FL did not take back."""
    def differing():
        now = {r["index"]: r for r in fl.scan()}
        return [(r, key) for r in rows if r["index"] in now for key in ("solo", "muted")
                if bool(now[r["index"]][key]) != bool(r[key])]

    def step():
        for wait in (0.1, 0.4):
            wrong = differing()
            if not wrong:
                return []
            fl.bridge.batch([("mixer.soloTrack", [r["index"], int(r["solo"]), 3]) if key == "solo" else
                             ("mixer.muteTrack", [r["index"], int(r["muted"])])
                             for r, key in sorted(wrong, key=lambda w: w[1] != "solo")])      # solo first: it mutes
            time.sleep(wait)
        return [f"{'solo' if key == 'solo' else 'mute'} of track {r['index']} ({r['name']}) was "
                f"{'on' if r[key] else 'off'}" for r, key in differing()]
    return guard.run(step, "solo and mute of the mixer tracks")
