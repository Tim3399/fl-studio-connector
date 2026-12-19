"""Soundgoodizer: one-knob enhancer with four modes. Parameter names follow FL's manual, not yet checked live."""
from __future__ import annotations

from ..effects import SPECS
from ..sdk import Effect
from . import register


@register
class Soundgoodizer(Effect):
    plugin = "Soundgoodizer"
    spec = SPECS["soundgoodizer"]
    commands = "mode('A'|'B'|'C'|'D'), amount(0..100); or setup(mode='B', amount=40)"

    def mode(self, letter: str) -> "Soundgoodizer":
        if letter.upper() not in "ABCD" or len(letter) != 1:
            raise ValueError("mode is 'A', 'B', 'C' or 'D'")
        return self.setup(mode=letter.upper())

    def amount(self, percent: float) -> "Soundgoodizer":
        return self.setup(amount=percent)
