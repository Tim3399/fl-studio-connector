"""Maximus: three bands and a master band, each with gain, envelope, saturation and stereo separation.

FL 26.1's names were read on Windows (`fllink learn`, API 45): "Low band pre gain", "Master release curve", "LMH mix"
and so on, in EXACT below; they are taken first. Other names (other FL versions) are read from FL each time and
assigned strictly: a name counts only if all its words say one band and one control, only if
no second parameter claims the same, and only if FL shows the expected unit. Everything else is not set and is reported.
mapping() shows the assignment.

Maximus has no threshold and no ratio knob: they are points of the compression curve drawn in its window, which the
manual names no parameter for. The loudness sent into the curve is `pre`; whole curves come with presets.
"""
from __future__ import annotations

import re

from .base import Effect, parse_value
from .registry import register

BANDS = ("low", "mid", "high", "master")
_BAND = {"low": "low", "lo": "low", "mid": "mid", "medium": "mid", "high": "high", "hi": "high", "master": "master"}
_FILLER = {"band", "gain", "time", "level", "knob", "ms", "db", "hz"}
_COMP = ("comp", "compression", "compressor")

# control -> (word sets that name it, unit FL must show). None: no unit is checked
CONTROLS: dict[str, tuple[tuple[str, ...], str | None]] = {
    "pre": (("pre",), "db"),
    "post": (("post", "makeup", "make up"), "db"),
    "attack": (("att", "attack"), "ms"),
    "release": (("rel", "release", "rel1", "rel 1", "release 1"), "ms"),
    "release2": (("rel2", "rel 2", "release2", "release 2"), "ms"),
    "sustain": (("sustain", "sus", "rms sustain"), "ms"),
    "curve": (("curve", "release curve"), None),
    "attack_curve": (("att curve", "attack curve", "attack release curve", "attack release2 curve",
                      "attack release 2 curve"), None),
    "detection": (("peak rms", "rms peak", "rms", "detection", "detection mode"), None),
    "saturation": (("thres", "threshold", "saturation", "saturation thres", "saturation threshold", "sat threshold",
                    "saturator thres", "saturator threshold"), None),
    "ceiling": (("ceil", "ceiling", "saturation ceil", "saturation ceiling", "sat ceiling", "saturator ceil",
                 "saturator ceiling"), "db"),
    "separation": (("separation", "stereo separation", "stereo sep", "sep"), None),
    "solo": (("solo",), None),
    "comp_off": (tuple(f"{c} {w}" for c in _COMP for w in ("off", "bypass")), None),
    "comp_on": (tuple(f"{c}{w}" for c in _COMP for w in ("", " on", " enabled")), None),
    "state": (("state", "status", "mode", "on", "enabled", "active", "on off"), None),
}
GLOBAL: dict[str, tuple[tuple[str, ...], str | None]] = {
    "low_cut": (("low cut",), "hz"),
    "low_slope": (("low slope", "low cutoff slope", "low filter slope"), None),
    "high_slope": (("high slope", "high cutoff slope", "high filter slope"), None),
    "lookahead": (("lmh del", "lmh delay", "low mid high delay", "low medium high delay"), "ms"),
    "lmh_mix": (("lmh mix", "low mid high mix"), "%"),
    "linear_phase": (("lin", "linear phase", "linear phase filters", "lin phase"), None),
}
# FL 26.1 (TR, API 45): 7 global parameters and 13 per band, prefixes "Low band", "Mid band", "High band", "Master".
# No solo, no linear phase, no threshold/ratio parameter.
_PREFIX = {"low": "low band", "mid": "mid band", "high": "high band", "master": "master"}
_SUFFIX = {"mode": "state", "pre gain": "pre", "post gain": "post", "stereo separation": "separation",
           "soft saturation threshold": "saturation", "soft saturation ceiling": "ceiling", "attack time": "attack",
           "release 2 time": "release2", "attack / release 2 curve": "attack_curve", "release time": "release",
           "release curve": "curve", "sustain window": "sustain", "sustain mode": "detection"}
