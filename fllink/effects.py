"""Mixing effects with real units, built on FL Studio's own plugins.

A control lists the names its parameter may have. Names marked V were read from a running FL 26.1
(see README); the others follow the labels in FL's manual and are matched loosely. A control that
cannot be found or set is reported, never skipped silently.
"""
from __future__ import annotations

from .fx import specs as _specs
from .fx.specs import NOTES, SPECS, _c, apply, match


_MOVED = {"Control", "EQ_TYPES", "Spec", "_in_order", "_plain", "_set"}  # moved to fllink.fx.specs; old imports keep working


def __getattr__(name: str):
    if name in _MOVED:
        return getattr(_specs, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class EffectCommands:
    """Mixed into Track: t.compressor(threshold=-18, ratio=4) and so on."""

    def effect(self, kind: str, preset: str | None = None, mix: float | None = None, new: bool = False, **values):
        """Use a spec by name. Takes the track's last instance of the plugin, or loads one.
        new=True always loads another. A preset always loads a new instance."""
        spec = SPECS[kind]
        unknown = set(values) - set(spec.controls)
        if unknown:
            raise TypeError(f"{kind} does not know {sorted(unknown)}. Possible: {sorted(spec.controls)}")
        if mix is not None and not 0 <= mix <= 1:
            raise ValueError("mix is the slot's share from 0 to 1")
        values = {k: v for k, v in values.items() if v is not None}
        same = [] if new or preset else [f for f in self.fx if f.plugin.lower() == spec.plugin.lower()]
        fx = same[-1] if same else self.add(spec.plugin, preset=preset)
        fx.added, fx.report, fx.problems = not same, {}, {}
        if mix is not None or same:
            fx.mix(1.0 if mix is None else mix)                # a bypassed slot comes back to life
        apply(fx, spec, values)
        return fx

    def parametric_eq(self, bands: list[dict], new: bool = False, mix: float | None = None):
        """Fruity Parametric EQ 2. Each band: {"type": "peaking", "freq": 300, "gain": -3, "q": 1.4, "order": 4}.
        Give "band": 1..7 to change that band only. Bands not mentioned stay as they are."""
        fx = self._bare("Fruity Parametric EQ 2", new, mix)
        return fx.bands(bands)                            # fllink/fx/parametric_eq2.py

    def gross_beat(self, time_slot: int | str | None = None, volume_slot: int | str | None = None, preset: str | None = None,
                   mix: float | None = None, new: bool = False, **values):
        """Gross Beat: time_slot and volume_slot 1..36, preset= one of fl.presets("Gross Beat") (loads a new instance),
        time_mix and volume_mix 0..100, attack and release in ms, tension -100..100."""
        from .fx.gross_beat import command
        return command(self, time_slot, volume_slot, preset, mix, new, **values)

    def maximus(self, low: dict | None = None, mid: dict | None = None, high: dict | None = None,
                master: dict | None = None, crossovers: tuple[float, float] | None = None, preset: str | None = None,
                mix: float | None = None, new: bool = False, **values):
        """Maximus: low=, mid=, high=, master= take {"pre": dB, "post": dB, "attack": ms, "release": ms, ...,
        "compression": False}; crossovers=(120, 5000) in Hz; low_cut, lookahead, lmh_mix, slopes (FL 26.1 has no
        linear phase and no band solo)."""
        from .fx.maximus import command
        return command(self, low, mid, high, master, crossovers, preset, mix, new, **values)

    def _bare(self, plugin: str, new: bool, mix: float | None):
        same = [] if new else [f for f in self.fx if f.plugin.lower() == plugin.lower()]
        fx = same[-1] if same else self.add(plugin)
        fx.added, fx.report, fx.problems = not same, {}, {}
        if mix is not None or same:
            fx.mix(1.0 if mix is None else mix)
        return fx

    def delay(self, note: str | None = None, time: float | None = None, **values):
        """Fruity Delay 3. note='1/8' (also '1/8d' dotted) follows the tempo, time=120 is milliseconds."""
        if note is not None and (time is not None or note not in NOTES):
            raise ValueError(f"Either time in ms or note from {list(NOTES)}")
        if note is not None or time is not None:
            values["sync"] = note is not None
        fx = self.effect("delay", **values)
        if note is not None:
            steps = NOTES[note]
            row = fx.set("Time", (48 * steps - 1) / 767)       # 16 steps of 48 ticks; FL shows "2:0"
            if row["display"] == f"{steps}:0":
                fx.report["time"] = note
            else:
                fx.problems["time"] = f"FL shows {row['display']!r} instead of '{steps}:0'"
        elif time is not None:
            apply(fx, SPECS["delay"], {"time": time})
        return fx

    def soundgoodizer(self, mode: str | None = None, amount: float | None = None, mix: float | None = None,
                      new: bool = False):
        """Soundgoodizer: mode 'A', 'B', 'C' or 'D', amount 0..100. A changed setting loads a new instance and puts
        the old one to mix 0, because FL gives scripts no parameters of this plug-in (fllink/fx/soundgoodizer.py)."""
        from .fx.soundgoodizer import on_track
        return on_track(self, mode, amount, mix, new)

    def multiband(self, low: dict | None = None, mid: dict | None = None, high: dict | None = None,
                  crossovers: tuple[float, float] | None = None, mix: float | None = None, new: bool = False):
        """Fruity Multiband Compressor: low={"threshold": -24, "ratio": 3, "attack": 10, "release": 120, "gain": 2,
        "knee": 50}, same for mid and high; crossovers=(200, 4000) in Hz. In a new instance bands left out pass
        uncompressed. Never takes over a de-esser set by fl.deess."""
        from .fx.multiband import command
        return command(self, low, mid, high, crossovers, mix, new)

    def pitcher(self, key: str | None = None, **values):
        """Pitcher. key='A minor' (every scale of p.fit_scale) picks the notes it corrects to."""
        from .fx.pitcher import tune
        return tune(self, key, **values)

    def stereo_shaper(self, cross: float | None = None, **values):
        if cross is not None:
            values.setdefault("right_to_left", cross)
            values.setdefault("left_to_right", cross)
        return self.effect("stereo_shaper", **values)

    def stereo_enhancer(self, width: float | None = None, **values):
        """width -100 mono, 0 unchanged, 100 widest."""
        if width is not None and not -100 <= width <= 100:
            raise ValueError("width is between -100 and 100")
        fx = self.effect("stereo_enhancer", **values)
        if width is not None:                                  # left of the middle separates, right merges
            name = match(_c("Stereo separation|Stereo sep"), fx.names())
            if name:
                fx.report["width"] = fx.set(name, 0.5 - width / 200)["display"]
            else:
                fx.problems["width"] = f"no matching parameter. Available: {fx.names()}"
        return fx


def _add_commands() -> None:
    for kind, spec in SPECS.items():
        if kind not in EffectCommands.__dict__:
            def command(self, _kind=kind, **values):
                return self.effect(_kind, **values)
            command.__name__ = kind
            command.__doc__ = f"{spec.plugin}: {', '.join(spec.controls) or 'preset'}. {spec.note}"
            setattr(EffectCommands, kind, command)


_add_commands()


def reference() -> str:
    """One line per effect for the model's guide."""
    units = {"%": "0..100", "+-%": "-100..100", "switch": "True/False", "choice": "text", "": "number"}
    lines = []
    for kind, s in SPECS.items():
        args = ", ".join(f"{k}={c.help if c.unit == 'choice' and c.help else units.get(c.unit, c.unit)}" for k, c in s.controls.items())
        lines.append(f"t.{kind}({args})" + (f"  # {s.note}" if s.note else ""))
    return "\n".join(lines)
