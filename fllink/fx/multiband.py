"""Fruity Multiband Compressor in real units: three bands, each with threshold, ratio, knee, attack, release, gain.

No parameter name of it was seen in a running FL yet, so none is written down here. FLLink reads the names FL reports
and sorts them by the words in them: a band (low, mid, high) and a control. A control that fits no parameter, or more
than one, is listed in .problems and stays untouched; every value set is read back and compared.
Ranges and the four filter knobs follow FL's manual:
https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/plugins/Fruity%20Multiband%20Compressor.htm
"""
from __future__ import annotations

import re

from .specs import _set
from .registry import register
from .base import Effect, parse_value

BANDS = ("low", "mid", "high")
CONTROLS = {"threshold": ("dB", -60, 0), "ratio": ("", 1, None), "knee": ("%", 0, 100), "attack": ("ms", .1, 100),
            "release": ("ms", 10, 1000), "gain": ("dB", None, 17)}
EDGES = {"low_to": "lowpass upper limit", "mid_from": "midband lower limit", "mid_to": "midband upper limit",
         "high_from": "highpass lower cutoff"}                     # the manual's names, for the user
_WORDS = {"threshold": ("thr", "thres", "thresh", "threshold"), "ratio": ("ratio",), "knee": ("knee",),
          "attack": ("att", "attack"), "release": ("rel", "release"), "gain": ("gain", "vol", "volume")}
_FREQ = {"freq", "frequency", "cutoff", "cut", "limit", "crossover", "cross", "hz"}
_LOWER, _UPPER = {"low", "lo", "lower", "min", "from", "start"}, {"high", "hi", "upper", "max", "to", "end"}


