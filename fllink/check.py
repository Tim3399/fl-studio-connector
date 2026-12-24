"""Look at a script before its first step runs: syntax, unknown names, FLLink commands, their arguments and types.

A script runs step by step against the open project, so a typo in line 10 used to show up after nine steps had already
changed something. find() reads the whole script first and executes nothing. Rules (HANDOFF rule 18):

- An error stops the script before its first step. So only what is certain to fail is an error. Everything FLLink
  cannot follow (a value from a function without a type, a name bound twice) counts as fine.
- What is only suspicious, or sits inside try/except, is a hint: the script runs and the hint is shown with the answer.
- The types come from FLLink's own classes and their annotations at run time, so there is no second list to maintain.
"""
from __future__ import annotations

import ast
import builtins
import difflib
import functools
import importlib.util
import inspect
import sys
import textwrap
import types
import typing
from dataclasses import dataclass
from pathlib import Path

REFUSED = "NOTHING RAN: "                      # the first words of every answer to a script that was not started
MAX_SHOWN = 12


@dataclass(frozen=True)
class Finding:
    line: int
    text: str
    error: bool = True


# ---- what FLLink knows about a value ----
@dataclass(frozen=True)
class Obj:
    """An instance of one of these classes. exact: no subclass possible. item: what a list holds."""
    classes: tuple
    exact: bool = True
    item: object = None

    @property
    def name(self) -> str:
        return self.classes[0].__name__


@dataclass(frozen=True)
class Method:
    """A command of an FLLink object that was named but not called yet; one function per class that may be meant."""
    functions: tuple                           # of (class, function)
    name: str


@dataclass(frozen=True)
class Module:
    module: types.ModuleType


PLAIN = (dict, list, tuple, str, int, float, bool)     # literals and return values whose methods are fixed
SCALAR = (str, int, float, bool)


def _from_fllink(thing) -> bool:
    """Is this class or function FLLink's own? What a script defines has __module__ None: its namespace has no name."""
    return str(getattr(thing, "__module__", None)).partition(".")[0] == "fllink"


def _ours(cls) -> bool:
    return isinstance(cls, type) and _from_fllink(cls)


@functools.cache
def _family(cls: type) -> tuple:
    """The class and its subclasses: t.fx holds an Effect, which may be a Limiter with commands of its own."""
    from . import fx
    fx._load()
    found, todo = [], [cls]
    while todo:
        c = todo.pop()
        if c not in found:
            found.append(c)
            todo += c.__subclasses__()
    return tuple(found)


@functools.cache
def _fields(cls: type) -> frozenset | None:
    """Names that instances get from code (self.x = ..., also x.y = ... on another object of the package). None: the
    source cannot be read, so nothing can be said about a missing name."""
    names = set()
    for c in cls.__mro__[:-1]:
        names |= set(getattr(c, "__annotations__", ()))
        try:
            tree = ast.parse(textwrap.dedent(inspect.getsource(c)))
        except (OSError, TypeError, SyntaxError):
            return None
        names |= _stored(tree)
    return frozenset(names | _set_from_outside())


def _stored(tree) -> set:
    return {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)}


@functools.cache
def _set_from_outside() -> frozenset:
    names = set()
    for file in Path(__file__).parent.rglob("*.py"):
        if "fl_script" not in file.parts:
            names |= {n.attr for n in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
                      if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)
                      and not (isinstance(n.value, ast.Name) and n.value.id == "self")}
    return frozenset(names)


@functools.cache
def _hints(what) -> dict:
    """Annotations as real types; {} if one of them cannot be resolved."""
    from . import arrange, audio, score, sdk
    known = {"Path": Path, "Clip": audio.Clip, "Multitrack": sdk.Multitrack, "Track": sdk.Track, "FL": sdk.FL,
             "Effect": sdk.Effect, "Pattern": arrange.Pattern, "Channel": arrange.Channel, "Notes": score.Notes}
    try:
        return typing.get_type_hints(what, localns=None if isinstance(what, type) else
                                     {**known, **getattr(what, "__globals__", {})})
    except Exception:
        return {}


