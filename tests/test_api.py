"""The public API is frozen in tests/public_api.json: `import fllink`, every module path, every public function,
class and method with its parameter names, and the `fllink` command with its subcommands and options.

Models and users write code against these names, so a refactoring must not remove or rename any of them.
Adding is fine: new names and new optional parameters pass. After adding, refresh the file with

    FLLINK_API_UPDATE=1 python -m pytest tests/test_api.py

The refresh keeps old paths that still work (a name that moved and is re-exported) and drops what is gone, so an
intended removal or rename needs the same refresh, and belongs in the pull request's description.
"""
import argparse
import importlib
import inspect
import json
import os
import pkgutil
from pathlib import Path

import pytest

import fllink

SNAPSHOT = Path(__file__).with_name("public_api.json")
SKIP = ("fllink.fl_script",)                    # runs inside FL's own Python, imports FL's modules


def _params(obj) -> list[str] | None:
    try:
        found = inspect.signature(obj).parameters.values()
    except (TypeError, ValueError):
        return None
    return [("*" if p.kind is p.VAR_POSITIONAL else "**" if p.kind is p.VAR_KEYWORD else "") + p.name
            + ("" if p.default is p.empty else "=") for p in found if p.name not in ("self", "cls")]


def _modules() -> list[str]:
    names = ["fllink"]
    for m in pkgutil.walk_packages(fllink.__path__, "fllink."):
        if not m.name.startswith(SKIP) and not m.name.rsplit(".", 1)[-1].startswith("_"):
            names.append(m.name)
    return sorted(names)


def _python_api() -> dict:
    api = {}
    for name in _modules():
        module = importlib.import_module(name)
        api[name] = None
        for attr, obj in vars(module).items():
            if attr.startswith("_") or getattr(obj, "__module__", None) != name:
                continue
            if inspect.isclass(obj):
                api[f"{name}.{attr}"] = None
                for member in dir(obj):
                    value = inspect.getattr_static(obj, member)
                    if member.startswith("_") or not str(getattr(value, "__module__", "") or
                                                         getattr(getattr(value, "__func__", None), "__module__", "") or
                                                         getattr(getattr(value, "fget", None), "__module__", "")
                                                         ).startswith("fllink"):
                        continue
                    api[f"{name}.{attr}.{member}"] = None if isinstance(value, property) else _params(getattr(obj, member))
            elif inspect.isfunction(obj):
                api[f"{name}.{attr}"] = _params(obj)
    api["fllink.__all__"] = sorted(fllink.__all__)
    return api


def _cli_api(monkeypatch) -> dict:
    class Stop(Exception):
        pass

    def grab(parser, *_a, **_k):
        raise Stop(parser)

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", grab)
    with pytest.raises(Stop) as stop:
        importlib.import_module("fllink.cli").main([])
    monkeypatch.undo()
    parser = stop.value.args[0]
    commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
    return {name: sorted(o for a in sub._actions for o in (a.option_strings or [a.dest]) if o not in ("-h", "--help"))
            for name, sub in commands.items()}


def _resolve(name: str):
    """The object behind a dotted name, also when it now lives in another module and is only re-exported here."""
    parts = name.split(".")
    for cut in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:cut]))
        except ImportError:
            continue
        for part in parts[cut:]:
            obj = getattr(obj, part)                       # AttributeError: the name is gone
        return obj
    raise AttributeError(name)


def _missing(old: list | None, new: list | None) -> str | None:
    """Why the parameters `new` break callers written for `old`, else None."""
    if old is None or new is None:
        return None if old == new or old is None else "is no longer callable"
    plain = lambda xs: [x.rstrip("=") for x in xs]
    kept = [p for p in plain(new) if p in plain(old)]
    if kept != plain(old):
        return f"parameters changed from ({', '.join(old)}) to ({', '.join(new)})"
    added = [p for p in new if p.rstrip("=") not in plain(old) and not p.endswith("=") and not p.startswith("*")]
    return f"new required parameters {added}" if added else None


def test_public_api_is_stable(monkeypatch):
    now = {"python": _python_api(), "cli": _cli_api(monkeypatch)}
    then = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.is_file() else {"python": {}, "cli": {}}
    if os.environ.get("FLLINK_API_UPDATE"):
        for name, old in then["python"].items():            # keep old paths that are re-exports now
            if name not in now["python"]:
                try:
                    _resolve(name)
                except AttributeError:
                    continue
                now["python"][name] = old
        SNAPSHOT.write_text(json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        then = now
    broken = []
    for name, old in then["python"].items():
        if name == "fllink.__all__":
            broken += [f"fllink.__all__ lost {x}" for x in old if x not in now["python"][name]]
            continue
        if name in now["python"]:
            new = now["python"][name]
        else:                                               # moved: fine while the old name still leads to it
            try:
                new = None if old is None else _params(_resolve(name))
            except AttributeError:
                broken.append(f"{name} is gone")
                continue
        if why := _missing(old, new):
            broken.append(f"{name}: {why}")
    for command, old in then["cli"].items():
        if command not in now["cli"]:
            broken.append(f"`fllink {command}` is gone")
        else:
            broken += [f"`fllink {command}` lost {o}" for o in old if o not in now["cli"][command]]
    assert not broken, "Public API changed:\n  " + "\n  ".join(broken) + "\nSee the top of tests/test_api.py."


def test_the_check_notices_a_break():
    assert _missing(["bars=", "solo="], ["bars=", "solo=", "hear="]) is None           # a new optional parameter
    assert _missing(["bars="], ["bars=", "hear"])                                       # a new required one
    assert _missing(["bars=", "solo="], ["solo=", "bars="])                             # reordered
    assert _missing(["bars="], ["range="])                                              # renamed
    assert _missing(["x"], None)
    assert _params(_resolve("fllink.sdk.FL.listen"))[0] == "bars="                      # a re-exported name resolves
    with pytest.raises(AttributeError): _resolve("fllink.sdk.FL.no_such_command")
