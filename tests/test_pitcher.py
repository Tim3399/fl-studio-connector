"""Pitcher: key and notes. The fake's parameter names come from the manual, so the cases where a real FL names or shows
them differently matter as much as the working one."""
import pytest
from fake_fl import Plugin, choice, none
from test_fllink import fake  # noqa: F401 - the fixture

A_MINOR = ["C", "D", "E", "F", "G", "A", "B"]


def _plugin(fake):  # noqa: F811
    return next(p for p in fake.fx[1].values() if p.name == "Pitcher")


def _kinds(monkeypatch, change):
    monkeypatch.setitem(Plugin.KINDS, "Pitcher", change(dict(Plugin.KINDS["Pitcher"])))


def test_key_sets_scale_and_all_note_switches(fake):  # noqa: F811
    fx = fake.fl.track("Kick").pitcher(key="A minor", formant=True, a3=442, fine_tune=-20)
    p = _plugin(fake)
    assert not fx.problems and fx.allowed() == A_MINOR
    assert (p.text("Key"), p.text("Scale"), p.text("Formant"), p.text("Fine tune")) == ("A", "Minor", "On", "-20 cents")
    assert p.text("A3") == "442.0 Hz" and p.values["Bypass C"] == 0.5             # bypass switches untouched
    again = fake.fl.track("Kick").pitcher(key="Bb major")
    assert again.slot == fx.slot and p.text("Key") == "A#" and "order" not in again.report
    assert again.allowed() == ["C", "D", "D#", "F", "G", "A", "A#"]


def test_modes_and_other_scales(fake):  # noqa: F811
    fx = fake.fl.track("Kick").pitcher(key="D dorian")
    assert _plugin(fake).text("Key") == "C" and _plugin(fake).text("Scale") == "Major" and fx.allowed() == A_MINOR
    assert fx.key("A minor pentatonic").allowed() == ["C", "D", "E", "G", "A"]
    assert fx.notes(["Eb", "G"]).allowed() == ["D#", "G"] and not fx.problems
    with pytest.raises(ValueError): fx.notes([])


def test_typo_loads_nothing(fake):  # noqa: F811
    with pytest.raises(ValueError, match="scale"): fake.fl.track("Kick").pitcher(key="A mnior")
    assert not fake.fx.get(1)


def test_switches_without_display_stay_untouched(fake, monkeypatch):  # noqa: F811
    _kinds(monkeypatch, lambda k: {n: none if n.startswith("Note ") else f for n, f in k.items()})
    fx = fake.fl.track("Kick").pitcher(key="A minor")
    assert "not checked" in fx.report["key"] and not fx.problems and fx.allowed() is None
    fx.key("A blues")                                         # only the switches could do this one
    assert "A blues is not set" in fx.problems["key"] and "key" not in fx.report
    assert {v for n, v in _plugin(fake).values.items() if n.startswith("Note ")} == {0.5}


def test_unknown_names_are_reported_not_guessed(fake, monkeypatch):  # noqa: F811
    _kinds(monkeypatch, lambda k: {"Scaling mode": choice("Auto", "Minor"), "Keyboard": choice("A", "B")})
    fx = fake.fl.track("Kick").pitcher(key="A minor", speed=40)
    assert set(fx.problems) == {"key", "scale", "speed"} and "Scaling mode" in fx.problems["key"]
    assert set(_plugin(fake).values.values()) == {0.5}


def test_never_half_a_key(fake, monkeypatch):  # noqa: F811
    _kinds(monkeypatch, lambda k: {"Key": k["Key"], "Scale": choice("Dur", "Moll")})
    fx = fake.fl.track("Kick").pitcher(key="A minor")
    assert set(fx.problems) == {"key", "scale"} and _plugin(fake).values["Key"] == 0.5


def test_switches_alone_are_enough(fake, monkeypatch):  # noqa: F811
    _kinds(monkeypatch, lambda k: {n: f for n, f in k.items() if n not in ("Key", "Scale")})
    fx = fake.fl.track("Kick").pitcher(key="A minor")
    assert fx.allowed() == A_MINOR and not fx.problems


def test_midi_mode_and_order_are_reported(fake):  # noqa: F811
    t = fake.fl.track("Vocals")                               # already has a limiter
    fx = t.pitcher(key="C major")
    assert "Fruity Limiter" in fx.report["order"]
    fx.set("MIDI", 1.0)
    assert "MIDI" in fx.key("C major").problems["mode"]
    fx.set("MIDI", 0.0)
    assert "mode" not in fx.key("C major").problems