EXACT: dict[str, tuple[str, str]] = {
    "low band frequency": ("", "low_crossover"), "high band frequency": ("", "high_crossover"),
    "low band slope": ("", "low_slope"), "high band slope": ("", "high_slope"),
    "lmh lookahead delay": ("", "lookahead"), "lmh mix": ("", "lmh_mix"), "low cut": ("", "low_cut"),
    **{f"{pre} {suf}": (band, key) for band, pre in _PREFIX.items() for suf, key in _SUFFIX.items()}}
_NOT_IN_26 = {"solo": "a band solo", "linear_phase": "linear phase filters"}
_CROSS = ("", "freq", "frequency", "cutoff", "cutoff frequency", "frequency cutoff", "crossover", "xover", "split")
_STATES = {"on", "off", "muted", "compoff", "compressionoff", "solo"}
_ON, _OFF = {"on", "yes", "enabled"}, {"off", "no", "disabled"}


def _words(name: str) -> list[str]:
    """"LowPre", "LOW - Pre gain" -> ["low", "pre", ...]; "REL2" stays one word."""
    return [w.lower() for w in re.findall(r"[A-Z]?[a-z]+\d*|[A-Z]+\d*(?![a-z])|\d+", name)]


def _text(display: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (display or "").lower())


def _unit(display: str | None) -> str:
    got = parse_value(display)
    return got[1] if got else ""


def _same(words: list[str], names: tuple[str, ...]) -> bool:
    return any(sorted(words) == sorted(n.split()) for n in names)


def role(name: str, display: str | None) -> tuple[str, str] | None:
    """(band, control) or ("", global control) a parameter's name says, or None. The name decides, the display only
    tells a bare "Low" apart: a frequency is the crossover, On/Muted/... the band's state."""
    words = _words(name)
    for key, (names, _) in GLOBAL.items():
        if _same(words, names):
            return "", key
    bands = [_BAND[w] for w in words if w in _BAND]
    rest = [w for w in words if w not in _BAND and w not in _FILLER]
    if _same(rest, _CROSS) and _unit(display) == "hz":
        side = {("low",): "low", ("low", "mid"): "low", ("high",): "high", ("mid", "high"): "high"}.get(tuple(bands))
        if side:
            return "", f"{side}_crossover"
    if len(bands) != 1:
        return None
    if not rest:
        return (bands[0], "state") if _text(display) in _STATES else None
    for key, (names, _) in CONTROLS.items():
        if _same(rest, names):
            return bands[0], key
    return None


