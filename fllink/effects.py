"""Mixing effects with real units, built on FL Studio's own plugins.

A control lists the names its parameter may have. Names marked V were read from a running FL 26.1
(see README); the others follow the labels in FL's manual and are matched loosely. A control that
cannot be found or set is reported, never skipped silently.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Control:
    names: tuple[str, ...]
    unit: str = ""              # "dB", "Hz", "ms", "sec", "" (plain number)
    # or one of: "%" 0..100, "+-%" -100..100 around the middle, "switch", "choice", "raw" 0..1
    help: str = ""


def _c(names: str, unit: str = "", help: str = "") -> Control:
    return Control(tuple(n.strip() for n in names.split("|")), unit, help)


@dataclass(frozen=True)
class Spec:
    plugin: str
    controls: dict[str, Control] = field(default_factory=dict)
    note: str = ""


SPECS: dict[str, Spec] = {
    "compressor": Spec("Fruity Compressor", {
        "threshold": _c("Threshold", "dB"),                                           # V
        "ratio": _c("Ratio", "", "4 = 4:1"),                                          # V
        "attack": _c("Attack", "ms"), "release": _c("Release", "ms"),                 # V
        "gain": _c("Gain", "dB", "make-up"), "knee": _c("Type|Knee", "choice", "'Hard', 'Medium', 'Soft'"),
    }),
    "limiter": Spec("Fruity Limiter", {
        "gain": _c("Gain", "dB"), "ceiling": _c("Limiter ceiling", "dB"),             # V
        "attack": _c("Limiter attack time", "ms"), "release": _c("Limiter release time", "ms"),      # V
        "comp_threshold": _c("Comp threshold", "dB"), "comp_ratio": _c("Comp ratio"),                # V
        "comp_attack": _c("Comp attack time", "ms"), "comp_release": _c("Comp release time", "ms"),  # V
        "saturation": _c("Saturation threshold|Limiter saturation threshold", "dB"),
    }, "sample-peak ceiling: leave about 1 dB for true peak"),
    "reverb": Spec("Fruity Reeverb 2", {
        "decay": _c("Decay time|Decay", "sec"), "predelay": _c("Predelay|Delay", "ms"),              # V
        "size": _c("Room size"), "wet": _c("Wet level", "%"), "dry": _c("Dry level", "%"),           # V
        "early": _c("Early reflection level", "%"),                                                  # V
        "low_cut": _c("Low cut", "Hz"), "high_cut": _c("High cut", "Hz"),
        "damping": _c("High damping|Damping", "Hz"), "diffusion": _c("Diffusion", "%"),
        "bass": _c("Bass multiplier|Bass multi|Bass", "%"), "crossover": _c("Crossover|Cross", "Hz"),
        "width": _c("Stereo separation|Separation", "+-%", "negative may mean wider: check the display"),
    }, "as a send effect: dry=0, wet=100"),
    "delay": Spec("Fruity Delay 3", {
        "feedback": _c("Feedback level", "%"), "wet": _c("Output wet", "%"), "dry": _c("Output dry", "%"),   # V
        "input": _c("Input wet", "%"), "time": _c("Time", "ms"), "sync": _c("Tempo sync", "switch"),         # V
        "cutoff": _c("Filter cutoff|Feedback cutoff|Cutoff", "Hz"), "resonance": _c("Filter resonance|Resonance", "%"),
        "stereo": _c("Stereo offset|Offset", "+-%"), "diffusion": _c("Diffusion level|Diffusion", "%"),
        "mod_rate": _c("Modulation rate|Mod rate", "Hz"), "mod_time": _c("Modulation time|Mod time", "%"),
    }, "note='1/8' for tempo sync or time=120 for milliseconds"),
    "chorus": Spec("Fruity Chorus", {
        "delay": _c("Delay", "ms", "0..30"), "depth": _c("Depth", "%"),
        "stereo": _c("Stereo", "", "degrees 0..360, 180 is out of phase"),
        "rate1": _c("LFO 1 Freq|LFO1 Freq|LFO 1 Speed", "%"), "rate2": _c("LFO 2 Freq|LFO2 Freq|LFO 2 Speed", "%"),
        "rate3": _c("LFO 3 Freq|LFO3 Freq|LFO 3 Speed", "%"),
        "cross_type": _c("Cross type", "choice", "'HP' processes highs, 'LP' lows"), "cutoff": _c("Cross cutoff", "Hz"),
        "wet_only": _c("Wet only", "switch", "for a send track"),
    }),
    "stereo_shaper": Spec("Fruity Stereo Shaper", {
        "right_to_left": _c("Right into Left channel volume|Right to left|R to L|Left from right", "+-%"),
        "left_to_right": _c("Left into Right channel volume|Left to right|L to R|Right from left", "+-%"),
        "left": _c("Left channel volume|Left volume|Left", "+-%"), "right": _c("Right channel volume|Right volume|Right", "+-%"),
        "delay": _c("Delay|Phase offset", "+-%", "Haas effect, harms mono"), "phase": _c("Phase|Allpass", "+-%"),
        "position": _c("Pre / Post|Effect position|Position", "choice"),
    }, "cross=-25 sets both crossfeeds: negative widens, positive narrows. Values are slider positions, not dB"),
    "stereo_enhancer": Spec("Fruity Stereo Enhancer", {
        "pan": _c("Pan|Panning", "+-%"), "volume": _c("Volume|Vol", "dB"),
        "phase_offset": _c("Phase offset", "+-%", "delay of one side, harms mono"),
        "invert": _c("Phase inversion|Invert", "choice", "'None', 'Left', 'Right'"),
        "position": _c("Effect position|Position", "choice"),
    }, "width=-100 is mono, 0 unchanged, 100 widest"),
    "emphasis": Spec("Emphasis", {
        "input": _c("Input|Input gain", "dB"), "amount": _c("Emphasis Amount|Amount|Emphasis", "%"),
        "mode": _c("Emphasis mode|Mode", "choice", "'Versatile', 'Loud', 'Transient', 'Steady'"),
        "envelope": _c("Envelope"), "hardness": _c("Hardness", "", "0 clean .. 9 hard clip"),
        "linking": _c("Linking|Link", "%"), "mid_side": _c("Mid/Side|M/S", "switch"),
        "ceiling": _c("Output|Ceiling|Output gain", "dB"), "true_peak": _c("True Peak", "switch"),
        "oversampling": _c("Oversampling", "choice", "'Off', '2x', '4x', '8x', '16x'"),
        "dc_block": _c("DC Block", "switch"), "instant_recovery": _c("Instant Recovery", "switch"),
        "level_match": _c("Level Matching", "switch", "for A/B only"),
    }, "mastering limiter, last on the master"),
    "emphasizer": Spec("Emphasizer", {
        "input": _c("Input Gain|Input", "dB"), "amount": _c("Emphasis|Amount", "%"),
        "output": _c("Output gain|Output", "dB", "0 or lower"), "hard": _c("Clipping Hard|Hard|Clipping", "switch"),
        "level_match": _c("Level Matching", "switch", "for A/B only"),
    }, "FL advises to keep gain reduction below 10 dB"),
    "waveshaper": Spec("Fruity WaveShaper", {
        "pre": _c("Pre|Preamp", "%"), "wet": _c("Mix", "%"), "post": _c("Post|Postamp", "%"),
        "bipolar": _c("Bipolar|Unipolar/Bipolar", "switch"), "oversample": _c("Oversample|Oversampling", "choice"),
        "center": _c("Center|Centered", "switch"),
    }, "scripts cannot draw the curve. A preset brings one: preset='...'"),
    "distructor": Spec("Distructor", {}, "four free modules: start from a preset, then fx.params() and fx.set()"),
    "overdrive": Spec("Fruity Blood Overdrive", {
        "drive": _c("PreAmp|Pre Amp", "%"), "pre_band": _c("PreBand|Pre Band", "%", "low-pass before the drive"),
        "color": _c("Color", "%", "its cutoff"), "post_filter": _c("PostFilter|Post Filter", "%", "low-pass after the drive"),
        "output": _c("PostGain|Post Gain", "%", "100 is unchanged"), "x100": _c("x 100|x100", "switch"),
    }, "lower output when raising drive"),
    "soft_clipper": Spec("Fruity Soft Clipper", {
        "threshold": _c("Threshold", "dB"), "post": _c("Post gain|Post", "%"),        # V
    }),
}

EQ_TYPES = {"low pass": 1, "band pass": 2, "high pass": 3, "notch": 4, "low shelf": 5, "peaking": 6, "high shelf": 7}
NOTES = {"1/16": 1, "1/8": 2, "1/8d": 3, "1/4": 4, "1/4d": 6, "1/2": 8, "1/2d": 12, "1/1": 16}


def _plain(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _in_order(words: list[str], found: list[str]) -> bool:
    """"right to left" fits "Right to left volume" but not "Left to right volume"."""
    rest = iter(found)
    return all(w in rest for w in words)


def match(control: Control, names: list[str]) -> str | None:
    """The plugin's parameter for this control, or None unless exactly one fits."""
    by_plain: dict[str, str] = {}
    for n in names:
        by_plain.setdefault(_plain(n), n)
    for wanted in control.names:
        if _plain(wanted) in by_plain:
            return by_plain[_plain(wanted)]
    for wanted in control.names:
        words = [_plain(w) for w in wanted.split() if _plain(w)]
        hits = [n for n in names if _in_order(words, [_plain(x) for x in re.split(r"[\s/_-]+", n)])]
        if len(hits) == 1:
            return hits[0]
    return None


