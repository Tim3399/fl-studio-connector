"""Effect: any plug-in in a mixer slot. The classes for single plug-ins in this package build on it.

To add a plug-in class: a module here with a subclass of Effect, decorated with @register, and its name in
fllink/fx/__init__.py (_load).
"""
from __future__ import annotations

import itertools
import re
import time

from .specs import apply

from ..bridge import FLError

_NUMBER = re.compile(r"([-+]?(?:\d+\.?\d*|\.\d+|inf))\s*(k?)\s*(hz|ms|sec|s\b|db|%|:1)?", re.I)


def parse_value(text: str | None) -> tuple[float, str] | None:
    """'1.2 kHz' -> (1200, 'hz'), '0.5 s' -> (500, 'ms'), '-18.0dB' -> (-18, 'db')."""
    text = (text or "").replace(",", ".").replace("\u2212", "-").replace("∞", "inf")
    expand = re.match(r"\s*1\s*:\s*(\d+\.?\d*)\s*$", text)
    if expand and float(expand[1]) > 1:                       # an expander's "1:10.0" lies below "1.0:1"
        return 1 / float(expand[1]), ":1"
    m = _NUMBER.search(re.sub(r"\s*:\s*", ":", text))
    if not m:
        return None
    value, unit = float(m[1]) * (1000 if m[2] else 1), (m[3] or "").lower()
    return (value * 1000, "ms") if unit in ("s", "sec") else (value, unit)


def _alike(a: dict[int, float], b: dict[int, float]) -> bool:
    return a.keys() == b.keys() and all(abs(v - b[i]) <= 1e-3 for i, v in a.items())


class _DisplayLags(Exception):
    pass


class SlotMoved(FLError):
    """The effect is no longer in the slot it was found in. Nothing was written."""


