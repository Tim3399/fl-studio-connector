"""Plug-in classes: one per FL plug-in that FLLink knows well, the base class Effect for every other one.

Effect (in fllink.fx.base) works for any plug-in: slot, mix, bypass, params(), get() and set() by parameter name.
A class here adds commands in real units for one plug-in, such as ParametricEQ2.band(3, freq=250, gain=-2, q=1.2)
or Limiter.ceiling(-1). REGISTRY maps FL's plug-in name to its class; wrap() picks the class for a slot.
To add one: a module in this package with a subclass of Effect, decorated with @register.
"""
from __future__ import annotations

REGISTRY: dict[str, type] = {}


def register(cls: type) -> type:
    REGISTRY[cls.plugin.lower()] = cls
    return cls


_loaded = False


def _load() -> None:
    global _loaded
    if not _loaded:
        from . import (compressor, gross_beat, limiter, maximus, multiband,  # noqa: F401  (they register themselves)
                       parametric_eq2, pitcher, soundgoodizer)
        _loaded = True


def wrap(fl, track, slot: int, name: str):
    """The object for the plug-in in this slot: its own class if FLLink knows it, else the base class Effect."""
    from .base import Effect
    _load()
    return REGISTRY.get(name.lower(), Effect)(fl, track, slot, name)


def known() -> dict[str, str]:
    """Plug-in name -> the commands its class adds, for the model's guide."""
    _load()
    return {name: cls.commands for name, cls in REGISTRY.items()}
