"""Pitcher: real-time pitch correction to a key.

FL 26.1's parameters, read on Windows (`fllink learn`, API 45): Correction Speed, Stereo, Gender, Fine Tune, Bypass
All, "Key C Bypass" .. "Key B Bypass" (0 = "Enabled": the note is a target; above 0 "Bypassed"), Voice 1-4 Pan and
MIDI CC 0-127. There is NO parameter for key, scale, A3, minimum frequency or formant: a key is set with the 12 note
bypasses, and what FL shows afterwards is checked.
"""
from __future__ import annotations

import re

from .specs import SPECS, _plain
from ..notetools import NAMES, key_of
from .base import Effect
from .registry import register

# A note name standing alone: "C", "Note F#", "Bb"; not the A of "A3" (the tuning reference) or a letter in a word
_NOTE = re.compile(r"(?<![A-Za-z0-9#])([A-G][#b]?)(?![A-Za-z0-9#])")
_ON, _OFF = {"on", "yes", "enabled"}, {"off", "no", "disabled", "bypassed"}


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
    commands = ("key('A minor') or any scale of p.fit_scale (the 12 note bypasses), notes(['C', 'D', 'E']) own set, "
                "allowed() reads the notes, speed(0..100), fine_tune(cents), gender(-100..100); or setup(speed=40, "
                "gender=0, stereo=100, fine_tune=0). No key/scale/A3/formant parameters in FL 26.1")

    def key(self, key: str) -> Pitcher:
        """Correct to this key: "A minor", "F# dorian", "Eb major pentatonic". FL 26.1's Pitcher has no key or scale
        parameter: FLLink enables the scale's notes and bypasses the others (Key C Bypass .. Key B Bypass), then checks
        all 12 against what FL shows."""
        root, steps, name = key_of(key)
        wanted = {(root + s) % 12 for s in steps}
        failed = self._set_notes(wanted)
        if failed is None:
            self.problems.pop("key", None)
            self.report["key"] = f"{name}, all 12 note switches checked"
        else:
            self.report.pop("key", None)
            self.problems["key"] = f"{name} is not set: {failed}"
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

    def gender(self, value: float) -> Pitcher:
        """Pitcher's Gender knob, -100 to 100 (0 in the middle)."""
        if not -100 <= value <= 100:
            raise ValueError("Pitcher's gender is -100 to 100.")
        return self.setup(gender=value)

    def formant(self, on: bool = True) -> Pitcher:
        """Not offered: FL 26.1's Pitcher has no formant parameter (read on Windows). Gender is its own knob."""
        raise ValueError("Pitcher in FL 26.1 has no formant parameter; nothing was changed. Its parameters: "
                         "Correction Speed, Stereo, Gender, Fine Tune, the 12 note bypasses.")

    def _named(self, label: str) -> int | None:
        """The parameter with exactly this label. "Scale" must not end up on "Scaling mode"."""
        hits = [i for i, n in self._names if _plain(n) == _plain(label)]
        return hits[0] if len(hits) == 1 else None

    def _switches(self) -> dict[int, int]:
        """Pitch class -> parameter of the 12 note switches, or {} unless exactly one complete set is there. FL 26.1:
        "Key C Bypass" .. "Key B Bypass", "Enabled" = the note is a target. Other names (other versions): a set of 12
        that names one note each and has no "bypass" in it."""
        self.names()
        sets: dict[str, dict[int, int]] = {}
        for i, n in self._names:
            m = _NOTE.findall(n)
            if len(m) == 1:
                sets.setdefault(_NOTE.sub("*", n).lower().strip(), {})[_pitch_class(m[0])] = i
        full = {k: s for k, s in sets.items() if len(s) == 12}
        if "key * bypass" in full:
            self._bypass = True
            return full["key * bypass"]
        self._bypass = False
        plain = [s for k, s in full.items() if "bypass" not in k]
        return plain[0] if len(plain) == 1 else {}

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
                on = p in wanted
                row = self._write(switches[p], (0.0 if on else 1.0) if self._bypass else (1.0 if on else 0.0))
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
