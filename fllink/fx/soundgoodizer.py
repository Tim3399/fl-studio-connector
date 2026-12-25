"""Soundgoodizer: mode A-D and amount 0..100.

FL gives scripts no parameters for this plug-in (FL 26.1.6 reports none), so an open instance can neither be set nor
read. What a script can do is load one that already has the setting: FLLink copies FL's own preset file of the
plug-in, writes mode and amount into the copy and loads that. A new setting therefore means a new instance; the old
one goes to mix 0, because scripts cannot remove plug-ins. That happens once per track: with one unused instance left
behind, or where a new one would change the order of the effects or no slot is free, FLLink Tap asks the user to set the
open instance. [Live untested.]

The plug-in's state in a preset file: three little-endian integers, 3 (version), mode 0..3, amount 0..1000.
"""
from __future__ import annotations

import struct

from .. import paths, plugindb, score
from ..bridge import FLError
from .base import Effect
from .registry import register

NAME = "Soundgoodizer"
MODES = "ABCD"
STATE = 213                                      # the event of an FL file that holds a plug-in's own data
HEAD = 22                                        # "FLhd" + 10 bytes, "FLdt" + length; the events follow


def _state(preset: bytes) -> bytes | None:
    if preset[:4] != b"FLhd" or preset[14:18] != b"FLdt":
        raise ValueError(f"FL's preset file of {NAME} has an unknown format.")
    raw = next((raw for key, raw in score._events(preset[HEAD:]) if key == STATE), None)
    if raw is not None and (len(raw) not in (8, 12) or raw[-8] > 3 or any(raw[-7:-4])):
        raise ValueError(f"FL's preset file of {NAME} holds an unknown state ({raw.hex()}).")
    return raw


def read_preset(preset: bytes) -> tuple[str, float] | None:
    """(mode, amount) in a Soundgoodizer preset file (its bytes), None if it holds no setting."""
    raw = _state(preset)
    if raw is None:
        return None
    mode, amount = struct.unpack("<II", raw[-8:])
    return MODES[mode], amount / 10


def make_preset(preset: bytes, mode: str, amount: float) -> bytes:
    """The same preset file with this mode and amount."""
    raw = _state(preset)
    setting = struct.pack("<II", MODES.index(mode), round(amount * 10))
    if raw is None:
        out = preset + bytes([STATE, 12]) + struct.pack("<I", 3) + setting
        out = out[:18] + struct.pack("<I", len(out) - HEAD) + out[HEAD:]
    else:
        head = bytes([STATE, len(raw)])
        at = preset.rindex(head + raw) + len(head)
        out = preset[:at] + raw[:-8] + setting + preset[at + len(raw):]
    if read_preset(out) != (mode, round(amount * 10) / 10):
        raise ValueError(f"FLLink could not write mode and amount into FL's preset file of {NAME}.")
    return out


def _known(fl) -> dict:
    """What FLLink set in this session: (project, track, slot) -> (mode, amount). FL cannot be asked."""
    return fl.__dict__.setdefault("_soundgoodizers", {})


def _key(fl, track, slot: int) -> tuple:
    """Also names the slots that hold a Soundgoodizer: once the user moves one, FLLink no longer knows which is which."""
    held = tuple(s["slot"] for s in fl.bridge.call("link.slots", track.index) if s["plugin"] == NAME)
    return fl.changes.project_id(), track.index, slot, held


def _wanted(mode, amount, base: tuple[str, float] | None) -> tuple[str, float]:
    """The complete setting; what is not given comes from `base`."""
    if mode is not None and (not isinstance(mode, str) or len(mode) != 1 or mode.upper() not in MODES):
        raise ValueError(f"mode is 'A', 'B', 'C' or 'D', not {mode!r}")
    if amount is not None and not 0 <= amount <= 100:
        raise ValueError(f"amount is between 0 and 100, not {amount!r}")
    if base is None and (mode is None or amount is None):
        raise ValueError(f"Give both mode and amount: FL does not tell scripts how this {NAME} is set.")
    return (base[0] if mode is None else mode.upper()), (base[1] if amount is None else round(float(amount), 1))


def _done(fx: Soundgoodizer, setting: tuple[str, float], how: str) -> Soundgoodizer:
    _known(fx.fl)[_key(fx.fl, fx.track, fx.slot)] = setting
    fx.report = {"mode": setting[0], "amount": f"{setting[1]:g} %", "how": f"{how}; FL cannot confirm it"}
    return fx


