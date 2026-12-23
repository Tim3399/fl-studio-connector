"""Pitcher with the parameters FL 26.1 shows (Windows, fllink learn): the key is set with the 12 note bypasses."""
import pytest
from fake_fl import Plugin, none
from test_fllink import fake  # noqa: F401 - the fixture

A_MINOR = ["C", "D", "E", "F", "G", "A", "B"]


def _plugin(fake):  # noqa: F811
    return next(p for p in fake.fx[1].values() if p.name == "Pitcher")


def _kinds(monkeypatch, change):
    monkeypatch.setitem(Plugin.KINDS, "Pitcher", change(dict(Plugin.KINDS["Pitcher"])))


def test_key_sets_the_note_bypasses_and_checks_all_12(fake):  # noqa: F811
    fx = fake.fl.track("Kick").pitcher(key="A minor", speed=40, fine_tune=-20, gender=10)
    p = _plugin(fake)
    assert not fx.problems, fx.problems
    assert fx.allowed() == A_MINOR and p.text("Key C# Bypass") == "Bypassed " and p.text("Key A Bypass") == "Enabled "
    assert p.text("Fine Tune") == "-20 " and p.text("Correction Speed") == "40 "
    again = fake.fl.track("Kick").pitcher(key="Bb major")
    assert again.slot == fx.slot and "order" not in again.report
    assert again.allowed() == ["C", "D", "D#", "F", "G", "A", "A#"]


def test_modes_and_other_scales(fake):  # noqa: F811
    fx = fake.fl.track("Kick").pitcher(key="D dorian")
    assert fx.allowed() == A_MINOR
    assert fx.key("A minor pentatonic").allowed() == ["C", "D", "E", "G", "A"]
    assert fx.notes(["Eb", "G"]).allowed() == ["D#", "G"] and not fx.problems
    with pytest.raises(ValueError):
        fx.notes([])


def test_what_fl_26_has_no_parameter_for_is_refused(fake):  # noqa: F811
    with pytest.raises(TypeError, match="does not know"):
        fake.fl.track("Kick").pitcher(a3=442)
    fx = fake.fl.track("Kick").pitcher()
    with pytest.raises(ValueError, match="no formant parameter"):
        fx.formant(True)


def test_typo_loads_nothing(fake):  # noqa: F811
    with pytest.raises(ValueError, match="scale"):
        fake.fl.track("Kick").pitcher(key="A mnior")
    assert not fake.fx.get(1)


def test_switches_without_display_stay_untouched(fake, monkeypatch):  # noqa: F811
    _kinds(monkeypatch, lambda k: {n: none if n.startswith("Key ") else f for n, f in k.items()})
    fx = fake.fl.track("Kick").pitcher(key="A minor")
    assert "A minor is not set" in fx.problems["key"] and "key" not in fx.report and fx.allowed() is None
    assert {v for n, v in _plugin(fake).values.items() if n.startswith("Key ")} <= {0.5, 0.0}


def test_unknown_names_are_reported_not_guessed(fake, monkeypatch):  # noqa: F811
    _kinds(monkeypatch, lambda k: {"Scaling mode": none, "Keyboard": none})
    fx = fake.fl.track("Kick").pitcher(key="A minor", speed=40)
    assert set(fx.problems) == {"key", "speed"} and "note switches were not found" in fx.problems["key"]


def test_order_is_reported(fake):  # noqa: F811
    fx = fake.fl.track("Vocals").pitcher(key="C major")          # already has a limiter
    assert "Fruity Limiter" in fx.report["order"]