def _members(hint) -> tuple:
    """int | None -> (int, NoneType)"""
    return typing.get_args(hint) if typing.get_origin(hint) in (typing.Union, types.UnionType) else (hint,)


def _from_hint(hint):
    """What a return annotation says about the value; None if FLLink cannot follow it further."""
    if hint is None:
        return None
    options = [m for m in _members(hint) if m is not type(None)]
    if len(options) != 1:
        return None
    base = typing.get_origin(options[0]) or options[0]
    args = typing.get_args(options[0])
    if _ours(base):
        return Obj((base,), exact=False)
    if base in (dict, list, str):              # int and float may be numpy numbers, which can do more
        return Obj((base,), item=_from_hint(args[0]) if base is list and args else None)
    return None


def _of_value(value):
    """What is known about a variable that already exists in the session."""
    cls = type(value)
    if isinstance(value, types.ModuleType):
        return Module(value)
    if inspect.isfunction(value) and _from_fllink(value):
        return Method(((None, value),), value.__name__)
    if _ours(cls) or cls in (dict, list, tuple, str):
        return Obj((cls,))
    return None


# ---- signatures ----
def _signature(fn) -> tuple[list, set | None]:
    """The parameters a caller may use, and for effect commands (t.reverb(...)) the names behind **values."""
    from .effects import SPECS
    params = list(inspect.signature(fn).parameters.values())
    params = [p for p in params if p.name not in ("self", "cls", "_kind")]
    more = None
    if fn.__name__ in SPECS and any(p.kind is p.VAR_KEYWORD for p in params):
        more = {*SPECS[fn.__name__].controls, "preset", "mix", "new"}
    return params, more


def _shown(fn, name: str) -> str:
    """volume(db=None, change=None): the right call, without annotations."""
    params, more = _signature(fn)
    parts = []
    for p in params:
        if p.kind is p.VAR_KEYWORD and more is not None:
            parts += [f"{n}=" for n in sorted(more)]
        else:
            star = "*" if p.kind is p.VAR_POSITIONAL else "**" if p.kind is p.VAR_KEYWORD else ""
            parts.append(star + p.name + ("" if p.default is p.empty else f"={p.default!r}"))
    return f"{name}({', '.join(parts)})"


def _accepts(value, hint) -> bool:
    """False only if the value cannot be what the command expects."""
    members = _members(hint)
    if not isinstance(value, Obj) or any(m is typing.Any or not isinstance(typing.get_origin(m) or m, type) for m in members):
        return True
    bases = {typing.get_origin(m) or m for m in members} - {type(None)}
    if not bases <= {*PLAIN, Path} or bool in bases:           # every value is true or false: see _odd_switch
        return True
    cls = value.classes[0]
    if cls in (list, tuple):
        return bool(bases & {list, tuple})
    if cls in (int, float, bool):
        return bool(bases & {int, float})
    if cls is str:
        return bool(bases & {str, Path})
    return cls in bases                                         # dict, or an FLLink object where a plain value belongs


def _words(hint) -> str:
    names = {"str": "text", "int": "a number", "float": "a number", "Path": "a path", "NoneType": "None",
             "dict": "a dict", "list": "a list", "tuple": "a tuple"}
    found = [(typing.get_origin(m) or m).__name__ for m in _members(hint)]
    return " or ".join(dict.fromkeys(names.get(n, n) for n in found))


def _what(value: Obj) -> str:
    return {"str": "text", "int": "a number", "float": "a number"}.get(value.name, f"a {value.name}")


def _near(name: str, names: list) -> list:
    """The one name that was probably meant, as a list of at most one."""
    return [n for n in names if n.lower() == name.lower()][:1] or difflib.get_close_matches(name, names, 1)


# ---- names ----
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.ListComp, ast.SetComp, ast.DictComp,
           ast.GeneratorExp)