@register
class Maximus(Effect):
    plugin = "Maximus"
    commands = ("band('low'|'mid'|'high'|'master', pre=dB, post=dB, attack=ms, release=ms, release2=ms, sustain=ms, "
                "curve=1..8, attack_curve=1..8, detection='RMS'|'Peak', separation=-100 mono..100 wide), crossovers(120, 5000) or "
                "crossovers() to read, compression('low', False) = COMP OFF, setup(low_cut=Hz, lookahead=ms, lmh_mix=%, "
                "linear_phase=bool, low_slope=12|24, high_slope=12|24), mapping(); no threshold/ratio: they are the "
                "curve in its window, drive it with pre or load a preset")

    # ---- names ----
    def _roles(self) -> tuple[dict, dict]:
        """{(band, control): row} for what is unambiguous, {(band, control): [names]} for what several claim."""
        claims: dict[tuple[str, str], list[dict]] = {}
        for row in self.params():
            r = EXACT.get(row["name"].strip().lower()) or role(row["name"], row["display"])
            if r:
                claims.setdefault(r, []).append(row)
        return ({r: rows[0] for r, rows in claims.items() if len(rows) == 1},
                {r: [x["name"] for x in rows] for r, rows in claims.items() if len(rows) > 1})

    def mapping(self) -> dict:
        """Which of FL's parameters FLLink takes for which control. "ambiguous" and "missing" controls are never set."""
        found, double = self._roles()
        out: dict = {"found": {}, "ambiguous": {}, "missing": []}
        for (band, key), row in found.items():
            out["found"][f"{band}.{key}" if band else key] = {"name": row["name"], "display": row["display"]}
        for (band, key), names in double.items():
            out["ambiguous"][f"{band}.{key}" if band else key] = names
        switches = ("comp_off", "comp_on", "state")                       # one of them is enough
        want = [("", k) for k in ("low_crossover", "high_crossover", *GLOBAL)]
        want += [(b, k) for b in BANDS for k in CONTROLS if k not in switches]
        out["missing"] = [f"{b}.{k}" if b else k for b, k in want if (b, k) not in found and (b, k) not in double]
        out["missing"] += [f"{b}.compression switch" for b in BANDS if not any((b, k) in found for k in switches)]
        used = {row["name"] for row in found.values()} | {n for names in double.values() for n in names}
        out["unassigned"] = [n for n in self.names() if n not in used][:80]
        return out

    def _pick(self, band: str, key: str, unit: str | None = None, roles=None) -> dict:
        found, double = roles or self._roles()
        if key in _NOT_IN_26 and any((b, "pre") in found for b in BANDS) and (band, key) not in found:
            raise ValueError(f"Maximus in this FL has no parameter for {_NOT_IN_26[key]} (FL 26.1 offers none): not set")
        if (band, key) in double:
            raise ValueError(f"several parameters fit, none is set: {double[band, key]}")
        if (band, key) not in found:
            raise ValueError("no parameter name says this clearly. mapping() shows what FL offers; "
                             "fx.set(name, value) sets one by its own name")
        row = found[band, key]
        if unit and _unit(row["display"]) != unit:
            raise ValueError(f"{row['name']!r} shows {row['display']!r}, not a value in {unit}: not set")
        return row

    def _note(self, label: str, action) -> bool:
        """Run one setting; what FL shows goes to .report, what fails to .problems."""
        self.report.pop(label, None)
        self.problems.pop(label, None)
        try:
            self.report[label] = action()
            return True
        except ValueError as e:
            self.problems[label] = str(e)
            return False

    def _put(self, row: dict, key: str, unit: str | None, value) -> str:
        """Set one assigned parameter and say what FL shows."""
        name = row["name"]
        if isinstance(value, str):
            got = self.set(name, value)
        elif key == "separation":
            # the manual: left separates, the middle is off, right merges
            before = self._raw(self._index(name))
            got = self.set(name, 0.5 - value / 200)
            wrong = "merged" if value > 0 else "separated" if value < 0 else None
            if wrong and wrong in (got["display"] or "").lower():
                self.set(name, before)
                raise ValueError(f"FL shows {got['display']!r}, the opposite direction; set back")
        elif key in ("solo", "linear_phase"):
            return self._switch(row, bool(value))
        elif key in ("curve", "attack_curve", "low_slope", "high_slope"):
            got = self._choose(row, value)
        elif unit:
            got = self.set(name, f"{value:g} {unit}")
        else:
            raise ValueError("its unit is unknown: pass the text FL shows, or use fx.set(name, 0..1)")
        return f"{got['display'] or format(got['value'], '.3f')} [{name}]"

    def _choose(self, row: dict, number: float) -> dict:
        """A choice whose text holds this number ("24 dB", "Curve 3"), checked afterwards."""
        before = self._raw(self._index(row["name"]))
        for text in (f"{number:g}", f"{number:g} dB", f"{number:g} dB/oct", f"Curve {number:g}"):
            try:
                got = self.set(row["name"], text)
            except ValueError:
                continue
            if re.findall(r"\d+(?:\.\d+)?", got["display"] or "")[:1] == [f"{number:g}"]:
                return got
        self.set(row["name"], before)
        raise ValueError(f"{row['name']!r} shows {row['display']!r} and has no setting {number:g}: not set")

    def _switch(self, row: dict, on: bool) -> str:
        """An On/Off parameter; nothing changes unless FL shows it as one."""
        shown = _text(row["display"])
        if shown not in _ON | _OFF:
            raise ValueError(f"{row['name']!r} shows {row['display']!r}, not On or Off: not set")
        if (shown in _ON) != on:
            before = self._raw(self._index(row["name"]))
            got = self.set(row["name"], 1.0 if on else 0.0)
            if _text(got["display"]) not in (_ON if on else _OFF):
                self.set(row["name"], before)
                raise ValueError(f"FL shows {got['display']!r} after switching {row['name']!r}; set back")
            row = got
        return f"{row['display']} [{row['name']}]"

    # ---- setting ----
    def band(self, band: str, **values) -> Maximus:
        """Controls of one band in real units; None is skipped. attack, release, release2 and sustain in ms, pre and
        post in dB, curve (release curve) and attack_curve (attack / release 2 curve) 1 to 8, detection "Peak" or "RMS"
        (FL: sustain mode), separation -100 (mono) to 100 (wide), solo
        True/False; saturation and ceiling as the text FL shows."""
        if band not in BANDS:
            raise ValueError(f"band is one of {BANDS}")
        allowed = set(CONTROLS) - {"comp_off", "comp_on", "state"}
        if unknown := set(values) - allowed:
            raise TypeError(f"Maximus' bands have no {sorted(unknown)}. Known: {sorted(allowed)}. Threshold and ratio "
                            "are points of the curve in its window, not parameters: drive it with pre, or load a preset.")
        for key, (lo, hi) in {"separation": (-100, 100), "curve": (1, 8), "attack_curve": (1, 8)}.items():
            if isinstance(v := values.get(key), (int, float)) and not lo <= v <= hi:
                raise ValueError(f"{key} is {lo} to {hi}")
        roles = self._roles()
        for key, value in values.items():
            if value is not None:
                unit = CONTROLS[key][1]
                self._note(f"{band}.{key}", lambda k=key, u=unit, v=value: self._put(self._pick(band, k, u, roles), k, u, v))
        return self

    def setup(self, **values) -> Maximus:
        """low_cut (Hz), lookahead (ms, LMH DEL), lmh_mix (%), linear_phase (bool), low_slope and high_slope (12 or 24
        dB per octave)."""
        if unknown := set(values) - set(GLOBAL):
            raise TypeError(f"Maximus has no {sorted(unknown)}. Known: {sorted(GLOBAL)}; per band: band('low', pre=3)")
        roles = self._roles()
        for key, value in values.items():
            if value is not None:
                unit = GLOBAL[key][1]
                self._note(key, lambda k=key, u=unit, v=value: self._put(self._pick("", k, u, roles), k, u, v))
        return self

    def crossovers(self, low: float | None = None, high: float | None = None):
        """crossovers(120, 5000) sets where LOW ends and HIGH begins, in Hz, and returns the plug-in. crossovers()
        reads both: (low, high), or None if FL does not show them clearly as frequencies."""
        roles = self._roles()
        rows, why = {}, {}
        for side in ("low", "high"):
            try:
                rows[side] = self._pick("", f"{side}_crossover", "hz", roles)
            except ValueError as e:
                why[side] = str(e)
        now = {s: parse_value(r["display"])[0] for s, r in rows.items()}
        if low is None and high is None:
            return (now["low"], now["high"]) if len(now) == 2 and 20 < now["low"] < now["high"] < 20000 else None
        want = {s: float(v) for s, v in (("low", low), ("high", high)) if v is not None}
        lo, hi = want.get("low", now.get("low")), want.get("high", now.get("high"))
        if any(not 20 < v < 20000 for v in want.values()) or (lo is not None and hi is not None and lo >= hi):
            raise ValueError(f"The crossovers are {lo} and {hi} Hz: they need 20 < low < high < 20000.")
        up = "high" in now and "low" in want and want["low"] >= now["high"]
        for side in sorted(want, reverse=not up):             # never let the two cross on the way
            def action(side=side):
                if side in why:
                    raise ValueError(why[side])
                return self._put(rows[side], "crossover", "hz", want[side])
            self._note(f"{side}_crossover", action)
        for side in want:                                     # setting one may have moved the other
            label = f"{side}_crossover"
            if label in self.report:
                shown = self.get(rows[side]["name"])["display"]
                got = parse_value(shown)
                if not got or abs(got[0] - want[side]) > max(3, 0.05 * want[side]):
                    self.report.pop(label)
                    self.problems[label] = f"FL shows {shown!r} instead of {want[side]:g} Hz"
        return self

    # ---- compression on and off ----
    def _off_value(self, band: str, roles) -> tuple[str, float, float] | None:
        """(parameter, raw value with the compression off, raw value with it on); None if it is off already, or the
        band is muted or off. Changes nothing."""
        found, double = roles
        for key, off in (("comp_off", True), ("comp_on", False)):
            if (band, key) in found or (band, key) in double:
                row = self._pick(band, key, roles=roles)
                shown = _text(row["display"])
                if shown not in _ON | _OFF:
                    raise ValueError(f"{row['name']!r} shows {row['display']!r}, not On or Off")
                return None if (shown in _ON) == off else (row["name"], float(off), row["value"])
        row = self._pick(band, "state", roles=roles)
        if _text(row["display"]) != "on":
            if _text(row["display"]) in _STATES - {"solo"}:
                return None
            raise ValueError(f"{row['name']!r} shows {row['display']!r}; FLLink cannot tell whether the band compresses")
        before = self._raw(self._index(row["name"]))
        try:
            for text in ("Comp off", "COMP. OFF", "Compression off"):
                try:
                    got = self.set(row["name"], text)
                except ValueError:
                    continue
                if _text(got["display"]) in ("compoff", "compressionoff"):
                    return row["name"], got["value"], row["value"]
        finally:
            self.set(row["name"], before)
        raise ValueError(f"{row['name']!r} has no setting called COMP OFF")

    def compression_off(self) -> dict[str, float]:
        """{parameter: value} that turns the compression of every compressing band off and leaves gain and saturation
        on, for fl.dynamics(off="compression"). Changes nothing. ValueError if one band's switch is not clear."""
        roles, out, bad = self._roles(), {}, {}
        for band in BANDS:
            try:
                got = self._off_value(band, roles)
            except ValueError as e:
                bad[band] = str(e)
                continue
            if got:
                out[got[0]] = got[1]
        if bad:
            raise ValueError(f"Maximus' COMP OFF is not clear for {bad}. fx.mapping() shows FL's names.")
        return out

    def compression(self, band: str = "all", on: bool = True) -> Maximus:
        """compression("low", False) is COMP OFF: the band stops compressing, its gain and saturation stay. A muted
        band stays muted."""
        if band != "all" and band not in BANDS:
            raise ValueError(f"band is 'all' or one of {BANDS}")
        roles = self._roles()
        for b in BANDS if band == "all" else (band,):
            self._note(f"{b}.compression", lambda b=b: self._compress(b, on, roles))
        return self

    def _compress(self, band: str, on: bool, roles) -> str:
        found, _ = roles
        if not on:
            got = self._off_value(band, roles)
            if got is None:
                return "already off"
            return f"off: {self.set(got[0], got[1])['display']} [{got[0]}]"
        for key, value in (("comp_off", False), ("comp_on", True)):
            if (band, key) in found:
                return self._switch(found[band, key], value)
        row = self._pick(band, "state", roles=roles)
        if _text(row["display"]) == "on":
            return f"already on [{row['name']}]"
        if _text(row["display"]) not in ("compoff", "compressionoff"):
            raise ValueError(f"the band shows {row['display']!r}, not COMP OFF: left alone")
        return f"on: {self.set(row['name'], 'On')['display']} [{row['name']}]"


