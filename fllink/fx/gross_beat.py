"""Gross Beat: choose its time and volume slots, set the knobs next to them.

FL 26.1's parameters, read on Windows (`fllink learn`, API 45): "Time slot", "Volume slot" (they show the slot's preset
NAME, such as "Basic 9" or "Empty", not a number), "Time mix", "Volume mix", "Volume smoothing attack" / "release",
"Volume envelope tension", "Hold delay (bar repeat)", "Time offset (scratching)". A slot is chosen by its name
(slots(time="Basic 9")) or by its position 1..36; FLLink reports the name FL then shows. Where a slot's display proves
nothing, FLLink Tap asks the user to click the slot.
"""
from __future__ import annotations

import re

from .specs import Control, Spec, match
from .registry import register
from .base import Effect

SLOTS = 36
_SLOT = {"time": Control(("Time slot", "Time preset")), "volume": Control(("Volume slot", "Vol slot", "Volume preset"))}


def slot_offset(texts: list[str]) -> int | None:
    """What to add to a position 0..35 to get the number the display shows for it: 1 if it counts from 1, 0 if from 0.
    None unless every one of the texts carries its own number, so "1/2 beat" or "3 %" never passes for a slot."""
    for offset in (1, 0):
        if all(str(k + offset) in re.findall(r"\d+", t) for k, t in enumerate(texts)):
            return offset
    return None


