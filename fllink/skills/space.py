"""fl.space: how a track's reverbs and delays are set, read from FL: direct sound, wet level, slot mix, send levels,
predelay, decay and tempo sync apart from each other.

Works for any plug-in that reports parameters. They are sorted by the words in their names, and every value keeps the
name FL shows. What a plug-in does not report (EW Spaces II's loaded impulse response, for one) is listed as not shown,
never guessed from the slot mix. [Live untested.]
"""
from __future__ import annotations

import re

SPACE = ("reeverb", "reverb", "delay", "spaces", "convolver", "echo")
WORDS = {                                        # the first that fits takes the parameter
    "predelay": r"pre[ -]?delay", "sync": r"sync", "decay": r"decay|reverb time|\brt ?60\b", "direct": r"\bdry\b|\bdirect\b",
    "input": r"\binput\b", "early": r"\bearly\b", "wet": r"\bwet\b", "feedback": r"\bfeedback level\b|^feedback$",
    "delay_time": r"^(delay )?time\b|^delay$"}
NEEDED = {"reverb": ("direct", "wet", "predelay", "decay"), "delay": ("direct", "wet", "sync", "delay_time")}


def sort_names(rows: list[dict]) -> tuple[dict[str, dict[str, str]], list[str]]:
    """({what: {FL's name: display}}, names without a readable value) from Effect.params()."""
    out: dict[str, dict[str, str]] = {}
    silent = []
    for r in rows:
        name = r["name"].strip()
        what = next((k for k, words in WORDS.items() if re.search(words, name, re.I)), None)
        if what is None or name.lower().startswith("midi"):
            continue
        if (r["display"] or "").strip():
            out.setdefault(what, {})[name] = r["display"].strip()
        else:
            silent.append(name)
    return out, silent


def _zero(display: str) -> bool:
    text = display.replace(",", ".").replace("\u2212", "-").lower()
    m = re.search(r"-?\d+\.?\d*", text)
    if "inf" in text or "∞" in text:
        return True
    return bool(m) and "db" not in text and float(m[0]) == 0


def space(fl, track) -> dict:
    """See SpaceCommands.space."""
    t = fl.track(track)
    rows = {r["index"]: r for r in fl.bridge.call("link.scan", False, timeout=30)}
    sends = [{"track": r["name"], "index": n, "level": round(level, 3)} for n, r in rows.items()
             for d, level in r.get("sends", []) if d == t.index and n != t.index]
    heard = [s for s in sends if s["level"] > 0]
    effects, warnings = [], []
    for fx in t.fx:
        if not any(w in fx.plugin.lower() for w in SPACE):
            continue
        shown, silent = sort_names(fx.params())
        kind = "delay" if any(w in fx.plugin.lower() for w in ("delay", "echo")) else "reverb"
        mix = float(fl.bridge.call("mixer.getPluginMixLevel", t.index, fx.slot))
        missing = [k for k in NEEDED[kind] if k not in shown]
        row = {"slot": fx.slot, "plugin": fx.plugin, "slot_mix": round(mix, 3), **shown, "not_shown": missing}
        if silent:
            row["without_value"] = silent
        if "spaces" in fx.plugin.lower() or "convolver" in fx.plugin.lower():
            row["impulse_response"] = "FL does not tell scripts which one is loaded; look in the plug-in"
        effects.append(row)
        dry = shown.get("direct", {})
        if t.index and heard and mix > 0:
            if any(not _zero(d) for d in dry.values()):
                warnings.append(f"{fx.plugin} (slot {fx.slot}) lets direct sound through ({dry}) on a track that others send "
                                "to: if they also reach the master themselves, it is heard twice.")
            if mix < 1:
                warnings.append(f"{fx.plugin} (slot {fx.slot}) is at slot mix {mix:.2f} on a send track: the slot mix passes "
                                "the unprocessed sound beside it, whatever the plug-in's own dry level says.")
    return {"track": t.name, "sends_into_it": sends, "effects": effects, "warnings": warnings}


class SpaceCommands:
    def space(self, track) -> dict:
        """How the reverbs and delays of a track are set, without recording or changing anything. {"sends_into_it":
        tracks that send here with their level (0.8 is 0 dB), "effects": per plug-in "slot_mix", and apart from it what
        the plug-in itself shows: "direct", "wet", "early", "predelay", "decay", "delay_time", "sync", "feedback", each
        as {FL's parameter name: display}; "not_shown": what it does not report, "warnings"}. Never derive a reverb's
        name or time from the slot mix."""
        return space(self, track)
