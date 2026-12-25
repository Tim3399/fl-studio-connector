"""Skills: commands on `fl` that do a whole job in one call, built from the basic commands. fl.style() is one.

To add a skill: a module here with a class <Name>Commands whose methods become commands on `fl`, then add that
class to SkillCommands below. Keep the logic in plain functions of the module, so it can be tested without FL.
"""
from __future__ import annotations

from .deess import DeessCommands
from .effect_ab import EffectCommands
from .newtone import TuningCommands
from .reference import ReferenceCommands
from .space import SpaceCommands
from .style import StyleCommands
from .vocals import VocalCommands


class SkillCommands(StyleCommands, TuningCommands, DeessCommands, ReferenceCommands, VocalCommands, SpaceCommands,
                    EffectCommands):
    """Every skill's commands. fllink.sdk.FL inherits them."""


__all__ = ["DeessCommands", "EffectCommands", "ReferenceCommands", "SkillCommands", "SpaceCommands", "StyleCommands",
           "TuningCommands", "VocalCommands"]
