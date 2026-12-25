"""The look at a script before its first step (fllink/check.py)."""
import re
from pathlib import Path

import numpy as np
import pytest

from fllink import audio, check, connector, guide
from fllink.knowledge import ask
from fllink.sdk import FL
from test_fllink import fake  # noqa: F401 - the fixture

NAMES = ('t = fl.track("Bass")\nfx = t.fx[0]\np = fl.pattern("Verse")\nch = fl.channel("Lead")\nc = fl.listen((1, 2))\n')


@pytest.fixture
def env():
    fl = FL.__new__(FL)                                     # no FL: the check must never call it
    return {"fl": fl, "measure": audio.measure, "difference": audio.difference, "np": np, "knowledge": ask}


def found(code, env):
    findings, reader = check.read(code, env)
    assert reader or findings, "the check itself failed"
    return findings


@pytest.mark.parametrize("line, words", [
    ("t.volumee(db=-3)", "Did you mean volume(db=None, change=None)?"),
    ("t.volume(dB=-3)", "Did you mean 'db'?"),
    ("t.volume(db='-3')", "'db' is a number or None, not text"),
    ("t.volume(-3, db=-3)", "given twice"),
    ("t.fx()", "use it without brackets"),
    ("t.limiter().ceilng(-1)", "ceiling(db)"),
    ("t.reverb(sizee=3)", "Did you mean 'size'?"),
    ("fl.volume(3)", "Only fl.track(...) and fl.channel(...) have it"),
    ("fl.scan[0]", "call it first: fl.scan()"),
    ("for r in fl.scan: pass", "call it first"),
    ("for r in fl.scan(): r.name", "r['name']"),
    ("[r.name for r in fl.scan()]", "r['name']"),
    ("fl.track()", "needs 'ref'"),
    ("fl.track('a', 'b')", "at most 1 value"),
    ("fl.track(t)", "not a Track"),
    ("p.write('Lead')", "needs 'notes'"),
    ("c.stats.lufs", "c.stats['lufs']"),
    ("undefinedd", "not defined"),
    ("later\nlater = 1", "further down"),
    ("import no_such_module_x", "not installed"),
    ("np.sqrtt(2)", "Did you mean 'sqrt'?"),
    ("def f():\n    return fl.scann()\nf()", "scan()"),
])
def test_certain_errors_stop_the_script(env, line, words):
    findings = found(NAMES + line, env)
    assert [f.error for f in findings] == [True] and words in findings[0].text
    assert findings[0].line == 6 + ("def f" in line)


@pytest.mark.parametrize("code, line", [("a = 1\nb = (", 2), ("a = 1\nreturn a", 2), ("print 'x'", 1), ("x = '\0'", 1)])
def test_syntax_errors_name_the_line(env, code, line):
    findings = found(code, env)
    assert findings[0].error and findings[0].line == line


@pytest.mark.parametrize("code", [
    "for fx in t.fx:\n    fx.ceiling(-1)",                                   # any effect may be a Limiter
    "t.fx[0].band(3, freq=250, gain=-2)",
    "x = fl\nx = 3\nx.real",
    "try:\n    import no_such_module_x\nexcept ImportError:\n    pass",
    "def f(): return later\nlater = 1\nf()",
    "rows = [fl.track(1)]\nrows.append('x')\nrows[-1].upper()",
    "rows = [fl.track(n) for n in (1, 2)]\nrows[0] = 'x'\nrows[0].upper()",
    "if hasattr(t, 'new_thing'): t.new_thing()",
    "fl.mine = 1\nfl.mine",
    "a = [y := 1, y]\nprint(y)",
    "[z := k for k in range(3)]\nprint(z)",
    "from math import *\nprint(sqrt(2))",
    "kw = {'db': -3}\nt.volume(**kw)\nt.volume(*[-3])",
    "import os.path, xml.dom\nos.path.join('a')\nxml.dom",
    "import scipy\nscipy.signal",
    "class A:\n    n = 1\n    def f(self): return self.n\nA().f()",
    "with open('x') as f: f.read()",
    "match 3:\n    case [a, *b]: print(a, b)\n    case {'k': v, **rest}: print(v, rest)\n    case n: print(n)",
    "global g\ng = 1\nprint(g)",
    "del c",
    "for i in range(2):\n    if i: prev.upper()\n    prev = 'x'",
    "t = None\nfor n in (1, 2):\n    if t: t.anything()\n    t = object()",
    "t.gross_beat(time_slot='Basic 9')\nt.mute(1)\nfl.multitrack('full')\nfl.export(stems=['Bass'])",
])
def test_code_that_may_work_is_never_stopped(env, code):
    assert not [f for f in found(NAMES + code, env) if f.error]


