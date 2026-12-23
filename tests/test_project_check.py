"""A script names its project; another open project stops it before the first step (fllink/project.py)."""
import ast
import inspect

import numpy as np
import pytest

from fllink import audio, connector, mcp_server, project
from fllink.arrange import Channel, Pattern, PlaylistTrack
from fllink.check import REFUSED
from fllink.sdk import FL, Effect, Track
from test_fllink import fake  # noqa: F401 - the fixture

CHANGE = "fl.track('Vocals').mute()"
ID = "0123456789abcdef"


@pytest.mark.parametrize("wanted, name, pid, wrong", [
    ("Song.flp", "Song.flp", ID, False),
    ("song", "Song.flp", ID, False),
    ("D:\\Music\\Song.flp", "Song.flp", ID, False),
    (f"[FL project: Song.flp · id {ID} · unsaved changes]", "Song.flp", ID, False),
    (f"Song.flp · id {ID}", "Song.flp", "f" * 16, True),               # the same name, another project
    ("Song.flp", "Song_fllink.flp", ID, True),
    ("Song_fllink.flp", "Song.flp", ID, True),
    (ID, "Song_fllink.flp", ID, True),                                 # "Save as" copies the id
    (ID, None, ID, False),
    (ID, None, "f" * 16, True),
    (f"[FL project: file unknown (not saved yet, or not found) · id {ID}]", None, ID, False),
    ("unsaved", None, "ohne-id", False),
    ("unsaved", "Song.flp", ID, True),
    ("Song.flp", None, ID, True),
    ("A · B.flp", "A · B.flp", ID, False),
    ("U\u0308ber.flp", "\u00dcber.flp", ID, False),                    # macOS writes umlauts as two characters
])
def test_which_project_is_meant(wanted, name, pid, wrong):
    assert project.mismatch(wanted, name, pid) is wrong


def test_the_project_line():
    assert project.declared("\ufeff# purpose: x\n\n# project: Song.flp\nfl.scan()") == "Song.flp"
    assert project.declared("fl.scan()\n# project: Song.flp") == ""


def test_wrong_project_stops_before_the_first_step(fake):  # noqa: F811
    fake.title = "Song_fllink.flp - FL Studio 2026"
    text, ok = connector.run(fake.fl, {}, f"# project: Song.flp\n{CHANGE}")
    assert not ok and REFUSED in text and "for Song.flp, but FL has Song_fllink.flp open" in text
    assert "two files of one song" in text and fake.mutes == set()
    text, ok = connector.run(fake.fl, {}, "# project: Song.flp\nprint('read')")      # named: also when it only reads
    assert not ok and "read" not in text
    text, ok = connector.run(fake.fl, {}, f"# project: Song_fllink.flp\n{CHANGE}")
    assert ok and fake.mutes


def test_a_change_without_a_project_gets_the_line_to_add(fake):  # noqa: F811
    fake.title = "Song.flp - FL Studio 2026"
    text, ok = connector.run(fake.fl, {}, f"rows = fl.scan()\n{CHANGE}")
    assert not ok and "line 2" in text and "# project: Song.flp" in text and fake.mutes == set()
    text, ok = connector.run(fake.fl, {}, "def off(t): t.mute()\noff(fl.track('Vocals'))")
    assert not ok and fake.mutes == set()
    assert connector.run(fake.fl, {}, "len(fl.scan()), fl.track('Vocals').volume(), fl.style()['apply'] if 0 else 1")[1]


def test_the_open_project_that_was_never_saved(fake):  # noqa: F811
    text, _ = connector.run(fake.fl, {}, CHANGE)
    line = next(x for x in text.splitlines() if "# project: " in x).split("# project: ")[1].split("   ")[0]
    assert connector.run(fake.fl, {}, f"# project: {line}\n{CHANGE}")[1]              # what the answer says works


def test_mcp_tools_take_the_project(fake):  # noqa: F811
    mcp_server._env.clear()
    mcp_server._env.update(fl=fake.fl, measure=audio.measure, difference=audio.difference, np=np)
    try:
        fake.title = "Song.flp - FL Studio 2026"
        assert REFUSED in mcp_server.run_python("Mute", CHANGE, "Other.flp")[1]
        assert REFUSED in mcp_server.one_call("Mute", CHANGE)[1] and fake.mutes == set()
        assert mcp_server.one_call("Look", "fl.scan()")[0].startswith("[FL project: Song.flp")
        assert REFUSED not in mcp_server.one_call("Mute", CHANGE, "Song.flp")[1] and fake.mutes
    finally:
        mcp_server._env.clear()


def test_line_numbers_are_the_senders():
    sent = "# purpose: p\n# project: Song.flp\n# source: exec\nx = 1\n"
    assert connector._script(sent) == "x = 1\n" and connector._header(sent)["project"] == "Song.flp"
    assert connector._script("a = 1\nb = 2") == "a = 1\nb = 2"


@pytest.mark.parametrize("call, cls, yes", [
    ("fl.style()", FL, False), ("fl.style(apply=True)", FL, True), ("fl.arrange({}, dry=True)", FL, False),
    ("fl.arrange({})", FL, True), ("fl.pattern('A')", FL, False), ("fl.pattern('A', create=True)", FL, True),
    ("t.volume()", Track, False), ("t.volume(-3)", Track, True), ("t.mute()", Track, True), ("fl.save()", FL, True),
    ("fl.tempo()", FL, False), ("fl.tempo(92)", FL, True), ("fx.params()", Effect, False), ("fx.set('a', 1)", Effect, True),
])
def test_what_changes_the_project(call, cls, yes):
    node = ast.parse(call, mode="eval").body
    assert project.changes(cls, node.func.attr, node) is yes


def test_the_reading_commands_exist():
    from fllink.fx import REGISTRY, _load
    _load()
    classes = {"FL": (FL,), "Labelled": (Track, Channel, Pattern, PlaylistTrack), "Effect": (Effect, *REGISTRY.values())}
    for kind, names in project.READS.items():
        gone = {n for n in names if not any(inspect.getattr_static(c, n, None) for c in classes[kind])}
        assert not gone, f"{kind}: {gone}"
