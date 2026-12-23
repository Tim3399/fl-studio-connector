"""Nothing FLLink changes on the way may stay behind when a step stops half way, and no user setting may be hit."""
import json
import types

import pytest
from fake_fl import Plugin
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import dynamics
from fllink.bridge import FLError


def _arm(f):
    f.run_notes_script()
    (f.fl.bridge.folder / "notes_armed.txt").write_text(f.fl.info()["session"])


def test_notes_come_back_when_fl_fails_in_the_middle_of_a_write(fake):  # noqa: F811
    _arm(fake)
    p = fake.fl.pattern("Intro")
    p.write("808", [("C5", 0, 1), ("D5", 1, 1)])
    fake.add_fails_at = 2                                        # deleted already, the second new note fails
    with pytest.raises(FLError, match="earlier notes were put back"):
        p.write("808", [("E5", 0, 1), ("F5", 1, 1)])
    fake.add_fails_at = None
    assert [n["pitch"] for n in p.read("808")] == [60, 62]


def test_note_groups_and_repeats_survive_a_rewrite(fake):  # noqa: F811
    _arm(fake)
    p = fake.fl.pattern("Intro")
    p.write("808", [{"pitch": 60, "start": 0, "length": 1, "group": 3, "repeats": 2}])
    p.transpose("808", 2)
    n = p.read("808")[0]
    assert (n["pitch"], n["group"], n["repeats"]) == (62, 3, 2)


def test_mix_comes_back_when_switching_it_off_fails(fake, monkeypatch):  # noqa: F811
    fake.fx[2] = {0: Plugin("Fruity Limiter"), 1: Plugin("Fruity Compressor")}
    real, calls = fake.fl.bridge.batch, []

    def batch(ops, *a, **k):
        calls.append(ops)
        if len(calls) == 1:
            real(ops[:1])                                        # FL took one of two, then the answer was lost
            raise FLError("no answer")
        return real(ops, *a, **k)
    monkeypatch.setattr(fake.fl.bridge, "batch", batch)
    with pytest.raises(FLError), dynamics._mixes(fake.fl, [(2, 0, 1.0), (2, 1, 1.0)]):
        pass
    assert fake.fx[2][0].mix == fake.fx[2][1].mix == 1


def test_a_failed_search_puts_the_exact_value_back(fake):  # noqa: F811
    fx = fake.fl.track(2).fx[0]
    fake.fx[2][0].set("Threshold", 0.123456789)
    with pytest.raises(ValueError):
        fx.set("Threshold", "+50 dB")
    assert fake.fx[2][0].values["Threshold"] == 0.123456789


def test_a_tempo_in_the_wrong_unit_does_not_stay(fake, monkeypatch):  # noqa: F811
    def odd(v, as_int=False):                                    # this FL takes neither form for 92.5 BPM
        fake.tempo = 522000 if v > 1000 and v != 120000 else 10000 if v < 1000 else int(v)
    fake.mods["mixer"].setCurrentTempo = odd
    seen = []
    monkeypatch.setattr("fllink.tap.ask_until", lambda *a, **k: seen.append(fake.tempo))
    fake.fl.tempo(92.5)
    assert seen == [120000]                                      # what the song has while the user is asked


def test_tempo_at_reads_the_song_not_the_pattern(fake):  # noqa: F811
    fake.loop, seen = 0, []
    real = fake.mods["transport"].setSongPos
    fake.mods["transport"].setSongPos = lambda p, m: (seen.append((fake.loop, p)), real(p, m))
    assert fake.fl.tempo_at(5) == 120
    assert seen[0] == (1, 4 * 384) and fake.loop == 0 and fake.pos == 77


def test_channel_volume_stays_when_fl_cannot_reach_it(fake):  # noqa: F811
    ch = fake.fl.channel("Voc")
    ch.volume(value=0.4)
    with pytest.raises(FLError, match="as before"):
        ch.volume(db=20)
    assert fake.cvol[1] == 0.4


def test_swing_out_of_reach_leaves_the_control_and_asks(fake, monkeypatch):  # noqa: F811
    fake.rec[4] = 0.2
    monkeypatch.setattr(fake.mods["general"], "processRECEvent", lambda e, v, flags: None)   # FL does not take it
    monkeypatch.setattr("fllink.tap.ask_until", lambda *a, **k: True)
    assert fake.fl.swing(70)["via"] == "user (FLLink Tap)" and fake.rec[4] == 0.2