def _binds(node) -> set:
    """Names this statement binds in its own scope."""
    names, todo = set(), [node]
    while todo:
        n = todo.pop()
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            names.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            names |= {(a.asname or a.name).split(".")[0] for a in n.names}
        elif isinstance(n, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and n.name:
            names.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            names.add(n.rest)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            names |= set(n.names)
        if isinstance(n, _SCOPES):
            if hasattr(n, "name"):
                names.add(n.name)
            # := inside a comprehension binds outside of it
            names |= {w.target.id for w in ast.walk(n) if isinstance(w, ast.NamedExpr)}
            continue
        todo += ast.iter_child_nodes(n)
    return names


class _Reader:
    def __init__(self, tree: ast.Module, env: dict):
        self.env, self.found = env, []
        self.inside_try = 0
        self.known = {k: _of_value(v) for k, v in env.items()}         # name -> what it holds, at this point
        self.scopes: list[dict] = []                                   # functions, lambdas, comprehensions
        self.all_bound = _binds(tree) | {n for g in ast.walk(tree) if isinstance(g, ast.Global) for n in g.names}
        self.globals = {n for g in ast.walk(tree) if isinstance(g, (ast.Global, ast.Nonlocal)) for n in g.names}
        words = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        star = any(a.name == "*" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names)
        self.names_open = star or bool(words & {"globals", "locals", "vars", "exec", "eval", "NameError"})
        self.imports_open = bool(attrs & {"path", "meta_path", "modules", "check_call", "run", "Popen"} and words & {"sys", "subprocess"})
        self.dotted = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names if "." in a.name}
        # names the script itself sets or asks for with hasattr/getattr: not FLLink's to judge
        self.attrs_open = _stored(tree) | {
            a.value for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id in ("hasattr", "getattr", "setattr") for a in n.args[1:2] if isinstance(a, ast.Constant)}
        tries = [n for n in ast.walk(tree) if isinstance(n, (ast.Try, ast.TryStar)) and n.handlers]
        own = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.calls_in_try = any(isinstance(n, ast.Name) and n.id in own for t in tries for n in ast.walk(t))
        # lists that the script fills itself may hold anything
        self.filled = {n.func.value.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                       and n.func.attr in ("append", "extend", "insert") and isinstance(n.func.value, ast.Name)}
        self.filled |= {n.value.id for n in ast.walk(tree) if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store)
                        and isinstance(n.value, ast.Name)}
        self.changes: list[tuple[int, str]] = []                       # (line, command) that changes the project

    def say(self, node, text: str, error: bool = True) -> None:
        self.found.append(Finding(node.lineno, text, error and not self.inside_try))

    # ---- statements, in the order they run ----
    def block(self, body) -> None:
        for s in body:
            self.statement(s)

    def forget(self, names) -> None:
        for n in names:
            (self.scopes[-1] if self.scopes else self.known)[n] = None

    def bind(self, target, value) -> None:
        if isinstance(target, ast.Name):
            if target.id in self.filled and isinstance(value, Obj):
                value = Obj(value.classes, value.exact)
            (self.scopes[-1] if self.scopes else self.known)[target.id] = None if target.id in self.globals else value
        else:
            self.forget(_binds(target))
            if not isinstance(target, (ast.Tuple, ast.List)):
                self.visit(target)                                     # x.attr = ..., x[i] = ...

    def statement(self, s) -> None:
        if isinstance(s, ast.Assign):
            value = self.visit(s.value)
            for t in s.targets:
                self.bind(t, value)
        elif isinstance(s, ast.AnnAssign):
            value = self.visit(s.value) if s.value else None
            self.bind(s.target, value)
        elif isinstance(s, ast.AugAssign):
            if isinstance(s.target, ast.Name):
                self.name(ast.copy_location(ast.Name(s.target.id, ast.Load()), s.target))
            self.visit(s.value)
            self.bind(s.target, None)
        elif isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in [*s.decorator_list, *s.args.defaults, *(d for d in s.args.kw_defaults if d)]:
                self.visit(d)
            self.forget([s.name])
            self.function(s.args, s.body)
        elif isinstance(s, ast.ClassDef):
            for d in [*s.decorator_list, *s.bases]:
                self.visit(d)
            self.forget([s.name])
            self.scopes.append({})
            self.block(s.body)
            self.scopes.pop()
        elif isinstance(s, (ast.Import, ast.ImportFrom)):
            self.imported(s)
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            row = self.item_of(self.visit(s.iter), s.iter)
            self.forget(_binds(s))                                     # the second round sees what the first one bound
            self.bind(s.target, row)
            self.block(s.body)
            self.block(s.orelse)
            self.forget(_binds(s))
        elif isinstance(s, ast.While):
            self.forget(_binds(s))
            self.visit(s.test)
            self.block(s.body)
            self.block(s.orelse)
            self.forget(_binds(s))
        elif isinstance(s, ast.If):
            self.main_guard(s)
            self.visit(s.test)
            before = dict(self.scopes[-1] if self.scopes else self.known)
            self.block(s.body)
            now = self.scopes[-1] if self.scopes else self.known
            after = dict(now)
            now.clear()
            now.update(before)
            self.block(s.orelse)
            now.update(after)
            self.forget(_binds(s))
        elif isinstance(s, (ast.Try, ast.TryStar)):
            self.inside_try += bool(s.handlers)
            self.block(s.body)
            self.inside_try -= bool(s.handlers)
            self.forget(_binds(s))
            for h in s.handlers:
                if h.type:
                    self.visit(h.type)
                self.forget(_binds(s))
                self.block(h.body)
            self.forget(_binds(s))
            self.block(s.orelse)
            self.forget(_binds(s))
            self.block(s.finalbody)
            self.forget(_binds(s))
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            quiet = any("suppress" in ast.dump(i.context_expr) or "raises" in ast.dump(i.context_expr) for i in s.items)
            self.inside_try += quiet
            for i in s.items:
                self.visit(i.context_expr)
                if i.optional_vars:
                    self.bind(i.optional_vars, None)
            self.block(s.body)
            self.inside_try -= quiet
            self.forget(_binds(s))
        elif isinstance(s, ast.Match):
            self.visit(s.subject)
            for c in s.cases:
                self.forget(_binds(s))
                if c.guard:
                    self.visit(c.guard)
                self.block(c.body)
            self.forget(_binds(s))
        elif isinstance(s, ast.Expr):
            value = self.visit(s.value)
            if isinstance(value, Method):
                self.say(s, f"{ast.unparse(s.value)} only names the command and does nothing. To run it: "
                            f"{_shown(value.functions[0][1], ast.unparse(s.value))}", error=False)
        else:
            for child in ast.iter_child_nodes(s):
                self.visit(child)

    def function(self, args, body) -> None:
        """A body runs later: it may use names bound further down, and names bound more than once are open."""
        every = [*args.posonlyargs, *args.args, *args.kwonlyargs, *(a for a in (args.vararg, args.kwarg) if a)]
        scope = dict.fromkeys([a.arg for a in every])
        for s in body if isinstance(body, list) else [body]:
            scope |= dict.fromkeys(_binds(s))
        before, self.known = self.known, {k: (v if k not in self.all_bound else None) for k, v in self.known.items()}
        self.known |= {k: None for k in self.all_bound if k not in self.known}
        self.scopes.append(scope)
        tries, self.inside_try = self.inside_try, int(self.calls_in_try)
        if isinstance(body, list):
            self.block(body)
        else:
            self.visit(body)
        self.inside_try = tries
        self.scopes.pop()
        self.known = before

    def main_guard(self, s: ast.If) -> None:
        t = s.test
        if isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == "__name__" \
                and "__name__" not in self.known and any(isinstance(c, ast.Constant) and c.value == "__main__" for c in t.comparators):
            self.say(s, 'FLLink does not run a script as "__main__", so nothing below this line runs. Remove the if.', error=False)

    def imported(self, s) -> None:
        for a in s.names:
            bound = (a.asname or a.name).split(".")[0]
            self.forget([bound])
            top = (s.module or "" if isinstance(s, ast.ImportFrom) else a.name).split(".")[0]
            if not top or getattr(s, "level", 0) or self.imports_open:
                continue
            if top not in sys.modules:
                try:
                    there = importlib.util.find_spec(top) is not None
                except (ImportError, ValueError):
                    there = True
                if not there:
                    self.say(s, f"The module {top!r} is not installed in FLLink's Python.")
            elif isinstance(s, ast.Import) and "." not in a.name:
                self.bind(ast.Name(bound, ast.Store()), Module(sys.modules[top]))

    # ---- expressions ----
    def visit(self, node):
        """Check everything inside and return what is known about the value (None: nothing)."""
        if node is None:
            return None
        fn = getattr(self, "on_" + type(node).__name__, None)
        if fn:
            return fn(node)
        for child in ast.iter_child_nodes(node):
            self.visit(child)
        return None

    def on_Constant(self, node):
        return Obj((type(node.value),)) if type(node.value) in SCALAR else None

    def on_JoinedStr(self, node):
        for v in node.values:
            self.visit(v)
        return Obj((str,))

    def on_UnaryOp(self, node):
        value = self.visit(node.operand)
        return value if isinstance(node.op, ast.USub) and isinstance(value, Obj) and value.classes[0] in (int, float) else None

    def _plain(self, node, cls):
        for child in ast.iter_child_nodes(node):
            self.visit(child)
        return Obj((cls,))

    def on_List(self, node): return self._plain(node, list)
    def on_Tuple(self, node): return self._plain(node, tuple)
    def on_Dict(self, node): return self._plain(node, dict)

    def on_NamedExpr(self, node):
        value = self.visit(node.value)
        for names in (self.known, *self.scopes):                       # it binds outside of a comprehension
            names[node.target.id] = None
        return value

    def on_Lambda(self, node):
        for d in [*node.args.defaults, *(d for d in node.args.kw_defaults if d)]:
            self.visit(d)
        self.function(node.args, node.body)

    def _comprehension(self, node, *parts):
        self.scopes.append({})
        for g in node.generators:
            row = self.item_of(self.visit(g.iter), g.iter)
            self.bind(g.target, row)
            for i in g.ifs:
                self.visit(i)
        values = [self.visit(p) for p in parts]
        self.scopes.pop()
        return values[0]

    def on_ListComp(self, node): return Obj((list,), item=self._comprehension(node, node.elt))
    def on_SetComp(self, node): self._comprehension(node, node.elt)
    def on_GeneratorExp(self, node): self._comprehension(node, node.elt)
    def on_DictComp(self, node): self._comprehension(node, node.key, node.value)

    def on_Name(self, node):
        return self.name(node)

    def name(self, node):
        if not isinstance(node.ctx, ast.Load):
            return None
        for scope in reversed(self.scopes):
            if node.id in scope:
                return scope[node.id]
        if node.id in self.known:
            return self.known[node.id]
        if hasattr(builtins, node.id):
            return None
        if self.names_open or node.id in self.globals or (self.scopes and node.id in self.all_bound):
            return None
        if node.id in self.all_bound:
            self.say(node, f"{node.id!r} is used here but gets its value only further down.",
                     error=not self.names_open)
        else:
            near = _near(node.id, [*self.known, *self.all_bound, *dir(builtins)])
            self.say(node, f"The name {node.id!r} is not defined, here or in an earlier script."
                           + (f" Did you mean {near[0]!r}?" if near else ""))
        return None

    def on_Attribute(self, node):
        base = self.visit(node.value)
        name = node.attr
        if not isinstance(node.ctx, ast.Load) or name.startswith("__") or name in self.attrs_open:
            return None
        if isinstance(base, Module):
            return self.module_attribute(node, base.module, name)
        if isinstance(base, Method):
            self.say(node, f"{ast.unparse(node.value)} is a command, call it first: "
                           f"{_shown(base.functions[0][1], ast.unparse(node.value))}.{name}")
            return None
        return self.attribute(node, base, name) if isinstance(base, Obj) else None

    def module_attribute(self, node, module, name):
        if hasattr(module, name):
            value = inspect.getattr_static(module, name, None)
            return Module(value) if isinstance(value, types.ModuleType) else None
        own = module.__name__
        if own.split(".")[0] in self.dotted or (hasattr(module, "__path__") and _is_submodule(own, name)):
            return None
        near = _near(name, dir(module))
        self.say(node, f"The module {own} has no {name!r}." + (f" Did you mean {near[0]!r}?" if near else ""))
        return None

    def attribute(self, node, base: Obj, name: str):
        cls = base.classes[0]
        if not _ours(cls):
            if not hasattr(cls, name):
                self.no_attribute(node, base, name)
            return None
        functions, kinds = [], []
        for c in (cls,) if base.exact else _family(cls):
            value = inspect.getattr_static(c, name, None)
            if isinstance(value, staticmethod):
                return None
            if inspect.isfunction(value):
                functions.append((c, value))
            elif isinstance(value, property):
                kinds.append(_from_hint(_hints(value.fget).get("return")) if inspect.isfunction(value.fget) else None)
            elif hasattr(c, name):
                return None
        if functions and not kinds:
            return Method(tuple(functions), name)
        if kinds:
            return kinds[0] if len(set(kinds)) == 1 and not functions else None
        for c in (cls,) if base.exact else _family(cls):
            fields = _fields(c)
            if fields is None or name in fields or hasattr(c, "__getattr__"):
                return _from_hint(_hints(cls).get(name))
        if base.exact and any(type(v) is cls and name in getattr(v, "__dict__", ()) for v in self.env.values()):
            return None                                                # set on the object by an earlier script
        self.no_attribute(node, base, name)
        return None

    def no_attribute(self, node, base: Obj, name: str) -> None:
        cls, text = base.classes[0], ast.unparse(node.value)
        if cls is dict:
            help_ = f"It is a dict: {text}[{name!r}]"
        elif cls is list and base.item is not None:
            help_ = f"It is a list, take one entry first: {text}[0]"
        else:
            public = [n for n in dir(cls) if not n.startswith("_")]
            near = _near(name, public)
            help_ = ""
            if near:
                value = inspect.getattr_static(cls, near[0])
                help_ = f"Did you mean {_shown(value, near[0]) if inspect.isfunction(value) and _ours(cls) else near[0]}?"
            elif _ours(cls) and (owners := _owners(name)):
                help_ = "Only " + " and ".join(owners) + (" has it." if len(owners) == 1 else " have it.")
            elif _ours(cls):
                help_ = "It has: " + ", ".join(public)
        self.say(node, f"{text} ({base.name}) has no {name!r}. {help_}".strip())

    def on_Subscript(self, node):
        base = self.visit(node.value)
        self.visit(node.slice)
        self.no_container(base, node.value)
        if isinstance(base, Obj) and base.classes[0] is list:
            return base if isinstance(node.slice, ast.Slice) else base.item
        return None

    def no_container(self, value, node, reads=("__getitem__",)) -> None:
        if isinstance(value, Method):
            self.say(node, f"{ast.unparse(node)} is a command, call it first: "
                           f"{_shown(value.functions[0][1], ast.unparse(node))}")
        elif isinstance(value, Obj) and _ours(value.classes[0]) and \
                not any(hasattr(c, r) for c in _family(value.classes[0]) for r in reads):
            self.say(node, f"{ast.unparse(node)} is a single {value.name}, not a list or dict.")

    def item_of(self, value, node):
        self.no_container(value, node, ("__iter__", "__getitem__"))
        return value.item if isinstance(value, Obj) and value.classes[0] is list else None

    def on_Call(self, node):
        target = self.visit(node.func)
        given = [self.visit(a) for a in node.args]
        named = {k.arg: self.visit(k.value) for k in node.keywords}
        text = ast.unparse(node.func)
        if isinstance(target, Obj) and not any("__call__" in vars(k) for c in (
                target.classes if target.exact or not _ours(target.classes[0]) else _family(target.classes[0])) for k in c.__mro__):
            self.say(node, f"{text} is no command but a {target.name}: use it without brackets.")
            return None
        if not isinstance(target, Method):
            if target is None and isinstance(node.func, ast.Attribute):
                self.maybe_change(node, text)
            return None
        self.note_change(node, target, text)
        problems = [self.arguments(node, fn, given, named) for _, fn in target.functions]
        if all(problems):
            for error, problem in problems[0]:
                self.say(node, f"{text}: {problem} The call: {_shown(target.functions[0][1], text)}", error)
        return self.result(target)

    def result(self, target: Method):
        from . import fx
        from .effects import SPECS, EffectCommands
        kinds = set()
        for cls, fn in target.functions:
            if cls and target.name in SPECS and issubclass(cls, EffectCommands):
                fx._load()
                kinds.add(Obj((fx.REGISTRY.get(SPECS[target.name].plugin.lower(), _effect()),)))
            else:
                kinds.add(_from_hint(_hints(fn).get("return")))
        return kinds.pop() if len(kinds) == 1 else None

    def arguments(self, node, fn, given: list, named: dict) -> list[tuple[bool, str]]:
        """What is wrong with this call of fn: [(is it an error, text)]."""
        params, more = _signature(fn)
        plain = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        by_name = {p.name: p for p in params if p.kind in (p.KEYWORD_ONLY, p.POSITIONAL_OR_KEYWORD)}
        open_args = any(isinstance(a, ast.Starred) for a in node.args)
        open_names = None in named
        takes_any = more is None and any(p.kind is p.VAR_KEYWORD for p in params)
        problems, got = [], {}
        if not open_args:
            if len(given) > len(plain) and not any(p.kind is p.VAR_POSITIONAL for p in params):
                problems.append((True, f"takes at most {len(plain)} value{'s' * (len(plain) > 1)} without a name, got {len(given)}."
                                 if plain else "takes only named values."))
            got = {p.name: v for p, v in zip(plain, given)}
        for k in named:
            if k is None:
                continue
            if k in got:
                problems.append((True, f"{k!r} is given twice."))
            elif k not in by_name and k not in (more or ()) and not takes_any:
                near = _near(k, [*by_name, *(more or ())])
                problems.append((True, f"does not know {k!r}." + (f" Did you mean {near[0]!r}?" if near else "")))
        if not open_args and not open_names:
            missing = [p.name for p in [*plain, *(p for p in params if p.kind is p.KEYWORD_ONLY)]
                       if p.default is p.empty and p.name not in got and p.name not in named]
            if missing:
                problems.append((True, f"needs {', '.join(map(repr, missing))}."))
        hints = _hints(fn)
        for k, value in {**got, **{k: v for k, v in named.items() if k in by_name}}.items():
            if k not in hints:
                continue
            if not _accepts(value, hints[k]):
                problems.append((True, f"{k!r} is {_words(hints[k])}, not {_what(value)}."))
            elif _members(hints[k]) in ((bool,), (bool, type(None))) and value == Obj((str,)):
                problems.append((False, f"{k!r} is True or False; any text, also 'off', counts as True."))
        return problems

    # ---- does the script change the project? ----
    def note_change(self, node, target: Method, text: str) -> None:
        from .project import changes
        if any(changes(cls, target.name, node) for cls, _ in target.functions):
            self.changes.append((node.lineno, text))

    def maybe_change(self, node, text: str) -> None:
        """A command on something FLLink cannot follow, such as a parameter: def louder(t): t.volume(change=1)."""
        from .project import changes, raw_changes
        name, holder = node.func.attr, node.func.value
        if name in ("call", "batch") and isinstance(holder, ast.Attribute) and holder.attr == "bridge":
            if raw_changes(node):
                self.changes.append((node.lineno, text))
            return
        if "fl" not in self.env or not isinstance(holder, (ast.Name, ast.Subscript)) or \
                any(hasattr(c, name) for c in (*PLAIN, set, Path)):
            return
        owners = [c for c in _commands() if inspect.isfunction(inspect.getattr_static(c, name, None))]
        if owners and all(changes(c, name, node) for c in owners):
            self.changes.append((node.lineno, text))


