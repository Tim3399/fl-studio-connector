"""Skills: commands on `fl` that do a whole job in one call, built from the basic commands. fl.style() is one.

To add a skill: a module here with a class <Name>Commands whose methods become commands on `fl`, then add that
class to SkillCommands below. Keep the logic in plain functions of the module, so it can be tested without FL.
"""
from __future__ import annotations

from .deess import DeessCommands
from .newtone import TuningCommands
from .reference import ReferenceCommands
from .style import StyleCommands


class SkillCommands(StyleCommands, TuningCommands, DeessCommands, ReferenceCommands):
    """Every skill's commands. fllink.sdk.FL inherits them."""


__all__ = ["DeessCommands", "ReferenceCommands", "SkillCommands", "StyleCommands", "TuningCommands"]
