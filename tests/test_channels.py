"""Channel levels, the instrument's parameters and the song tempo, each read back after the write."""
import pytest
from test_fllink import fake  # noqa: F401 - the fixture


def test_channel_volume_pan_pitch_mute_solo(fake):  # noqa: F811
    ch = fake.fl.channel("Voc")
    got = ch.volume(db=-6)
    assert abs(got["db"] + 6) <= 0.1 and got["value"] < 0.78125
    assert ch.volume(value=0.5)["value"] == 0.5
    with pytest.raises(ValueError):
        ch.volume(value=2)
    assert ch.pan(-0.25) == -0.25
    assert ch.pitch(30) == 30 and ch.pitch(5000) == 1200            # FL clamps to the pitch range
    assert ch.mute() is True and ch.mute(False) is False
    assert ch.solo() is True and ch.solo() is True and ch.solo(False) is False   # soloChannel toggles


def test_instrument_parameters_by_raw_value_and_display(fake):  # noqa: F811
    fake.gens[1] = {"presets": [], "cur": 0, "params": {"Cutoff": (0.5, "50%"), "Release": (0.2, "20%")}}
    ch = fake.fl.channel("Voc")
    assert ch.set("cutoff", 0.3) == {"name": "Cutoff", "value": 0.3, "display": "30%"}
    assert ch.set("Release", "75%")["display"] == "75%"
    assert ch.get("Release")["value"] == 0.75
    assert [p["name"] for p in ch.instrument().params("cut")] == ["Cutoff"]
    with pytest.raises(ValueError, match="does not exist"):
        ch.set("Nope", 0.1)


def test_tempo_is_set_and_read_back(fake):  # noqa: F811
    assert fake.fl.tempo() == 120
    assert fake.fl.tempo(92.5) == 92.5 and fake.tempo == 92500
    with pytest.raises(ValueError):
        fake.fl.tempo(900)


def test_restore_puts_channel_levels_and_instrument_back(fake):  # noqa: F811
    fake.gens[1] = {"presets": [], "cur": 0, "params": {"Cutoff": (0.5, "50%")}}
    ch = fake.fl.channel("Voc")
    snap = fake.fl.snapshot("before")
    ch.volume(value=0.2); ch.pan(0.5); ch.pitch(40); ch.mute(); ch.set("Cutoff", 0.9)
    fake.fl.restore(snap)
    assert fake.cvol[1] == 0.78125 and ch.pan() == 0 and ch.pitch() == 0
    assert ch.mute(False) is False and ch.get("Cutoff")["value"] == 0.5
    assert fake.fl.restore({**snap, "channels": []})["changes"] >= 0      # an old snapshot without channels
