"""Fruity Compressor in real units."""
from __future__ import annotations

from ..effects import SPECS
from ..sdk import Effect
from . import register


@register
class Compressor(Effect):
    plugin = "Fruity Compressor"
    spec = SPECS["compressor"]
    commands = ("threshold(db), ratio(x) for x:1, attack(ms), release(ms), gain(db) make-up, "
                "knee('Hard'|'Medium'|'Soft'); or setup(threshold=-18, ratio=4, ...)")

    def threshold(self, db: float) -> "Compressor":
        return self.setup(threshold=db)

    def ratio(self, x: float) -> "Compressor":
        return self.setup(ratio=x)

    def attack(self, ms: float) -> "Compressor":
        return self.setup(attack=ms)

    def release(self, ms: float) -> "Compressor":
        return self.setup(release=ms)

    def gain(self, db: float) -> "Compressor":
        return self.setup(gain=db)

    def knee(self, kind: str) -> "Compressor":
        return self.setup(knee=kind)
