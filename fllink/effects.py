"""Mixing effects with real units, built on FL Studio's own plugins.

A control lists the names its parameter may have. Names marked V were read from a running FL 26.1
(see README); the others follow the labels in FL's manual and are matched loosely. A control that
cannot be found or set is reported, never skipped silently.
"""
from __future__ import annotations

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
    "pitcher": Spec("Pitcher", {
        "speed": _c("Correction speed", "%"), "fine_tune": _c("Fine tune", "", "cents -100..100"),
        "a3": _c("A3|A3 Hz", "Hz"), "min_freq": _c("Minimum frequency|Min frequency|=Min", "Hz"),
        "formant": _c("=Formant", "switch"), "gender": _c("Gender", "+-%"),
    }, "key='A minor' sets key and scale; first effect on a single voice, never on chords or a full mix"),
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
        if wanted.startswith("="):                             # "=Time": this name only, no loose match
            continue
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
            fx.problems[key] = f"no matching parameter. Available: {names[:60]}"
            continue
        try:
            fx.report[key] = _set(fx, name, control.unit, value)
            if _plain(name) not in map(_plain, control.names):     # a loose match: say which knob it was
                fx.report[key] += f" [{name}]"
        except ValueError as e:
            fx.problems[key] = str(e)


def _set(fx, name: str, unit: str, value) -> str:
    def shown(row):
        return row["display"] or f"raw value {row['value']:.3f}"

    if isinstance(value, str):
        return shown(fx.set(name, value))
    if unit == "switch":
        return shown(fx.set(name, 1.0 if value else 0.0))
    if unit == "choice":
        raise ValueError("expects text, for example a mode name")
    if unit in ("%", "+-%"):
        low = 0 if unit == "%" else -100
        if value < low or (unit == "+-%" and value > 100):
            raise ValueError(f"{value} is outside {low} to 100")
        if unit == "%" and "%" in (fx.get(name)["display"] or ""):
            return shown(fx.set(name, f"{value:g} %"))         # some knobs go beyond 100 %
        if value > 100:
            raise ValueError(f"{value} is outside {low} to 100")
        return shown(fx.set(name, (value - low) / (100 - low))) + " (knob position)"
    return shown(fx.set(name, f"{value:g} {unit}".strip()))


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

    def gross_beat(self, time_slot: int | None = None, volume_slot: int | None = None, preset: str | None = None,
                   mix: float | None = None, new: bool = False, **values):
        """Gross Beat: time_slot and volume_slot 1..36, preset= one of fl.presets("Gross Beat") (loads a new instance),
        time_mix and volume_mix 0..100, attack and release in ms, tension -100..100."""
        from .fx.gross_beat import command
        return command(self, time_slot, volume_slot, preset, mix, new, **values)

    def maximus(self, low: dict | None = None, mid: dict | None = None, high: dict | None = None,
                master: dict | None = None, crossovers: tuple[float, float] | None = None, preset: str | None = None,
                mix: float | None = None, new: bool = False, **values):
        """Maximus: low=, mid=, high=, master= take {"pre": dB, "post": dB, "attack": ms, "release": ms, ...,
        "compression": False}; crossovers=(120, 5000) in Hz; low_cut, lookahead, lmh_mix, linear_phase, slopes."""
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