def _add_channel(f, at, name):
    f.chan.insert(at, name)
    f.ctypes.insert(at, 0)
    f.targets.insert(at, 0)
    f.gens = {c + (c >= at): g for c, g in f.gens.items()}
    f.cvol = {c + (c >= at): v for c, v in f.cvol.items()}


def test_restore_follows_channels_that_moved(fake):  # noqa: F811
    fake.gens[1] = {"presets": [], "cur": 0, "params": {"Cutoff": (0.5, "50%")}}
    fake.fl.channel("Voc").volume(value=0.4)
    snap = fake.fl.snapshot("before")
    _add_channel(fake, 1, "New")                                 # a clone lands right behind its source
    fake.gens[1] = {"presets": [], "cur": 0, "params": {"Cutoff": (0.9, "90%")}, "name": "Other"}
    fake.cvol[1] = 0.7
    fake.cvol[2] = 0.1
    fake.fl.restore(snap)
    assert fake.chan == ["808", "New", "Voc"] and fake.targets == [1, 0, 2]
    assert fake.cvol[1] == 0.7 and fake.cvol[2] == 0.4
    assert fake.gens[1]["params"]["Cutoff"][0] == 0.9 and fake.gens[2]["params"]["Cutoff"][0] == 0.5


def test_restore_skips_channels_it_cannot_tell_apart(fake):  # noqa: F811
    fake.chan[:] = ["Kick", "Kick"]
    snap = fake.fl.snapshot("before")
    _add_channel(fake, 0, "New")
    fake.cvol = {0: 0.1, 1: 0.2, 2: 0.3}
    r = fake.fl.restore(snap)
    assert fake.cvol == {0: 0.1, 1: 0.2, 2: 0.3} and fake.chan == ["New", "Kick", "Kick"]
    assert len([s for s in r["skipped"] if "cannot tell it apart" in s]) == 2


def test_a_vst_channel_is_read_in_pages_without_fls_midi_slots(fake, monkeypatch):  # noqa: F811
    fake.gens[1] = {"presets": [], "cur": 0, "params": {f"P{i}": (0.5, "50%") for i in range(4240)}}
    sizes, real = [], fake.fl.bridge.batch
    monkeypatch.setattr(fake.fl.bridge, "batch", lambda ops, *a, **k: (sizes.append(len(ops)), real(ops, *a, **k))[1])
    rows = fake.fl._channel_state()
    assert len(rows[1]["params"]) == 4096 and rows[0]["params"] == [] and max(sizes) <= 300


def test_a_sidechain_route_that_stays_loud_is_removed(fake):  # noqa: F811
    fake.mods["mixer"].setRouteToLevel = lambda a, b, v: None    # FL keeps its 0 dB
    with pytest.raises(FLError, match="removed it"):
        fake.fl.sidechain("Kick", "Vocals")
    assert (1, 2) not in fake.routes


def test_a_command_fl_answers_too_late_never_runs(fake):  # noqa: F811
    """FLLink gave up on a call FL postponed to OnIdle and reported a failure; the next command drops it."""
    ns, box = fake.ns, fake.fl.bridge.folder
    fake.strict_idle = True
    event = types.SimpleNamespace(status=0xBF, data1=119, data2=127, handled=False)
    late = {"id": "late", "ops": [["patterns.setPatternName", [1, "Late"]]]}
    (box / "command.json").write_text(json.dumps(late), encoding="utf-8")
    ns["OnMidiMsg"](event)                                       # FL never calls OnIdle
    (box / "command.json").write_text(json.dumps({"id": "next", "ops": [["patterns.patternNumber", []]]}), encoding="utf-8")
    ns["OnMidiMsg"](event)
    fake.in_idle = True
    ns["OnIdle"]()
    assert fake.pats[1] == "Intro"


def test_automation_clip_between_the_other_channels_is_found(fake, monkeypatch):  # noqa: F811
    from fllink import sections
    monkeypatch.setattr(sections, "_clips", lambda fl: [{"channel": 1}])

    def user(fl, text, done, *a, **k):                           # FL puts the new clip's channel in the middle
        assert done() is None
        _add_channel(fake, 1, "Cutoff")
        fake.ctypes[1] = 5
        return done()
    monkeypatch.setattr("fllink.tap.ask_until", user)
    r = fake.fl.ensure_automation("Sweep", "the Cutoff knob")
    assert r["index"] == 1 and fake.chan == ["808", "Sweep", "Voc"]


def test_listen_plays_on_when_the_song_played_before(fake):  # noqa: F811
    fake.playing, fake.pos = True, 1000
    fake.fl.listen((1, 3), hear=False)
    assert fake.playing and fake.pos == 1000