def apply(fx, spec: Spec, values: dict) -> None:
    """Set the controls and note in fx.report what FL now shows."""
    names = fx.names()
    for key, value in values.items():
        control = spec.controls[key]
        name = match(control, names)
        if name is None:
            fx.problems[key] = f"kein passender Parameter. Vorhanden: {names[:60]}"
            continue
        try:
            fx.report[key] = _set(fx, name, control.unit, value)
            if _plain(name) not in map(_plain, control.names):     # a loose match: say which knob it was
                fx.report[key] += f" [{name}]"
        except ValueError as e:
            fx.problems[key] = str(e)


def _set(fx, name: str, unit: str, value) -> str:
    def shown(row):
        return row["display"] or f"Rohwert {row['value']:.3f}"

    if isinstance(value, str):
        return shown(fx.set(name, value))
    if unit == "switch":
        return shown(fx.set(name, 1.0 if value else 0.0))
    if unit == "choice":
        raise ValueError("erwartet Text, zum Beispiel einen Modusnamen")
    if unit in ("%", "+-%"):
        low = 0 if unit == "%" else -100
        if value < low or (unit == "+-%" and value > 100):
            raise ValueError(f"{value} liegt außerhalb von {low} bis 100")
        if unit == "%" and "%" in (fx.get(name)["display"] or ""):
            return shown(fx.set(name, f"{value:g} %"))         # some knobs go beyond 100 %
        if value > 100:
            raise ValueError(f"{value} liegt außerhalb von {low} bis 100")
        return shown(fx.set(name, (value - low) / (100 - low))) + " (Reglerstellung)"
    return shown(fx.set(name, f"{value:g} {unit}".strip()))


