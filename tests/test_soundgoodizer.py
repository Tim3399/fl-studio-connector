"""Soundgoodizer: the setting goes through a preset file, because FL gives scripts no parameters of it."""
import struct

import pytest
from flp_maker import _event, _text
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import paths, plugindb
from fllink.bridge import FLError
from fllink.fx import soundgoodizer as sg


def _preset(state: bytes | None = struct.pack("<III", 3, 0, 600)) -> bytes:
    body = _event(199, b"26.1.6.5639\0") + _event(28, b"\x03") + _event(201, _text("Soundgoodizer")) + _event(155, bytes(4))
    body += b"" if state is None else _event(213, state)
    return b"FLhd" + struct.pack("<IHHH", 6, 48, 1, 96) + b"FLdt" + struct.pack("<I", len(body)) + body


@pytest.fixture
def sound(fake):  # noqa: F811
    plugindb.find("Soundgoodizer").write_bytes(_preset())
    return fake


def _loaded(fake) -> tuple:  # noqa: F811
    """Mode and amount in the file FL loaded last."""
    file = next(paths.session_dir().rglob(fake.loaded[-1]))
    return sg.read_preset(file.read_bytes())


def test_preset_bytes():
    old = _preset()
    new = sg.make_preset(old, "C", 42.5)
    assert sg.read_preset(old) == ("A", 60) and sg.read_preset(new) == ("C", 42.5)
    assert len(new) == len(old) and new[:-8] == old[:-8]                       # nothing but mode and amount
    added = sg.make_preset(_preset(None), "D", 100)                            # a file without a state gets one
    assert added == _preset(struct.pack("<III", 3, 3, 1000))
    assert sg.read_preset(sg.make_preset(_preset(bytes(8)), "B", 7)) == ("B", 7)
    for bad in (b"x" * 40, _preset(bytes(20)), _preset(struct.pack("<III", 3, 9, 600))):
        with pytest.raises(ValueError, match="unknown"): sg.make_preset(bad, "A", 1)


def test_loads_with_mode_and_amount(sound):
    t = sound.fl.track("Kick")
    fx = t.soundgoodizer(mode="b", amount=40)
    assert (fx.plugin, fx.slot, fx.added, _loaded(sound)) == ("Soundgoodizer", 0, True, ("B", 40))
    assert "cannot confirm" in repr(fx)
    assert t.soundgoodizer(mode="B", amount=40).slot == 0 and len(sound.loaded) == 1       # the same again: no new slot
    assert t.soundgoodizer(mode="A", new=True).slot == 1 and _loaded(sound) == ("A", 60)   # FL's own default amount


def test_a_new_setting_replaces_the_instance(sound):
    fx = sound.fl.track("Kick").soundgoodizer(mode="B", amount=40, mix=0.5)
    again = fx.amount(55)
    rack = sound.fx[1]
    assert again.slot == 1 and _loaded(sound) == ("B", 55)
    assert (rack[0].mix, rack[1].mix) == (0, 0.5) and "slot 1" in again.report["replaces"]
    assert again.settings() | {"known_from": ""} == {"slot_mix": 0.5, "mode": "B", "amount": 55, "known_from": ""}


def test_no_pile_of_instances(sound, monkeypatch):
    """The first change loads one more; with that one left behind, the user sets the open one."""
    asked = []
    monkeypatch.setattr("fllink.tap.ask_until", lambda fl, steps, *a, **k: asked.append(steps))
    sound.fl.track("Kick").soundgoodizer(mode="B", amount=40).amount(55)
    fx = sound.fl.track("Kick").soundgoodizer(mode="D")
    assert fx.slot == 1 and len(sound.loaded) == 2 and "click D" in asked[0] and "55 %" in asked[0]
    assert fx.settings()["mode"] == "D"


def test_a_moved_instance_is_no_longer_known(sound):
    fx = sound.fl.track("Kick").soundgoodizer(mode="B", amount=40)
    sound.fx[1] = {3: sound.fx[1][0]}
    with pytest.raises(FLError, match="slot 3"): fx.settings()
    assert sound.fl.track("Kick").fx[0].settings()["mode"] is None


@pytest.mark.parametrize("full", [False, True])
def test_the_user_sets_it_when_loading_would_not_fit(sound, monkeypatch, full):
    from fake_fl import Plugin
    asked = []
    monkeypatch.setattr("fllink.tap.ask_until", lambda fl, steps, *a, **k: asked.append((steps, k["confirm"])))
    rack = sound.fx.setdefault(1, {})
    rack[0] = Plugin("Soundgoodizer")
    for n in range(1, sound.slots if full else 2):
        rack[n] = Plugin("Fruity Limiter")
        rack[n].mix = 0 if full else 1                   # full: no slot; else: a limiter behind it
    fx = sound.fl.track("Kick").soundgoodizer(mode="C", amount=30)
    assert fx.slot == 0 and not sound.loaded and asked[0][1] == "Done"
    assert "click C" in asked[0][0] and "30 %" in asked[0][0] and fx.report["how"].startswith("set by the user")


def test_clear_errors(sound):
    from fake_fl import Plugin
    t = sound.fl.track("Kick")
    for bad in ({"mode": "E"}, {"mode": "AB"}, {"amount": 101}, {"amount": -1}, {"mix": 2}):
        with pytest.raises(ValueError): t.soundgoodizer(**bad)
    assert not sound.loaded
    sound.fx[1] = {0: Plugin("Soundgoodizer")}                                 # loaded by the user: setting unknown
    fx = t.fx[0]
    with pytest.raises(ValueError, match="both mode and amount"): fx.amount(20)
    with pytest.raises(ValueError, match="no parameters"): fx.set("Amount", 0.2)
    sound.fx[1] = {}
    with pytest.raises(FLError, match="no longer holds"): fx.setup(mode="A", amount=20)
