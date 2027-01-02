"""Fruity Parametric EQ 2: FLLink's EQ. Use it instead of the mixer track's built-in 3-band EQ (Tim's rule)."""
from __future__ import annotations

import math

from .specs import EQ_TYPES, _plain
from .base import Effect
from .registry import register

FIELDS = {"band", "type", "freq", "gain", "q", "order"}


@register
class ParametricEQ2(Effect):
    plugin = "Fruity Parametric EQ 2"
    commands = (f"band(n 1..7, type={'|'.join(EQ_TYPES)}, freq=Hz, gain=dB, q=0.1..20, order=1..8), "
                "bands([{...}, ...]) several at once, band_info(n) reads one back")

    def band(self, n: int, type: str | None = None, freq: float | None = None, gain: float | None = None,
             q: float | None = None, order: int | None = None) -> ParametricEQ2:
        """Set band n (1..7). Only the given values change. Returns the EQ; print() shows what FL now displays."""
        if not 1 <= n <= 7:
            raise ValueError("Fruity Parametric EQ 2 has bands 1 to 7.")
        if type is not None and type not in EQ_TYPES:
            raise ValueError(f"type must be one of {list(EQ_TYPES)}")

        def put(label, key, value):
            try:
                row = self.set(f"Band {n} {label}", value)
                self.report[f"{n} {key}"] = row["display"] or row["value"]
                return row
            except ValueError as e:
                self.problems[f"{n} {key}"] = str(e)

        if freq is not None:
            put("freq", "freq", f"{freq:g} Hz")
        if gain is not None:
            put("level", "gain", f"{gain:g} dB")
        if q is not None:
            put("width", "q", min(1.0, max(0.0, 0.5 - math.log2(q) / 8)))
            self.report[f"{n} q"] = f"Q {q:g}"
        if order is not None:
            put("order", "order", str(order))
        if type is not None:
            row = put("type", "type", EQ_TYPES[type] / 7)
            if row and row["display"] and _plain(type) not in _plain(row["display"]):
                self.problems[f"{n} type"] = f"FL shows {row['display']!r} instead of {type!r}"
        return self

    def bands(self, bands: list[dict]) -> ParametricEQ2:
        """[{"type": "high pass", "freq": 80, "order": 4}, {"freq": 300, "gain": -3, "q": 1.4}]. Without "band" a
        dict takes the next band not named elsewhere, and is a peaking band unless it says otherwise."""
        free = iter([b for b in range(1, 8) if b not in {x.get("band") for x in bands}])
        rows = []
        for b in bands:
            extra = set(b) - FIELDS
            kind = b.get("type", "peaking" if "band" not in b else None)
            if extra or (kind is not None and kind not in EQ_TYPES):
                raise ValueError(f"EQ band {b}: " + (f"unknown {sorted(extra)}" if extra else f"type must be one of {list(EQ_TYPES)}"))
            rows.append((b.get("band") or next(free, None), kind, b))
        if any(n is None or not 1 <= n <= 7 for n, _, _ in rows):
            raise ValueError("Fruity Parametric EQ 2 has bands 1 to 7.")
        for n, kind, b in rows:
            self.band(n, type=kind, **{k: v for k, v in b.items() if k in ("freq", "gain", "q", "order")})
        return self

    def band_info(self, n: int) -> dict:
        """What FL shows for band n: type, freq, gain, width, order."""
        return {key: self.get(f"Band {n} {label}")["display"]
                for key, label in (("type", "type"), ("freq", "freq"), ("gain", "level"), ("width", "width"), ("order", "order"))}