class EffectCommands:
    """Mixed into Track: t.compressor(threshold=-18, ratio=4) and so on."""

    def effect(self, kind: str, preset: str | None = None, mix: float | None = None, new: bool = False, **values):
        """Use a spec by name. Takes the track's last instance of the plugin, or loads one.
        new=True always loads another. A preset always loads a new instance."""
        spec = SPECS[kind]
        unknown = set(values) - set(spec.controls)
        if unknown:
            raise TypeError(f"{kind} kennt {sorted(unknown)} nicht. Möglich: {sorted(spec.controls)}")
        if mix is not None and not 0 <= mix <= 1:
            raise ValueError("mix ist der Anteil des Slots von 0 bis 1")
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
        free = iter([b for b in range(1, 8) if b not in {x.get("band") for x in bands}])
        rows = []
        for b in bands:
            extra = set(b) - {"band", "type", "freq", "gain", "q", "order"}
            kind = b.get("type", "peaking" if "band" not in b else None)
            if extra or (kind is not None and kind not in EQ_TYPES):
                raise ValueError(f"EQ-Band {b}: " + (f"unbekannt {sorted(extra)}" if extra else f"type muss eines sein von {list(EQ_TYPES)}"))
            rows.append((b.get("band") or next(free, None), kind, b))
        if any(n is None or not 1 <= n <= 7 for n, _, _ in rows):
            raise ValueError("Der EQ hat die Bänder 1 bis 7.")
        fx = self._bare("Fruity Parametric EQ 2", new, mix)
        for n, kind, b in rows:
            def put(label, key, value):
                try:
                    row = fx.set(f"Band {n} {label}", value)
                    fx.report[f"{n} {key}"] = row["display"] or row["value"]
                    return row
                except ValueError as e:
                    fx.problems[f"{n} {key}"] = str(e)
            if "freq" in b:
                put("freq", "freq", f"{b['freq']:g} Hz")
            if "gain" in b:
                put("level", "gain", f"{b['gain']:g} dB")
            if "q" in b:
                put("width", "q", min(1.0, max(0.0, 0.5 - math.log2(b["q"]) / 8)))
                fx.report[f"{n} q"] = f"Q {b['q']:g}"
            if "order" in b:
                put("order", "order", str(b["order"]))
            if kind is not None:
                row = put("type", "type", EQ_TYPES[kind] / 7)
                if row and row["display"] and _plain(kind) not in _plain(row["display"]):
                    fx.problems[f"{n} type"] = f"FL zeigt {row['display']!r} statt {kind!r}"
        return fx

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
            raise ValueError(f"Entweder time in ms oder note aus {list(NOTES)}")
        if note is not None or time is not None:
            values["sync"] = note is not None
        fx = self.effect("delay", **values)
        if note is not None:
            steps = NOTES[note]
            row = fx.set("Time", (48 * steps - 1) / 767)       # 16 steps of 48 ticks; FL shows "2:0"
            if row["display"] == f"{steps}:0":
                fx.report["time"] = note
            else:
                fx.problems["time"] = f"FL zeigt {row['display']!r} statt '{steps}:0'"
        elif time is not None:
            apply(fx, SPECS["delay"], {"time": time})
        return fx

    def stereo_shaper(self, cross: float | None = None, **values):
        if cross is not None:
            values.setdefault("right_to_left", cross)
            values.setdefault("left_to_right", cross)
        return self.effect("stereo_shaper", **values)

    def stereo_enhancer(self, width: float | None = None, **values):
        """width -100 mono, 0 unchanged, 100 widest."""
        if width is not None and not -100 <= width <= 100:
            raise ValueError("width liegt zwischen -100 und 100")
        fx = self.effect("stereo_enhancer", **values)
        if width is not None:                                  # left of the middle separates, right merges
            name = match(_c("Stereo separation|Stereo sep"), fx.names())
            if name:
                fx.report["width"] = fx.set(name, 0.5 - width / 200)["display"]
            else:
                fx.problems["width"] = f"kein passender Parameter. Vorhanden: {fx.names()}"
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
    """One line per effect for Astra's instructions."""
    units = {"%": "0..100", "+-%": "-100..100", "switch": "True/False", "choice": "text", "": "number"}
    lines = []
    for kind, s in SPECS.items():
        args = ", ".join(f"{k}={c.help if c.unit == 'choice' and c.help else units.get(c.unit, c.unit)}" for k, c in s.controls.items())
        lines.append(f"t.{kind}({args})" + (f"  # {s.note}" if s.note else ""))
    return "\n".join(lines)