@register
class GrossBeat(Effect):
    plugin = "Gross Beat"
    # "=Time" matches only a parameter called exactly that: loosely, it would also fit "Time slot"
    spec = Spec("Gross Beat", {
        "time_mix": Control(("Time mix", "=Time"), "%"), "volume_mix": Control(("Volume mix", "=Volume"), "%"),
        "attack": Control(("Volume smoothing attack", "=ATT", "Attack"), "ms"),
        "release": Control(("Volume smoothing release", "=REL", "Release"), "ms"),
        "tension": Control(("Volume envelope tension", "=TNS", "Tension"), "+-%"),
    })
    commands = ("slots(time=1..36 or 'Basic 9', volume=...), slot_names('time'), time_slot(n), volume_slot(n), "
                "current(), time_mix(percent), "
                "volume_mix(percent), smoothing(attack=ms, release=ms, tension=-100..100)")

    def time_slot(self, slot: int | str) -> GrossBeat:
        """Play time slot 1..36 (scratch, stutter, half speed: what it does depends on the loaded preset)."""
        return self.slots(time=slot)

    def volume_slot(self, slot: int | str) -> GrossBeat:
        """Play volume slot 1..36 (gates, sidechain shapes: what it does depends on the loaded preset)."""
        return self.slots(volume=slot)

    def slots(self, time: int | str | None = None, volume: int | str | None = None, timeout: float | None = None) -> GrossBeat:
        """Choose the time slot, the volume slot or both. .report says what Gross Beat now shows, or that the user
        clicked the slot because its display does not prove the number."""
        wanted = {k: n for k, n in (("time", time), ("volume", volume)) if n is not None}
        for kind, n in wanted.items():
            if isinstance(n, str) and n.strip() and not n.strip().isdigit():
                continue                                      # a slot by the name Gross Beat shows (FL 26.1)
            if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= SLOTS:
                raise ValueError(f"{kind} slot is a whole number from 1 to {SLOTS} or a slot name, not {n!r}")
        shown = {kind: self._choose(kind, n) for kind, n in wanted.items()}
        for kind, row in shown.items():                       # with "Link slots" on, one choice moves the other
            if row and self.get(row["name"])["display"] != row["display"]:
                self.report.pop(f"{kind}_slot", None)
                self.problems[f"{kind}_slot"] = ("choosing the other slot moved it: 'Link slots' seems to be on in "
                                                 "Gross Beat, which plays the same number for time and volume")
        by_hand = {kind: wanted[kind] for kind, row in shown.items() if row is None and isinstance(wanted[kind], int)}
        for kind in (k for k, row in shown.items() if row is None and k not in by_hand):
            self.problems[f"{kind}_slot"] = (f"Gross Beat shows no {kind} slot called {wanted[kind]!r}. "
                                             f"Names: {self.slot_names(kind)}")
        if by_hand:
            self._ask(by_hand, timeout)
        return self

    def current(self) -> dict:
        """The slot parameters as Gross Beat shows them now, only read: {"time": {name, value, display}, "volume": ...}.
        None where FLLink finds no single parameter for the slot."""
        found = {kind: match(control, self.names()) for kind, control in _SLOT.items()}
        return {kind: self.get(name) if name else None for kind, name in found.items()}

    def slot_names(self, kind: str = "time") -> list[str] | None:
        """The 36 slot names Gross Beat shows, by position 1..36 ("Empty" for an empty slot). None if FLLink finds no
        single slot parameter. Reads by probing and puts the slot back."""
        name = match(_SLOT[kind], self.names())
        if name is None:
            return None
        i = self._index(name)
        before = self._raw(i)
        try:
            return [s.strip() for s in self._probe(i, [k / (SLOTS - 1) for k in range(SLOTS)], False)]
        finally:
            self._write(i, before)

    def time_mix(self, percent: float) -> GrossBeat:
        """The Time knob: 0 leaves the timing alone, 100 is the full time envelope. Better than mix() for the time
        effect, because dry and shifted sound together phase."""
        return self.setup(time_mix=percent)

    def volume_mix(self, percent: float) -> GrossBeat:
        """The Volume knob: 0 leaves the level alone, 100 is the full volume envelope."""
        return self.setup(volume_mix=percent)

    def smoothing(self, attack: float | None = None, release: float | None = None,
                  tension: float | None = None) -> GrossBeat:
        """ATT 0..500 ms, REL 0..1000 ms and TNS -100..100: softer edges of the volume envelope, against clicks."""
        return self.setup(attack=attack, release=release, tension=tension)

    def _choose(self, kind: str, slot) -> dict | None:
        """Set the slot parameter and read it back. None, with the old value back, if the display proves nothing."""
        key = f"{kind}_slot"
        self.report.pop(key, None)
        self.problems.pop(key, None)
        name = match(_SLOT[kind], self.names())
        if name is None:
            return None
        i = self._index(name)
        if isinstance(slot, str):                             # by name: FL's own search, then read back
            try:
                row = self.set(name, slot)
            except ValueError:
                return None
            if row["display"].strip().lower() != slot.strip().lower():
                return None
            self.report[key] = f"{row['display'].strip()} (slot {round(self._raw(i) * (SLOTS - 1)) + 1})"
            return row
        before, xs = self._raw(i), [k / (SLOTS - 1) for k in range(SLOTS)]
        done = False
        try:
            for fast in (True, False):                        # False: plug-ins that show a value one callback later
                texts = self._probe(i, xs, fast)
                named = len(set(texts)) >= SLOTS // 3 and all(t.strip() and not re.fullmatch(r"[\d.\s%-]*", t) for t in texts)
                if slot_offset(texts) is None and not named:
                    continue
                row = self._write(i, xs[slot - 1])
                if row["display"] == texts[slot - 1]:
                    done = True
                    # FL 26.1 shows the slot's name: the position is FLLink's 36 equal steps [live check: a slot
                    # next to an "Empty" one]
                    self.report[key] = row["display"] if slot_offset(texts) is not None else \
                        f"{row['display'].strip()} (slot {slot} by position)"
                    return row
            return None
        finally:
            if not done:
                self._write(i, before)

    def _ask(self, wanted: dict[str, int], timeout: float | None) -> None:
        from .. import tap
        self.fl.bridge.call("mixer.focusEditor", self.track.index, self.slot)
        colour = {"time": "green", "volume": "orange"}
        steps = " and ".join(f"{kind} slot {n} ({colour[kind]})" for kind, n in wanted.items())
        tap.ask_until(self.fl, f"In Gross Beat on mixer track {self.track.index} ('{self.track.name}', slot "
                               f"{self.slot + 1}), click {steps}, then click Done.", lambda: None,
                      timeout or self.fl.ask_timeout, what=f"choosing {steps} in Gross Beat", confirm="Done")
        for kind, n in wanted.items():
            self.report[f"{kind}_slot"] = f"{n} (chosen by the user, not readable by script)"


def command(track, time_slot: int | str | None = None, volume_slot: int | str | None = None, preset: str | None = None,
            mix: float | None = None, new: bool = False, **values) -> GrossBeat:
    """t.gross_beat(...): see effects.EffectCommands.gross_beat."""
    unknown = set(values) - set(GrossBeat.spec.controls)
    if unknown:
        raise TypeError(f"gross_beat does not know {sorted(unknown)}. Possible: {sorted(GrossBeat.spec.controls)}")
    if mix is not None and not 0 <= mix <= 1:
        raise ValueError("mix is the slot's share from 0 to 1")
    fx = track._bare(GrossBeat.plugin, new, mix) if preset is None else track.add(GrossBeat.plugin, preset=preset)
    if preset is not None:
        fx.added = True
        if mix is not None:
            fx.mix(mix)
    fx.setup(**values)
    return fx.slots(time=time_slot, volume=volume_slot)
