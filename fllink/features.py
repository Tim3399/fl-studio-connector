"""What this FL offers to scripts, asked at run time: FL adds functions with new versions (swing, plug-in bypass),
and their names and arguments are not in the API stubs FLLink was written against. Nothing here guesses a
function into existence: FLLink looks it up in FL's own module listing (link.api) and checks every write by
reading it back."""
from __future__ import annotations

import re


def names(fl) -> dict[str, list[str]]:
    """{module: [public names]} of FL's script modules, once per session."""
    cache = getattr(fl, "_api_names", None)
    if cache is None:
        raw = fl.bridge.call("link.api", timeout=30)
        cache = {m: v for m, v in raw.items() if isinstance(v, list)}
        fl._api_names = cache
    return cache


def has(fl, name: str) -> bool:
    """has(fl, "mixer.setPluginMuteState")."""
    module, _, func = name.partition(".")
    return func in names(fl).get(module, [])


def find(fl, pattern: str, modules=("arrangement", "channels", "general", "mixer", "patterns", "playlist",
                                    "plugins", "transport")) -> list[str]:
    """Functions whose name matches the regex (case ignored), as "module.name"."""
    rx = re.compile(pattern, re.I)
    api = names(fl)
    return [f"{m}.{n}" for m in modules for n in api.get(m, []) if rx.search(n)]
