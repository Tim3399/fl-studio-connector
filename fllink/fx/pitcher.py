"""Pitcher: real-time pitch correction to a key.

Every parameter name here follows the labels in FL's manual; none was read from a running FL yet. So nothing is taken
on trust: a control that is not found is a problem, never a guess, and key() compares what FL shows afterwards.
"""
from __future__ import annotations

import re

from ..effects import SPECS, _plain
from ..notetools import NAMES, SCALES, key_of
from .base import Effect
from . import register

# A note name standing alone: "C", "Note F#", "Bb"; not the A of "A3" (the tuning reference) or a letter in a word
_NOTE = re.compile(r"(?<![A-Za-z0-9#])([A-G][#b]?)(?![A-Za-z0-9#])")
_ON, _OFF = {"on", "yes", "enabled"}, {"off", "no", "disabled"}


def _pitch_class(note: str) -> int:
    return key_of(note)[0]


def _shown_key(display: str | None) -> int | None:
    """The one pitch class a display names: "A", "A#/Bb", "A minor"; None if it names none or several."""
    found = {_pitch_class(n) for n in _NOTE.findall(display or "")}
    return found.pop() if len(found) == 1 else None


def _is_on(display: str | None) -> bool | None:
    text = (display or "").strip().lower()
    return True if text in _ON else False if text in _OFF else None