class Effect:
    """Any plug-in in a mixer slot: slot, mix, bypass, params(), get() and set() by parameter name.
    Plug-ins FLLink knows well get a subclass in fllink.fx with commands in real units (fx.wrap picks it)."""
    spec = None                                               # an effects.Spec: setup() sets its controls by name
    commands = ""

    def __init__(self, fl, track, slot: int, plugin: str):      # an sdk.FL and its sdk.Track
        self.fl, self.track, self.slot, self.plugin = fl, track, slot, plugin
        self._names: list[tuple[int, str]] | None = None
        self._lags = False
        self._prints: dict[int, dict[int, float]] = {}        # settings of every effect of this name, if there are several
        self._checked = 0.0
        self.added = False                                    # filled in by the effect commands
        self.report: dict[str, str] = {}
        self.problems: dict[str, str] = {}

    def __repr__(self):
        text = f"<{self.plugin} on {self.track.name!r}, slot {self.slot}{', new' if self.added else ''}>"
        if self.report:
            text += f" set: {self.report}"
        if self.problems:
            text += f" NOT SET: {self.problems}"
        return text

    # ---- is this still the same effect? A slot number is not an effect: FL lets the user move them any time ----
    def _print(self, slot: int) -> dict[int, float]:
        """The first 300 parameters of a slot, to tell two instances of one plug-in apart."""
        return {r[0]: r[2] for r in self.fl.bridge.call("link.params", self.track.index, slot, 0, 300)["params"]}

    def remember(self) -> None:
        """Keep this effect's settings, so check_place() can tell it from another instance of the same plug-in."""
        self._prints = {self.slot: self._print(self.slot)}

    def check_place(self, within: float = 0.0) -> None:
        """Raise SlotMoved unless this effect still sits in its slot. Two instances of one plug-in that swapped places
        are told apart by their settings. within: skip it if the last check is at most so many seconds old."""
        if within and time.monotonic() - self._checked < within:
            return
        rack = {s["slot"]: s["plugin"] for s in self.fl.bridge.call("link.slots", self.track.index)}
        same = [s for s, name in rack.items() if name.lower() == self.plugin.lower()]
        where = None
        if self.slot not in same:
            where = f"it is now in slot {', '.join(map(str, same))}" if same else "it is gone"
        elif self._prints and len(same) > 1:
            mine, now = self._prints[self.slot], self._print(self.slot)
            if not _alike(mine, now):
                other = next((s for s in same if s != self.slot and _alike(mine, self._print(s))), None)
                if other is not None:
                    where = f"it changed places with the other {self.plugin}, now in slot {other}"
                self._prints[self.slot] = mine if other is not None else now    # else the user turned a knob
        if where:
            raise SlotMoved(f"{self.plugin} is no longer in slot {self.slot} of {self.track.name!r}: {where} (slots count "
                            f"from 0). The order is now {[rack[s] for s in sorted(rack)]}. FLLink wrote nothing. Take the "
                            "effect from t.fx again before the next change.")
        self._checked = time.monotonic()

    def _wrote(self, i: int, value: float) -> None:
        if self._prints:
            self._prints[self.slot][i] = value

    def names(self) -> list[str]:
        if self._names is None:
            self.params()
        return [n for _, n in self._names]

    def params(self, search: str = "") -> list[dict]:
        """Parameters as {name, value 0..1, display}. Many VSTs have hundreds: pass a search word."""
        rows, start, total = [], 0, 1
        while start < total:
            page = self.fl.bridge.call("link.params", self.track.index, self.slot, start, 300)
            rows, start, total = rows + page["params"], start + 300, page["total"]
        self._names = [(r[0], r[1]) for r in rows]
        return [{"name": n, "value": round(v, 4), "display": d} for _, n, v, d in rows if search.lower() in n.lower()]

    def _index(self, name: str) -> int:
        if self._names is None:
            self.params()
        exact = [i for i, n in self._names if n.lower() == name.lower()]
        near = [(i, n) for i, n in self._names if name.lower() in n.lower()]
        if exact:
            return exact[0]
        if len(near) == 1:
            return near[0][0]
        raise ValueError(f"Parameter {name!r} in {self.plugin} " +
                         (f"is ambiguous: {[n for _, n in near][:20]}" if near else "does not exist. params() lists all."))

    def _read(self, i: int) -> dict:
        _, name, value, display = self.fl.bridge.call("link.param", i, self.track.index, self.slot)
        return {"name": name, "value": round(value, 4), "display": display}

    def _raw(self, i: int) -> float:
        """The value as FL gives it, for putting it back later (_read rounds)."""
        return self.fl.bridge.call("link.param", i, self.track.index, self.slot)[2]

    def _state(self) -> dict:
        """Mix and every parameter, unrounded, for _put_back()."""
        rows, start, total = [], 0, 1
        while start < total:
            page = self.fl.bridge.call("link.params", self.track.index, self.slot, start, 300)
            rows, start, total = rows + page["params"], start + 300, page["total"]
        return {"mix": self.fl.bridge.call("mixer.getPluginMixLevel", self.track.index, self.slot),
                "params": [(r[0], r[2]) for r in rows]}

    def _put_back(self, state: dict) -> None:
        self.check_place()
        now, t, s = dict(self._state()["params"]), self.track.index, self.slot
        ops = [("plugins.setParamValue", [v, i, t, s, 0, False]) for i, v in state["params"] if now.get(i) != v]
        ops.append(("mixer.setPluginMixLevel", [t, s, state["mix"]]))
        for n in range(0, len(ops), 100):
            self.fl.bridge.batch(ops[n: n + 100])
        if self._prints:
            self.remember()

    def _write(self, i: int, value: float) -> dict:
        self.check_place(within=0.3)
        self.fl.bridge.call("plugins.setParamValue", float(value), i, self.track.index, self.slot, 0, False)
        self._wrote(i, float(value))
        return self._read(i)

    def get(self, name: str) -> dict:
        return self._read(self._index(name))

    def set(self, name: str, value: float | str) -> dict:
        """set("Threshold", 0.4) writes the raw 0..1 value. set("Threshold", "-18 dB") and
        set("Type", "Low pass") search for the setting whose display matches."""
        i = self._index(name)
        if not isinstance(value, str):
            if not 0 <= value <= 1:
                raise ValueError(f"Raw values are between 0 and 1. Real units as text: set({name!r}, '{value} dB')")
            return self._write(i, value)
        before = self._raw(i)
        try:
            if not self._lags:
                try:
                    return self._search(i, value, fast=True)
                except _DisplayLags:
                    self._lags = True
            return self._search(i, value, fast=False)
        except BaseException:                                  # Ctrl+C too: never leave a probe value behind
            self._write(i, before)
            raise

    def _probe(self, i: int, values: list[float], fast: bool) -> list[str]:
        """What the plugin displays at each raw value."""
        if not fast:
            return [self._write(i, v)["display"] or "" for v in values]
        self.check_place(within=0.3)
        ops = []
        for v in values:
            ops += [("plugins.setParamValue", [v, i, self.track.index, self.slot, 0, False]),
                    ("link.param", [i, self.track.index, self.slot])]
        shown = [row[3] or "" for row in self.fl.bridge.batch(ops)[1::2]]
        self._wrote(i, float(values[-1]))
        return shown

    def _search(self, i: int, wanted: str, fast: bool) -> dict:
        """Find the raw value whose display matches. Most plugins update their display within one FL
        callback (fast). If not, every step needs a callback of its own."""
        def finish(v, expected):
            row = self._write(i, v)
            if fast and (row["display"] or "") != expected:
                raise _DisplayLags
            return row

        target = parse_value(wanted)
        steps = 16 if target else 128
        xs = [n / steps for n in range(steps + 1)]
        texts = self._probe(i, xs, fast)
        if fast and len(set(texts)) == 1:
            raise _DisplayLags
        for want in (lambda t: t.strip().lower() == wanted.strip().lower(),
                     lambda t: target is None and wanted.strip().lower() in t.lower()):
            hits = [n for n, t in enumerate(texts) if want(t)]
            if hits:                                          # the middle of a choice's range is safest
                run = [n for n in hits if texts[n] == texts[hits[0]]]
                mid = hits[0] if target else run[len(run) // 2]
                return finish(xs[mid], texts[mid])
        if target is None:
            raise ValueError(f"No setting is called {wanted!r}. Seen: {list(dict.fromkeys(texts))[:40]}")

        def numbers(xs, texts):
            out = []
            for x, t in zip(xs, texts):
                p = parse_value(t)
                if p and (not p[1] or not target[1] or p[1] == target[1]):
                    out.append((x, p[0], t))
            return out

        points, goal = numbers(xs, texts), target[0]
        if len({p[1] for p in points}) < 2:
            raise ValueError(f"{self.plugin} does not show this value in {target[1] or 'numbers'} but as "
                             f"{texts[0]!r} to {texts[-1]!r}. Set the raw value 0..1 and adjust by measuring or listening.")
        low, high = min(p[1] for p in points), max(p[1] for p in points)
        if not low <= goal <= high:
            raise ValueError(f"{wanted} is outside {low:g} to {high:g}.")
        inner, rounds = (15, 4) if fast else (1, 14)
        best = min(points, key=lambda p: abs(p[1] - goal))
        for _ in range(rounds):
            if best[1] == goal:
                break
            pair = next(((p, q) for p, q in itertools.pairwise(points) if min(p[1], q[1]) <= goal <= max(p[1], q[1])), None)
            if pair is None:
                break
            (lo, *_), (hi, *_) = pair
            xs = [lo + (hi - lo) * n / (inner + 1) for n in range(1, inner + 1)]
            points = [pair[0], *numbers(xs, self._probe(i, xs, fast)), pair[1]]
            best = min([best, *points], key=lambda p: abs(p[1] - goal))
        return finish(best[0], best[2])

    def setup(self, **values) -> Effect:
        """Set controls of this plug-in's spec in real units, e.g. setup(threshold=-18, ratio=4). None is skipped.
        What FL now shows goes to .report, what it did not take to .problems; print() shows both."""
        if self.spec is None:
            raise TypeError(f"FLLink has no named controls for {self.plugin}: use params() and set().")
        unknown = set(values) - set(self.spec.controls)
        if unknown:
            raise TypeError(f"{self.plugin} has no {sorted(unknown)}. Known: {sorted(self.spec.controls)}")
        apply(self, self.spec, {k: v for k, v in values.items() if v is not None})
        return self

    def mix(self, level: float) -> None:
        """Dry/wet of the slot, 0..1."""
        self.check_place(within=0.3)
        self.fl.bridge.call("mixer.setPluginMixLevel", self.track.index, self.slot, float(level))

    def bypass(self) -> None:
        """FL scripts cannot remove a plugin. Mix 0 takes it out of the sound."""
        self.mix(0)

    def mute(self, on: bool = True) -> dict:
        """Take the slot out of the sound (on=True) or bring it back, through its mix knob: 0 for off, the mix from
        before mute() for on, both read back. FL 2026's mixer.setPluginMuteState / getPluginMuteState are NOT used:
        on TR (API 45) the getter returned 0 whatever the slot did, so FLLink could not check them.
        {"muted", "via", "mix", "checked"}; FLError when FL does not show the mix it should."""
        b, t, s = self.fl.bridge, self.track.index, self.slot
        cache = self.fl.__dict__.setdefault("_mix_before_mute", {})
        now = float(b.call("mixer.getPluginMixLevel", t, s))
        if on:
            if (t, s) not in cache:
                if now <= 0:
                    raise FLError(f"FL shows mix 0 for {self.plugin} (track {t}, slot {s + 1}): it is out of the sound "
                                  "already, or FL does not report its mix. FLLink changed nothing, because it could "
                                  "not put the mix back later.")
                cache[(t, s)] = now
            want = 0.0
        else:
            if (t, s) not in cache:
                return {"muted": now <= 0, "via": "mix", "mix": now, "checked": True,
                        "note": "FLLink did not mute this slot, so it left the mix alone."}
            want = cache[(t, s)]
        self.mix(want)
        for wait in (0.05, 0.1, 0.2, 0.4, 0.8):            # TR: read at once, FL still showed the old mix
            got = float(b.call("mixer.getPluginMixLevel", t, s))
            if abs(got - want) <= 0.01:
                break
            time.sleep(wait)
        if abs(got - want) > 0.01:
            raise FLError(f"FL shows mix {got:.2f} for {self.plugin} (track {t}, slot {s + 1}) instead of {want:.2f}.")
        if not on:
            cache.pop((t, s), None)
        return {"muted": bool(on), "via": "mix", "mix": round(got, 3), "checked": True}
