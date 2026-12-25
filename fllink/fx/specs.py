"""Control specs of FL's effects in real units, and setting them (from fllink/effects.py, so that fllink/fx needs
nothing from fllink/effects: no import cycle).

Mixing effects with real units, built on FL Studio's own plugins.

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
        "gender": _c("Gender", "+-%"), "stereo": _c("=Stereo", "%"),
    }, "key='A minor' switches the 12 note bypasses; first effect on a single voice, never on chords or a full mix"),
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