@register
class Pitcher(Effect):
    plugin = "Pitcher"
    spec = SPECS["pitcher"]
    commands = ("key('A minor') or any scale of p.fit_scale, notes(['C', 'D', 'E']) own set, allowed() reads the notes, "
                "speed(0..100), fine_tune(cents), formant(on); or setup(speed=40, a3=440, min_freq=110, ...)")

    def key(self, key: str) -> Pitcher:
        """Correct to this key: "A minor", "F# dorian", "Eb major pentatonic". Pitcher itself has Major and Minor; a
        mode such as dorian is set as the major key with the same notes, any other scale with the 12 note switches.
        Where FL shows the switches as On/Off, all 12 are checked against the scale and corrected."""
        root, steps, name = key_of(key)
        wanted = {(root + s) % 12 for s in steps}
        for k in ("key", "scale"):
            self.problems.pop(k, None)
        native = self._native(root, name.split(" ", 1)[1], wanted)
        done = bool(native) and self._set_key_scale(*native)
        failed = self._set_notes(wanted)
        if failed is None:
            self.report["key"] = f"{name}, all 12 note switches checked"
            for k in ("key", "scale"):                        # the switches decide: they override the scale
                self.problems.pop(k, None)
        elif done:
            self.report["key"] = f"{name}, set as {NAMES[native[0]]} {native[1]}; note switches not checked: {failed}"
        else:
            self.report.pop("key", None)
            self.problems["key"] = "; ".join(filter(None, (f"{name} is not set", self.problems.get("key"), failed)))
        self._check_mode()
        return self

    def notes(self, allowed: list[str]) -> Pitcher:
        """Only these notes are targets, e.g. ["A", "C", "E"]; every other note switch goes off."""
        wanted = {_pitch_class(n) for n in allowed}
        if not wanted:
            raise ValueError("Pitcher needs at least one note.")
        failed = self._set_notes(wanted)
        if failed is None:
            self.problems.pop("notes", None)
            self.report["notes"] = " ".join(NAMES[p] for p in sorted(wanted))
        else:
            self.report.pop("notes", None)
            self.problems["notes"] = failed
        self._check_mode()
        return self

    def allowed(self) -> list[str] | None:
        """The notes Pitcher corrects to, from its note switches; None if FL does not show them as On/Off."""
        state = {p: _is_on(self._read(i)["display"]) for p, i in self._switches().items()}
        return None if not state or None in state.values() else [NAMES[p] for p in sorted(state) if state[p]]

    def speed(self, percent: float) -> Pitcher:
        """Correction speed as a knob position. Fast sounds artificial, slow natural (manual)."""
        return self.setup(speed=percent)

    def fine_tune(self, cents: float) -> Pitcher:
        if not -100 <= cents <= 100:
            raise ValueError("Pitcher's fine tune is -100 to 100 cents.")
        return self.setup(fine_tune=cents)

    def formant(self, on: bool = True) -> Pitcher:
        """Keep the voice's formants when the pitch moves (no "helium" sound)."""
        return self.setup(formant=on)

    @staticmethod
    def _native(root: int, mode: str, wanted: set[int]) -> tuple[int, str] | None:
        if mode in ("major", "minor"):
            return root, mode.capitalize()
        same = [r for r in range(12) if {(r + s) % 12 for s in SCALES["major"]} == wanted]
        return (same[0], "Major") if same else None

    def _named(self, label: str) -> int | None:
        """The parameter with exactly this label. "Scale" must not end up on "Scaling mode"."""
        hits = [i for i, n in self._names if _plain(n) == _plain(label)]
        return hits[0] if len(hits) == 1 else None

    def _set_key_scale(self, root: int, scale: str) -> bool:
        self.names()
        ok, undo = True, []
        for label, text, fits in (("Key", NAMES[root], lambda d: _shown_key(d) == root),
                                  ("Scale", scale, lambda d: scale.lower() in (d or "").lower())):
            key = label.lower()
            i = self._named(label)
            if i is None:
                self.problems[key] = f"no parameter {label!r}. Available: {self.names()[:60]}"
                ok = False
                continue
            before = self._read(i)
            if fits(before["display"]):
                continue
            undo.append((i, self._raw(i)))
            shown, why = before["display"], ""
            for name in self._spellings(root) if label == "Key" else [text]:
                try:
                    shown = self.set(before["name"], name)["display"]
                except ValueError as e:
                    why = str(e)
                    continue
                if fits(shown):
                    break
            if not fits(shown):
                self.problems[key] = why or f"FL shows {shown!r} instead of {text!r}; set back"
                ok = False
        if not ok:                                            # never half a key: the new root with the old scale
            for i, value in undo:
                self._write(i, value)
        return ok

    @staticmethod
    def _spellings(root: int) -> list[str]:
        flat = {1: "Db", 3: "Eb", 6: "Gb", 8: "Ab", 10: "Bb"}.get(root)
        return [NAMES[root], *([flat, f"{NAMES[root]}/{flat}"] if flat else [])]

    def _switches(self) -> dict[int, int]:
        """Pitch class -> parameter of the 12 note switches, or {} unless exactly one complete set is there. The notes
        also have bypass switches; those are not the ones that pick the targets."""
        self.names()
        sets: dict[str, dict[int, int]] = {}
        for i, n in self._names:
            m = _NOTE.findall(n)
            if len(m) == 1 and "bypass" not in n.lower():
                sets.setdefault(_NOTE.sub("*", n).lower(), {})[_pitch_class(m[0])] = i
        full = [s for s in sets.values() if len(s) == 12]
        return full[0] if len(full) == 1 else {}

    def _set_notes(self, wanted: set[int]) -> str | None:
        """Switch the 12 notes; None when FL shows every one as wanted, else why not (then all are as before)."""
        switches = self._switches()
        if not switches:
            return f"the 12 note switches were not found. Available: {self.names()[:60]}"
        before = {p: self._read(i) for p, i in switches.items()}
        raw = {p: self._raw(i) for p, i in switches.items()}
        unclear = next((r for r in before.values() if _is_on(r["display"]) is None), None)
        if unclear:                                           # which value means On is unknown: change nothing
            return f"FL shows the switch {unclear['name']!r} as {unclear['display']!r}, not as On or Off"
        # on before off: with no note left, Pitcher would have no target in between
        for p in sorted(switches, key=lambda p: p not in wanted):
            if _is_on(before[p]["display"]) != (p in wanted):
                row = self._write(switches[p], 1.0 if p in wanted else 0.0)
                if _is_on(row["display"]) != (p in wanted):
                    for q, value in raw.items():
                        self._write(switches[q], value)
                    return f"FL shows {row['name']!r} as {row['display']!r} after switching it; all switches set back"
        return None

    def _check_mode(self) -> None:
        """The key only counts in automatic mode; with a mode switch on, MIDI notes set the pitch. Reads only: the
        user may have set up MIDI on purpose."""
        self.problems.pop("mode", None)
        on = [n for i, n in self._names if _plain(n) in ("midi", "octaves", "harmonize")
              and _is_on(self._read(i)["display"])]
        if on:
            self.problems["mode"] = f"{on} is on: MIDI notes set the pitch, not the key. fx.set(name, 0.0) switches it off"


def tune(track, key: str | None = None, **values) -> Pitcher:
    """t.pitcher(key="A minor", speed=40): the track's Pitcher, or a new one."""
    if key is not None:
        key_of(key)                                           # a typo must not load a plug-in first
    fx = track.effect("pitcher", **values)
    if key is not None:
        fx.key(key)
    earlier = [f.plugin for f in track.fx if f.slot < fx.slot]
    if earlier:
        fx.report["order"] = f"behind {earlier}: Pitcher tracks best as the first effect, on the untreated voice"
    return fx