@functools.cache
def _commands() -> tuple:
    from . import arrange, sdk
    return (sdk.FL, sdk.Track, arrange.Channel, arrange.Pattern, arrange.PlaylistTrack, *_family(sdk.Effect))


@functools.cache
def _effect() -> type:
    from .fx.base import Effect
    return Effect


@functools.cache
def _is_submodule(package: str, name: str) -> bool:
    try:
        return importlib.util.find_spec(f"{package}.{name}") is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _owners(name: str) -> list[str]:
    from . import arrange, sdk
    classes = (sdk.FL, sdk.Track, arrange.Channel, arrange.Pattern, arrange.PlaylistTrack, sdk.Effect)
    how = {"FL": "fl", "Track": "fl.track(...)", "Channel": "fl.channel(...)", "Pattern": "fl.pattern(...)",
           "PlaylistTrack": "fl.playlist_track(...)", "Effect": "an effect (t.fx[0], t.add(...))"}
    return [how[c.__name__] for c in classes if hasattr(c, name)]


def _syntax(code: str) -> tuple[ast.Module | None, list[Finding]]:
    try:
        tree = ast.parse(code)
        compile(code, "<fllink>", "exec", dont_inherit=True)           # also what only the compiler sees: return outside def
        return tree, []
    except SyntaxError as e:
        return None, [Finding(e.lineno or 1, f"{type(e).__name__}: {e.msg}")]
    except ValueError as e:                                            # a null byte
        return None, [Finding(1, f"This is no Python text: {e}")]