def command(track, low=None, mid=None, high=None, master=None, crossovers=None, preset=None, mix=None, new=False,
            **values) -> Maximus:
    """t.maximus(...): the track's last Maximus, or a new one. See EffectCommands.maximus."""
    if mix is not None and not 0 <= mix <= 1:
        raise ValueError("mix is the slot's share from 0 to 1")
    if crossovers is not None and len(crossovers) != 2:
        raise ValueError("crossovers are two frequencies in Hz: (120, 5000)")
    bands = {k: v for k, v in (("low", low), ("mid", mid), ("high", high), ("master", master)) if v}
    if unknown := set(values) - set(GLOBAL):                          # a typo must not load a plug-in first
        raise TypeError(f"maximus does not know {sorted(unknown)}. Possible: {sorted(GLOBAL)}, low=, mid=, high=, master=")
    same = [] if new or preset else [f for f in track.fx if f.plugin.lower() == "maximus"]
    fx = same[-1] if same else track.add("Maximus", preset=preset)
    if not isinstance(fx, Maximus):
        raise ValueError(f"FL names the loaded plug-in {fx.plugin!r}, not 'Maximus'.")
    fx.added = not same
    if mix is not None or same:
        fx.mix(1.0 if mix is None else mix)
    if crossovers is not None:
        fx.crossovers(*crossovers)
    fx.setup(**values)
    for name, controls in bands.items():
        controls = dict(controls)
        on = controls.pop("compression", None)
        fx.band(name, **controls)
        if on is not None:
            fx.compression(name, on)
    return fx