def _load(track, mode, amount, mix: float | None) -> Soundgoodizer:
    template = plugindb.find(NAME).read_bytes()
    setting = _wanted(mode, amount, read_preset(template))
    file = paths.session_dir() / "presets" / NAME / f"{NAME} {setting[0]} {setting[1]:g}.fst"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(make_preset(template, *setting))
    fl = track.fl
    before = {s["slot"]: s["plugin"] for s in fl.bridge.call("link.slots", track.index)}
    known = {n: _known(fl).get(_key(fl, track, n)) for n, name in before.items() if name == NAME}
    fx = track.add(str(file))
    if not isinstance(fx, Soundgoodizer):
        raise FLError(f"FL loaded {fx.plugin!r} into slot {fx.slot + 1} instead of {NAME}.")
    after = {s["slot"]: s["plugin"] for s in fl.bridge.call("link.slots", track.index)}
    if {n: name for n, name in after.items() if n != fx.slot} != before:
        fx.bypass()
        raise FLError(f"The effects of {track.name!r} moved while FL loaded {NAME}: {after}. The new one is in slot "
                      f"{fx.slot + 1} at mix 0, the others are as they were.")
    for n, old in known.items():                               # the same instances, one more beside them
        if old:
            _known(fl)[_key(fl, track, n)] = old
    fx.added = True
    if mix is not None:
        fx.mix(mix)
    return _done(fx, setting, "loaded as a preset")


def on_track(track, mode: str | None = None, amount: float | None = None, mix: float | None = None,
             new: bool = False) -> Soundgoodizer:
    """The command behind t.soundgoodizer: sets the track's last Soundgoodizer that is not at mix 0, or loads one."""
    if mix is not None and not 0 <= mix <= 1:
        raise ValueError("mix is the slot's share from 0 to 1")
    active = [s for s in track.fl.bridge.call("link.slots", track.index) if s["plugin"] == NAME and s["mix"] != 0]
    if new or not active:
        return _load(track, mode, amount, mix)
    return Soundgoodizer(track.fl, track, active[-1]["slot"], NAME).setup(mode=mode, amount=amount, mix=mix)


@register
class Soundgoodizer(Effect):
    plugin = NAME
    commands = ("setup(mode='A'|'B'|'C'|'D', amount=0..100, mix=0..1), mode(letter), amount(percent); they return the "
                "plug-in to go on with, the first time a new instance in another slot; settings()")

    def _index(self, name: str) -> int:
        raise ValueError(f"FL gives scripts no parameters of {NAME}. Use setup(mode='B', amount=40).")

    def setup(self, mode: str | None = None, amount: float | None = None, mix: float | None = None,
              **values) -> Soundgoodizer:
        """Set mode and amount. Returns the instance that has them: go on with that one. A value left out stays as
        FLLink set it in this session; for a plug-in FLLink did not load, give both. Other names are refused, as
        Effect.setup refuses names its plug-in does not have."""
        if values:
            raise TypeError(f"{NAME} has only mode, amount and mix, not {', '.join(map(repr, values))}.")
        known = _known(self.fl).get(_key(self.fl, self.track, self.slot))
        setting = _wanted(mode, amount, known)
        slots = {s["slot"]: s for s in self.fl.bridge.call("link.slots", self.track.index)}
        if slots.get(self.slot, {}).get("plugin") != NAME:
            raise FLError(f"Slot {self.slot + 1} of {self.track.name!r} no longer holds {NAME}.")
        if setting == known:
            if mix is not None:
                self.mix(mix)
            return _done(self, setting, "set earlier in this session, nothing loaded")
        free = next((n for n in range(self.fl.info()["slots"]) if n not in slots), None)
        low, high = sorted((self.slot, self.slot if free is None else free))
        unused = any(s["plugin"] == NAME and s["mix"] == 0 for n, s in slots.items() if n != self.slot)
        if free is None or unused or any(low < n < high and s["mix"] != 0 for n, s in slots.items()):
            return self._ask(setting, mix)
        fx = _load(self.track, *setting, slots[self.slot]["mix"] if mix is None else mix)
        self.bypass()
        fx.report["replaces"] = f"slot {self.slot + 1}, now at mix 0"
        return fx

    def _ask(self, setting: tuple[str, float], mix: float | None) -> Soundgoodizer:
        from .. import tap
        self.fl.bridge.call("mixer.focusEditor", self.track.index, self.slot)
        tap.ask_until(self.fl, f"In {NAME} on mixer track {self.track.index} ('{self.track.name}', slot "
                               f"{self.slot + 1}), click {setting[0]} and turn the big knob to {setting[1]:g} %, then "
                               "click Done.", lambda: None, self.fl.ask_timeout,
                      what=f"setting {NAME} on {self.track.name!r}", confirm="Done")
        if mix is not None:
            self.mix(mix)
        return _done(self, setting, "set by the user")

    def settings(self) -> dict:
        """{"slot_mix", "mode", "amount", "known_from"}. The slot mix (how much of the whole effect is heard) is read from
        FL; mode and amount (how hard it works inside) are only what FLLink set in this session, None otherwise."""
        self.check_place()
        known = _known(self.fl).get(_key(self.fl, self.track, self.slot))
        mix = float(self.fl.bridge.call("mixer.getPluginMixLevel", self.track.index, self.slot))
        return {"slot_mix": round(mix, 3), "mode": known[0] if known else None, "amount": known[1] if known else None,
                "known_from": "set by FLLink in this session, FL cannot confirm it" if known else
                "nobody: FL gives scripts no parameters of this plug-in"}

    def mode(self, letter: str) -> Soundgoodizer:
        return self.setup(mode=letter)

    def amount(self, percent: float) -> Soundgoodizer:
        return self.setup(amount=percent)
