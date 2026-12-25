"""fl.style() lives in fllink.skills.style. This module keeps the old import path valid."""
from .skills.style import GROUPS, THEME, StyleCommands, classify, plan, styled_name, theme

__all__ = ["GROUPS", "THEME", "StyleCommands", "classify", "plan", "styled_name", "theme"]
