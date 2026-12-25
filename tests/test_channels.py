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


def test_clone_pattern_finds_and_names_the_copy(fake):  # noqa: F811
    fake.pats = {1: "Drums", 2: "Bass"}
    c = fake.fl.pattern("Bass").clone("Bass B")
    assert c.index == 3 and c.name == "Bass B" and fake.pats[3] == "Bass B"


def test_instruments_and_samples_are_listed_and_measured(fake):  # noqa: F811
    import numpy as np
    import soundfile as sf
    gen = fake.tmp / "user/FL Studio/Presets/Plugin database/Generators/Fruity/3x Osc.fst"
    gen.parent.mkdir(parents=True); gen.write_bytes(b"x")
    kick = fake.tmp / "FL/Data/Patches/Packs/Drums/Kicks/22in Kick.wav"
    kick.parent.mkdir(parents=True)
    t = np.arange(24000) / 48000
    sf.write(kick, 0.5 * np.sin(2 * np.pi * 60 * t) * np.exp(-6 * t), 48000)
    (kick.parent / "notes.txt").write_text("x")
    assert fake.fl.instruments("osc") == ["3x Osc"]
    rows = fake.fl.samples("drums kick", measure=True)
    assert [r["item"] for r in rows] == ["Kicks/22in Kick.wav"] and rows[0]["seconds"] == 0.5
    assert rows[0]["lufs"] is not None and "bands_db" in rows[0]
    assert fake.fl.samples("snare") == []


def test_mixer_track_stereo_separation_and_polarity(fake):  # noqa: F811
    t = fake.fl.track(1)
    assert t.stereo(-0.5) == -0.5 and t.stereo() == -0.5
    assert t.polarity(True) is True and t.polarity(False) is False
    with pytest.raises(ValueError):
        t.stereo(2)


def test_route_to_a_bus_removes_the_master_route(fake):  # noqa: F811
    bus = fake.fl.ensure_mixer_track("Drum Bus", "#ff3b30")
    assert bus.index not in (1, 2, 3) and fake.names[bus.index] == "Drum Bus"
    assert fake.fl.ensure_mixer_track("Drum Bus").index == bus.index         # found again although it is empty
    assert fake.fl.track("Drum Bus").index == bus.index
    r = fake.fl.track(1).route_to("Drum Bus")
    assert r == {"to": bus.index, "master_route": False}
    assert (1, bus.index) in fake.routes and (1, 0) not in fake.routes
    fake.fl.track(2).send(bus.index, 0.5)
    assert (2, 0) in fake.routes                                             # a send keeps the master route


def test_recording_length_follows_tempo_changes(fake):  # noqa: F811
    i = fake.fl.info()
    assert fake.fl._seconds(0, 2 * 384, i) == 4                               # one tempo: 2 bars at 120
    fake.tempo_map = {384: 60000}                                            # bar 2 on at 60 BPM
    assert fake.fl._seconds(0, 2 * 384, i) == 6 and fake.fl._seconds(384, 2 * 384, i) == 4


def test_time_signature_is_asked_for_and_checked(fake, monkeypatch):  # noqa: F811
    assert fake.fl.time_signature() == {"beats_per_bar": 4, "steps_per_bar": 16}
    assert fake.fl.time_signature(4, 4)["asked"] is False

    def user_sets(fl, steps, done, timeout, **k):
        fake.ppb = 288
        return done()
    monkeypatch.setattr("fllink.tap.ask_until", user_sets)
    assert fake.fl.time_signature(3, 4) == {"beats_per_bar": 3, "steps_per_bar": 12, "asked": True}
    with pytest.raises(ValueError):
        fake.fl.time_signature(3, 5)
