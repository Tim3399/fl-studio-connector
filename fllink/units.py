"""Units FL does not name: how FL's pattern length counts (beats or 16th steps). Its own module, so that arrange.py
and songplan.py both use it without importing each other."""
from __future__ import annotations

import struct

from . import score


def length_unit(fl) -> tuple[int, str]:
    """(FL's pattern length units per beat, how FLLink knows). FL's manual says beats (1); FLLink 0.6 took 16th steps
    (4). An unused pattern has FL's default length of one bar, and a pattern without a length of its own ends with the
    bar of its last note, so reading them tells. Reads only. If they say nothing, the manual counts."""
    known = getattr(fl, "_pattern_unit", None)
    if known is None:
        b, i = fl.bridge, fl.info()
        bar = i["ppb"] / i["ppq"]                                  # beats
        used = {p for p, _, _ in b.call("link.project")["patterns"]}
        free = [p for p in range(b.call("patterns.patternMax"), 0, -1) if p not in used][:3]
        read = b.batch([("patterns.getPatternLength", [p]) for p in free]) if free else []
        found = {{4: 1, bar: 1, 16: 4, 4 * bar: 4}.get(n) for n in read}
        how = "an unused pattern"
        if len(found) != 1 or None in found:
            found, how = _units_from_file(fl, used, bar), "patterns of the saved project"
        if len(found) != 1:
            return 1, f"beats by FL's manual; not provable here (unused patterns read {read})"
        unit = found.pop()
        known = fl._pattern_unit = (unit, f"{'beats' if unit == 1 else '16th steps'}, seen on {how}")
    return known


def _units_from_file(fl, used: set, bar: float) -> set:
    try:
        song = score.read_flp(fl._project_file()[0])
    except (OSError, ValueError, IndexError, struct.error):
        return set()
    ends = {n: max(x[0] + x[2] for x in p["notes"]) / song.ppq for n, p in song.patterns.items()
            if p["notes"] and n in used}
    sizes = fl.bridge.batch([("patterns.getPatternLength", [n]) for n in ends]) if ends else []
    return {unit for end, size in zip(ends.values(), sizes) for unit in (1, 4) if size == -(-end // bar) * bar * unit}