def _tokens(name: str) -> list[str]:
    """"LowMid", "Low band", "lowpass" -> the words, with band names bare."""
    words = [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", name)]
    return [re.sub(r"^(low|mid|high)(band|pass)$", r"\1", w) for w in words]


def sort_names(names: list[str]) -> dict[tuple[str, str], str]:
    """("high", "threshold") -> FL's parameter name, and ("filter", "mid_from") for the four filter knobs. Only what
    fits exactly one parameter; the filter knobs only as a complete set of four."""
    found: dict[tuple[str, str], list[str]] = {}
    for n in names:
        words = _tokens(n)
        controls = [c for c, spelled in _WORDS.items() if any(w in spelled for w in words)]
        if len(controls) == 1:
            bands = [b for b in BANDS if b in words]
            if len(bands) == 1:
                found.setdefault((bands[0], controls[0]), []).append(n)
        elif not controls and _FREQ & set(words):
            edge = None
            if "mid" in words:
                lower, upper = bool(_LOWER & set(words)), bool(_UPPER & set(words))
                edge = None if lower == upper else "mid_from" if lower else "mid_to"
            elif ("low" in words) != ("high" in words):
                edge = "low_to" if "low" in words else "high_from"
            if edge:
                found.setdefault(("filter", edge), []).append(n)
    single = {k: v[0] for k, v in found.items() if len(v) == 1}
    if not all(("filter", e) in single for e in EDGES):
        single = {k: v for k, v in single.items() if k[0] != "filter"}
    return single


@register
class MultibandCompressor(Effect):
    plugin = "Fruity Multiband Compressor"
    commands = ("band('high', threshold=-30, ratio=4, attack=1, release=80, gain=0, knee=50), crossovers(200, 4000), "
                "crossovers() reads them, neutral('low', 'mid') lets bands through uncompressed, layout() shows which FL parameter is which")

    def layout(self) -> dict[str, str]:
        """{"high threshold": FL's parameter name, ...}: how FLLink sorted the plug-in's parameters."""
        return {" ".join(k): v for k, v in sort_names(self.names()).items()}

    def band(self, which: str, threshold: float | None = None, ratio: float | None = None, knee: float | None = None,
             attack: float | None = None, release: float | None = None, gain: float | None = None) -> MultibandCompressor:
        """Set controls of the "low", "mid" or "high" band: threshold and gain in dB, ratio 4 for 4:1, attack and
        release in ms, knee 0 (soft) to 100 (hard)."""
        if which not in BANDS:
            raise ValueError(f"The bands are {BANDS}, not {which!r}.")
        values = {k: v for k, v in (("threshold", threshold), ("ratio", ratio), ("knee", knee), ("attack", attack),
                                    ("release", release), ("gain", gain)) if v is not None}
        for k, v in values.items():
            unit, low, high = CONTROLS[k]
            if (low is not None and v < low) or (high is not None and v > high):
                raise ValueError(f"{k} {v:g} {unit} is outside the plug-in's range "
                                 f"({'' if low is None else f'{low:g}'} to {'' if high is None else f'{high:g}'}).")
        where = sort_names(self.names())
        for k, v in values.items():
            self._put(f"{which} {k}", where.get((which, k)), CONTROLS[k][0], v)
        return self

    def neutral(self, *which: str) -> MultibandCompressor:
        """These bands (all without arguments) pass uncompressed: ratio 1:1, gain 0 dB."""
        for b in which or BANDS:
            self.band(b, ratio=1, gain=0)
        return self

    def crossovers(self, low: float | None = None, high: float | None = None):
        """crossovers(200, 4000): low band up to 200 Hz, mid up to 4000 Hz, high band above. Sets all four filter knobs,
        so no gap stays between the bands: FL leaves out what lies in a gap. Returns the plug-in. crossovers() reads
        (low, high); None if FL does not show them clearly or the bands do not meet."""
        if low is None and high is None:
            named = sort_names(self.names())
            now = [self._hz(named[k]) if (k := ("filter", e)) in named else None for e in EDGES]
            if None in now or abs(now[0] - now[1]) > .05 * now[1] or abs(now[2] - now[3]) > .05 * now[3]:
                return None
            return (now[1], now[2]) if 20 < now[1] < now[2] < 20000 else None
        if low is None or high is None:
            raise ValueError("Give both crossovers, for example crossovers(200, 4000).")
        if not 20 <= low < high <= 20000:
            raise ValueError("Crossovers lie between 20 and 20000 Hz, the low one first.")
        where = sort_names(self.names())
        names = {e: where.get(("filter", e)) for e in EDGES}
        if None not in names.values():
            hz = {e: self._hz(n) for e, n in names.items()}
            if None in hz.values() or hz["mid_from"] > hz["mid_to"] or hz["low_to"] > hz["high_from"]:
                names = dict.fromkeys(EDGES)                       # sorted wrongly, or shown without Hz: hands off
        wanted = {"low_to": low, "mid_from": low, "mid_to": high, "high_from": high}
        for e in ("mid_to", "high_from", "low_to", "mid_from"):
            self._put(f"filter {e}", names[e], "Hz", wanted[e])
        for e, n in names.items():                                 # one knob may have pushed another
            key = f"filter {e}"
            if n and key not in self.problems and not _near(self.get(n)["display"], wanted[e], "Hz"):
                self.report.pop(key, None)
                self.problems[key] = f"moved to {self.get(n)['display']!r} when another filter knob was set"
        return self

    def compression_off(self) -> dict[str, str]:
        """{"<ratio parameter>": "1"} of every band that compresses, for fl.dynamics(..., off="compression")."""
        where, on = sort_names(self.names()), self.compresses() or ()
        return {where[b, "ratio"]: "1" for b in BANDS if b in (on)}

    def compresses(self) -> set[str] | None:
        """The bands whose ratio FL shows above 1:1; None if FLLink cannot read all three."""
        where, on = sort_names(self.names()), set()
        for b in BANDS:
            name = where.get((b, "ratio"))
            ratio = parse_value(self.get(name)["display"]) if name else None
            if ratio is None:
                return None
            if ratio[0] > 1.01:
                on.add(b)
        return on

    def _hz(self, name: str) -> float | None:
        got = parse_value(self.get(name)["display"])
        return got[0] if got and got[1] == "hz" else None

    def _put(self, key: str, name: str | None, unit: str, value: float) -> None:
        self.report.pop(key, None)
        self.problems.pop(key, None)
        if name is None:
            self.problems[key] = f"no single matching parameter. Available: {self.names()[:60]}"
            return
        try:
            shown = _set(self, name, unit, value)
        except ValueError as e:
            self.problems[key] = str(e)
            return
        if unit != "%" and not _near(shown, value, unit):          # a % may be a bare knob position
            self.problems[key] = f"FL shows {shown!r} instead of {value:g} {unit}".rstrip()
        else:
            self.report[key] = shown


def _near(display: str | None, wanted: float, unit: str) -> bool:
    got = parse_value(display)
    return bool(got) and abs(got[0] - wanted) <= max(.05 * abs(wanted), .5 if unit != "" else .1)


def is_deesser(fx: MultibandCompressor) -> bool:
    """Only one band compresses, and it is not the low one: the state fl.deess leaves behind."""
    return fx.compresses() in ({"high"}, {"mid"})


def command(track, low: dict | None = None, mid: dict | None = None, high: dict | None = None,
            crossovers: tuple[float, float] | None = None, mix: float | None = None, new: bool = False) -> MultibandCompressor:
    """t.multiband(...): see effects.EffectCommands.multiband."""
    if mix is not None and not 0 <= mix <= 1:
        raise ValueError("mix is the slot's share from 0 to 1")
    same = [] if new else [f for f in track.fx if isinstance(f, MultibandCompressor) and not is_deesser(f)]
    fx = same[-1] if same else track.add(MultibandCompressor.plugin)
    fx.added = not same
    if mix is not None or same:
        fx.mix(1.0 if mix is None else mix)
    if fx.added:                                                   # what its default preset compresses is unknown
        fx.neutral()
    if crossovers is not None:
        fx.crossovers(*crossovers)
    for name, values in zip(BANDS, (low, mid, high)):
        if values:
            fx.band(name, **values)
    return fx