def test_doubts_are_hints(env):
    code = NAMES + "t.mute('off')\nfl.stop\nif __name__ == '__main__':\n    fl.scan()\ntry:\n    t.nothing()\nexcept AttributeError:\n    pass"
    findings = found(code, env)
    assert [f.line for f in findings] == [6, 7, 8, 11] and not any(f.error for f in findings)
    assert not check.refusal(code, findings) and "off" in check.hints(code, findings)


def test_variables_of_earlier_scripts_are_known(env):
    env["clip"] = audio.Clip(Path("x.wav"), "x", 1.0)
    assert not found("clip.stats\nclip.mp3()", env)
    assert found("clip.lufs", env)[0].error


def test_every_example_in_the_documentation_passes(env):
    """The guide teaches these calls: a check that refuses one of them, or an example that cannot work, is a bug."""
    root, seen = Path(__file__).parent.parent, 0
    texts = [re.split(r"\s{2,}", line.strip())[0] for line in guide.INSTRUCTIONS.splitlines()]
    texts += re.findall(r"```python\n(.*?)```", (root / "README.md").read_text(encoding="utf-8"), re.S)
    for article in (root / "fllink" / "knowledge" / "articles").glob("*.md"):
        texts += re.findall(r"`(\w+\.[^`\n]+\))`", article.read_text(encoding="utf-8"))
    for text in texts:
        try:
            compile(text, "x", "exec")
        except (SyntaxError, ValueError):
            continue                                        # prose
        seen += 1
        wrong = [f for f in found(NAMES + text, env) if f.error and "is not defined" not in f.text]
        assert not wrong, check.report(NAMES + text, wrong)
    assert seen > 100


def test_a_gap_in_the_check_never_stops_a_script(env, monkeypatch):
    for part in ("block", "__init__"):
        with monkeypatch.context() as m:
            m.setattr(check._Reader, part, lambda *_: 1 / 0)
            refused, hints = guide.before("x = 1", env)
            assert refused == "" and "a gap in FLLink" in hints


def test_what_a_script_defines_does_not_block_the_next_one(fake):  # noqa: F811
    """Live on Windows: a lambda of job 1 stays in the session, its __module__ is None, and every later job failed."""
    session = {}
    text, ok = connector.run(fake.fl, session, "import functools\ncnt = lambda: 1\ndef f(): return 2\nclass A:\n    n = 3\n"
                                               "a = A()\npart = functools.partial(f)\nrows = [cnt, A]")
    assert ok, text
    text, ok = connector.run(fake.fl, session, "print(cnt() + f() + a.n + A().n + part())")
    assert ok and "11" in text and "Hints" not in text


def test_nothing_runs_when_a_later_line_is_wrong(fake):  # noqa: F811
    text, ok = connector.run(fake.fl, {}, "# project: titel-Mein_Song\nfl.track('Vocals').mute()\nfl.track('Vocals').mut()")
    assert not ok and check.REFUSED in text and "line 3" in text and "mute(on=True)" in text
    assert fake.mutes == set()
    text, ok = connector.run(fake.fl, {}, "print('ran')\nfl.stop")
    assert ok and "ran" in text and "Hints from the check" in text
