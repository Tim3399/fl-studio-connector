"""Fruity Limiter in real units."""
from __future__ import annotations

from ..effects import SPECS
from ..sdk import Effect
from . import register


@register
class Limiter(Effect):
    plugin = "Fruity Limiter"
    spec = SPECS["limiter"]
    commands = ("ceiling(db) sample-peak ceiling (leave about 1 dB for true peak), gain(db), attack(ms), release(ms), "
                "compressor(threshold=db, ratio=x, attack=ms, release=ms); or setup(ceiling=-1, gain=2, ...)")

    def ceiling(self, db: float) -> "Limiter":
        return self.setup(ceiling=db)

    def gain(self, db: float) -> "Limiter":
        return self.setup(gain=db)

    def attack(self, ms: float) -> "Limiter":
        return self.setup(attack=ms)

    def release(self, ms: float) -> "Limiter":
        return self.setup(release=ms)

    def compressor(self, threshold: float | None = None, ratio: "float | str | None" = None,
                   attack: float | None = None, release: float | None = None) -> "Limiter":
        """The limiter's compressor section (its COMP page)."""
        return self.setup(comp_threshold=threshold, comp_ratio=ratio, comp_attack=attack, comp_release=release)
