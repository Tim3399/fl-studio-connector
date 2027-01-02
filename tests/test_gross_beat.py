"""Gross Beat's slots. Its real parameter names are unknown, so several possible plug-ins are simulated."""
import pytest
from fake_fl import Plugin, choice, lin, none
from test_fllink import fake  # noqa: F401 - the fixture

from fllink.fx.gross_beat import GrossBeat, slot_offset

KNOBS = {"Time": lin(0, 100, "%", 0), "Volume": lin(0, 100, "%", 0), "Attack": lin(0, 500, " ms"),
         "Release": lin(0, 1000, " ms"), "Tension": none}
NUMBERED = choice(*(f"Slot {n}" for n in range(1, 37)))


@pytest.fixture
def beat(fake, monkeypatch):  # noqa: F811
    """beat(params) puts a Gross Beat with these parameters on the track Vocals."""
    asked = []
    monkeypatch.setattr("fllink.tap.confirmed", lambda: asked.append(1) or True)       # the user clicks "Done"

    def load(params):
        monkeypatch.setitem(Plugin.KINDS, "Gross Beat", params)
        fake.fx[2][1] = Plugin("Gross Beat")
        return fake.fl.track("Vocals"), fake.fx[2][1], asked
    return load


def test_slots_and_knobs(beat):
    t, plugin, asked = beat({"Time slot": NUMBERED, "Volume slot": NUMBERED, **KNOBS})
    fx = t.gross_beat(time_slot=5, volume_slot=36, time_mix=80, attack=20, tension=0)
    assert isinstance(fx, GrossBeat) and not fx.added and not fx.problems and not asked
    assert fx.report["time_slot"] == "Slot 5" and fx.report["volume_slot"] == "Slot 36"
    assert plugin.values["Time"] == pytest.approx(.8, abs=.01) and fx.report["attack"] == "20.0 ms"
    assert fx.current()["time"]["display"] == "Slot 5"
    assert fx.time_slot(1).current()["time"]["display"] == "Slot 1"


@pytest.mark.parametrize("params", [
    {"Time slot": none, "Volume slot": none},                                   # shows nothing
    {"Time slot": lin(0, 100, "%", 0), "Volume slot": lin(0, 100, "%", 0)},     # a number, but not the slot's
    {"Time slot": choice("1/2 beat", "Slot 2", "3 scratches"), "Volume slot": choice("A", "B")},
])
def test_unproven_display_restores_and_asks(beat, params):
    t, plugin, asked = beat({**params, **KNOBS})
    fx = t.gross_beat(time_slot=5, volume_slot=7)
    assert asked and plugin.values["Time slot"] == plugin.values["Volume slot"] == .5
    assert "chosen by the user" in fx.report["time_slot"] and "chosen by the user" in fx.report["volume_slot"]


def test_unknown_names_never_touch_another_parameter(beat):
    """36 switches instead of one slot parameter, and no knob called Time: "Time slot 1" must not take its value."""
    t, plugin, asked = beat({**{f"Time slot {n}": none for n in range(1, 37)}, "Only": none})
    fx = t.gross_beat(time_slot=5, time_mix=100)
    assert set(plugin.values.values()) == {.5} and asked and "time_mix" in fx.problems
    assert fx.current() == {"time": None, "volume": None}
    t, plugin, _ = beat({"Time slot": NUMBERED})
    assert "time_mix" in t.gross_beat(time_mix=100).problems and plugin.values["Time slot"] == .5


def test_linked_slots_are_reported(beat, monkeypatch):
    t, plugin, _ = beat({"Time slot": NUMBERED, "Volume slot": NUMBERED})
    monkeypatch.setattr(plugin, "set", lambda key, v: [plugin.values.update({k: v}) or plugin.live.update({k: v})
                                                       for k in plugin.values])
    fx = t.gross_beat(time_slot=5, volume_slot=9)
    assert "Link slots" in fx.problems["time_slot"] and fx.report == {"volume_slot": "Slot 9"}


def test_wrong_input_changes_nothing(beat):
    t, plugin, asked = beat({"Time slot": NUMBERED, "Volume slot": NUMBERED})
    for bad in (0, 37, 1.5, True, "5"):
        with pytest.raises(ValueError, match="1 to 36"):
            t.gross_beat(time_slot=3, volume_slot=bad)
    with pytest.raises(TypeError, match="tmie_mix"):
        t.gross_beat(tmie_mix=3)
    assert set(plugin.values.values()) == {.5} and not asked


def test_slot_offset():
    assert slot_offset([str(n) for n in range(1, 37)]) == 1
    assert slot_offset([f"{n} Empty" for n in range(36)]) == 0
    assert slot_offset(["1/2 beat"] * 36) is None and slot_offset([""] * 36) is None


def test_fl26_slots_show_names_and_are_chosen_by_name_or_position(beat):
    names = ["Empty", *[f"Preset {n}" for n in range(2, 37)]]
    shown = choice(*names)
    t, _plugin, asked = beat({"Time slot": shown, "Volume slot": shown, "Time mix": lin(0, 100, "%", 0),
                             "Volume smoothing attack": lin(0, 500, "ms", 2)})
    fx = t.gross_beat(time_slot=5, volume_slot="Preset 9", attack=20)
    assert not asked and not fx.problems, fx.problems
    assert fx.report["time_slot"] == "Preset 5 (slot 5 by position)" and fx.report["volume_slot"] == "Preset 9 (slot 9)"
    assert fx.slot_names("time")[:2] == ["Empty", "Preset 2"]
    fx.slots(time="Nope")
    assert "no time slot called 'Nope'" in fx.problems["time_slot"]