def read(code: str, env: dict) -> tuple[list[Finding], _Reader | None]:
    """The findings, and the reader with what the script does (None if it is no Python, or FLLink could not follow it)."""
    tree, found = _syntax(code)
    if tree is None:
        return found, None
    try:
        reader = _Reader(tree, env)
        reader.block(tree.body)
    except Exception as e:                                             # a gap in this check never stops a script
        return [Finding(0, f"FLLink could not check this script beforehand ({type(e).__name__}: {e}). That is a gap in "
                           "FLLink, not an error in the script.", error=False)], None
    return sorted(dict.fromkeys(reader.found), key=lambda f: (f.line, not f.error)), reader


def find(code: str, env: dict) -> list[Finding]:
    """Everything wrong or suspicious in the script, without running any of it. env: the session's variables."""
    return read(code, env)[0]


def report(code: str, found: list[Finding]) -> str:
    """Line, problem, and the line itself, for the model."""
    lines, out = code.splitlines(), []
    for f in found[:MAX_SHOWN]:
        out.append(f"line {f.line}: {f.text}" if f.line else f.text)
        if 0 < f.line <= len(lines) and lines[f.line - 1].strip():
            out.append(f"    {lines[f.line - 1].strip()[:160]}")
    if len(found) > MAX_SHOWN:
        out.append(f"... and {len(found) - MAX_SHOWN} more")
    return "\n".join(out)


def refusal(code: str, found: list[Finding]) -> str:
    """The answer to a script with errors; "" if it may run."""
    errors = [f for f in found if f.error]
    if not errors:
        return ""
    n = len(errors)
    return (f"{REFUSED}FLLink checked the code before the first step and found {n} error{'s' if n > 1 else ''}. "
            f"The project is unchanged. Correct {'them' if n > 1 else 'it'} and send the whole script again.\n"
            + report(code, errors))


def hints(code: str, found: list[Finding]) -> str:
    rest = [f for f in found if not f.error]
    return "Hints from the check before the run:\n" + report(code, rest) if rest else ""
