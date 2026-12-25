"""FL plug-in name -> FLLink's class for it. Its own module, so that the plug-in modules register themselves without
importing the package that loads them (CodeQL: cyclic import)."""
from __future__ import annotations

REGISTRY: dict[str, type] = {}


def register(cls: type) -> type:
    REGISTRY[cls.plugin.lower()] = cls
    return cls
