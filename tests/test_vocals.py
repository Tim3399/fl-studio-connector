"""The vocal checks against a simulated FL that sings: synthetic voices only."""
import json

import flp_maker
import numpy as np
import pytest
import soundfile as sf
from fake_fl import Plugin
from test_fllink import fake  # noqa: F401 - the fixture
from test_unison import sing

from fllink import phrasing
from fllink.bridge import FLError

RATE, BAR = 48000, 384                                         # 120 BPM: a bar is 2 s
LEAD = [(57, .2, .6), (59, 1.2, .6), (61, 2.2, .6), (59, 3.2, .8), (57, 4.6, .8)]
DOUBLE = [(57.05, .22, .6), (62, 1.2, .6), (60.4, 2.2, .6), (59.04, 3.24, .8), (57, 4.85, .9)]
FIXED = [*DOUBLE[:2], (61.02, 2.2, .6), *DOUBLE[3:]]


@pytest.fixture
def choir(fake, tmp_path, monkeypatch):  # noqa: F811
    """Bars 5-7 (8..14 s): lead on track 1, double on track 2. The double's file has 3 s before the clip's start, and
    the same clip lies at bar 13 too."""
    f = fake
    f.song = {1: sing([(n, s + 8, d) for n, s, d in LEAD], 40), 2: sing([(n, s + 8, d) for n, s, d in DOUBLE], 40, level=.4)}
    files = {0: tmp_path / "lead.wav", 1: tmp_path / "double.wav"}
    sf.write(files[0], f.song[1][8 * RATE: 14 * RATE], RATE)
    sf.write(files[1], np.concatenate([np.zeros(3 * RATE), f.song[2][8 * RATE: 14 * RATE]]), RATE)
    f.ctypes, f.targets, f.chan = [4, 4], [1, 2], ["Lead", "Double"]
    f.project = tmp_path / "Song.flp"
    clips = [flp_maker.clip(4 * BAR, -1, 3 * BAR, 1)]
    for bar in (4, 12):
        raw = bytearray(flp_maker.clip(bar * BAR, -2, 3 * BAR, 2))
        raw[24:28] = (3 * 192).to_bytes(4, "little")           # 3 s cut off at the start
        clips.append(bytes(raw))
    f.clips = clips
    monkeypatch.setattr(flp_maker, "clip", lambda raw: raw)
    f.project.write_bytes(flp_maker.flp([(c,) for c in clips], None, {0: "Lead", 1: "Double"},
                                        samples={n: str(p) for n, p in files.items()}))
    monkeypatch.setenv("FLLINK_PROJECT", str(f.project))
    f.aligned, f.effect = True, None

    def record(seconds, start):
        at = int(f.pos / 96 / 2 * RATE)
        start()
        n = int(seconds * RATE)
        x = sum(f.song[t] for t in f.song if not f.solos or t in f.solos)[at: at + n]
        if f.effect:
            x = f.effect(x)
        return np.column_stack([x, x])
    monkeypatch.setattr(f, "record", record)
    return f


def test_the_diagnosis_reads_only_and_finds_the_one_mistake(choir):
    choir.changed, before, disk = 1, choir.fl.snapshot("a"), choir.project.read_bytes()
    r = choir.fl.compare_voices("Kick", "Vocals", (5, 8), key="F# minor")
    assert choir.saves == 0 and choir.changed == 1 and choir.project.read_bytes() == disk
    after = choir.fl.snapshot("b")
    assert before["tracks"] == after["tracks"] and choir.pos == 77 and choir.solos == set()
    assert r["counts"] == {"unison": 3, "detuned": 1, "harmony": 1}
    (c,) = r["candidates"]
    assert c["bar"] == pytest.approx(6.1, abs=.03) and c["song_time"] == pytest.approx(2.2, abs=.04)
    assert c["source_time"]["double"] == pytest.approx(5.2, abs=.05) and c["source_time"]["lead"] == pytest.approx(2.2, abs=.05)
    (step,) = r["plan"]["double"]
    assert step["to"] == "C#5" and step["cents"] == pytest.approx(60, abs=5) and r["plan"]["lead"] == []
    assert "bar 6.0" in step["do"] and "Alt" in step["do"]
    assert r["listen"][0]["bar"] == c["bar"] and sf.info(r["listen"][0]["file"]).duration > 3
    assert r["timing"][-1]["late"] == pytest.approx(.25, abs=.05) and r["control"]["verdict"] == "unison"
    assert any("unsaved changes" in w for w in r["warnings"])
    json.dumps(r)


def test_after_the_edit_the_same_places_are_measured_again(choir):
    first = choir.fl.compare_voices("Kick", "Vocals", (5, 8))
    choir.song[2] = sing([(n, s + 8, d) for n, s, d in FIXED], 40, level=.4)
    second = choir.fl.compare_voices("Kick", "Vocals", (5, 8), before=first)["compared_with_before"]
    assert second["fixed"] == 1 and second["new_candidates"] == [] == second["got_worse"]
    assert second["candidates"][0]["before_cents"] < -50 and abs(second["candidates"][0]["now_cents"]) < 10
    assert set(second["ab"]) == {"lead", "double", "mix"} and "true_peak_db" in second["ab"]["mix"]["difference"]
    with pytest.raises(ValueError, match="same bars"):
        choir.fl.compare_voices("Kick", "Vocals", (5, 7), before=first["files"]["report"])


def test_no_file_times_when_the_clip_does_not_match(choir, tmp_path):
    sf.write(tmp_path / "double.wav", np.concatenate([np.zeros(3 * RATE), sing([(n, s * 1.2, d * 1.2) for n, s, d in DOUBLE], 8)]), RATE)
    r = choir.fl.compare_voices("Kick", "Vocals", (5, 8), mix=False)
    assert r["plan"]["double"][0]["source_time"] is None and "find it by ear" in r["plan"]["double"][0]["do"]
    assert any("does not match the recording" in w for w in r["warnings"]) and "mix" not in r["files"]


def test_the_wanted_relation_is_respected(choir):
    r = choir.fl.compare_voices("Kick", "Vocals", (5, 8), intent=[(5, 6, "unison"), (6, 8, "free")])
    assert [c["bar"] for c in r["candidates"]] == [pytest.approx(5.6, abs=.03)]
    with pytest.raises(ValueError, match="intent is one of"):
        choir.fl.compare_voices("Kick", "Vocals", (5, 8), intent="same")


def test_files_work_without_the_playlist(choir, tmp_path):
    r = choir.fl.compare_voices(tmp_path / "lead.wav", tmp_path / "lead.wav", (5, 8))
    assert r["counts"] == {"unison": 5} and r["candidates"] == [] and choir.passes == []
    sf.write(tmp_path / "none.wav", np.zeros(RATE * 3), RATE)
    with pytest.raises(FLError, match="no held note"):
        choir.fl.compare_voices(tmp_path / "lead.wav", tmp_path / "none.wav", (5, 8))


def _pitcher(f, track=2):
    p = Plugin("Pitcher")
    for n in p.fn:
        if n.startswith("Key "):
            p.set(n, 0.0 if n.split()[1] in ("A", "B", "C#", "D", "E", "F#", "G#") else 1.0)
    f.fx[track] = {0: p, 1: Plugin("Fruity Compressor")}
    return p


def test_pitcher_is_measured_not_believed(choir):
    p = _pitcher(choir)
    tuned = sing([(n, s + 8, d) for n, s, d in FIXED], 40, level=.4)
    sung = choir.song[2]
    choir.effect = lambda x: x
    r = choir.fl.pitcher_check("Vocals", (5, 8))
    assert r["acts"] is False and any("sounds the same" in w for w in r["warnings"]) and r["bypass_all"] == "50"
    real = choir.record

    def record(seconds, start):
        choir.song[2] = tuned if p.mix else sung
        return real(seconds, start)
    choir.record = record
    r = choir.fl.pitcher_check("Vocals", (5, 8))
    assert r["acts"] and r["allowed"] == ["C#", "D", "E", "F#", "G#", "A", "B"] and p.mix == 1
    assert [n["moved_cents"] for n in r["notes"]][2] == pytest.approx(62, abs=6) and r["off_target_cents"] < 8
    p.mix = 0
    assert "mix 0" in choir.fl.pitcher_check("Vocals", (5, 8))["note"]
    with pytest.raises(ValueError, match="0 Pitchers"):
        choir.fl.pitcher_check("Kick", (5, 8))


def test_different_pitchers_are_named(choir):
    _pitcher(choir, 1).set("Key C Bypass", 0.0)
    _pitcher(choir, 2)
    r = choir.fl.compare_voices("Kick", "Vocals", (5, 8), mix=False)
    assert any("allow different notes" in w for w in r["warnings"]) and set(r["pitchers"]) == {"lead", "double"}


def test_the_vocal_check_puts_it_together(choir):
    _pitcher(choir)
    choir.fx[2][2] = Plugin("Fruity Parametric EQ 2")
    r = choir.fl.vocal_check("Vocals", (5, 8), double="Kick", key="F# minor")
    assert r["chain"]["differs"] == ["Fruity Parametric EQ 2 (slot 2) runs after Fruity Compressor (slot 1)"]
    assert r["pitcher"]["acts"] is False and r["compression"][0]["plugin"] == "Fruity Compressor"
    assert set(r["compression"][0]["bands"]) == {"low", "mid", "high"} and "most_db" in r["compression"][0]["whole_level"]
    assert r["double"]["candidates"] and r["next"][0].startswith("Pitch first") and choir.saves == 0
    assert all(p.mix == 1 for p in choir.fx[2].values())
    json.dumps(r)


def test_phrases_endings_and_breaths():
    rng = np.random.default_rng(3)
    x = sing([(57, .5, 1), (59, 1.55, 1), (57, 4, 1), (59, 5.05, 1), (57, 8, 1, .5), (59, 9.05, 1, .5),
              (57, 12, 1), (59, 13.05, .6, .25)], 15)
    air = rng.normal(0, 1, int(.4 * RATE))
    air = np.convolve(air, np.ones(12) / 12, "same")           # duller than an S
    x[int(3.5 * RATE):][:len(air)] += .06 * air * np.hanning(len(air)) ** .3
    r = phrasing.find(x, RATE)
    assert len(r["phrases"]) == 4 and [p["time"] for p in r["uneven"]] == [pytest.approx(8, abs=.05)]
    assert r["uneven"][0]["gain_db"] == pytest.approx(6, abs=.7)
    assert [e["time"] for e in r["endings"]] == [pytest.approx(13.05, abs=.05)]
    assert [b["time"] for b in r["breaths"]] == [pytest.approx(3.5, abs=.1)]
    assert phrasing.noisy(x, RATE) == [] and phrasing.find(np.zeros(RATE), RATE)["phrases"] == []


def test_loud_places_without_a_pitch():
    x = sing([(57, .5, 1.5), (59, 3, 1)], 5)
    rough = np.convolve(np.random.default_rng(4).normal(0, .3, int(.5 * RATE)), np.ones(24) / 24, "same")
    x[int(2.2 * RATE):][:len(rough)] += rough
    (hit,) = phrasing.noisy(x, RATE)
    assert hit["time"] == pytest.approx(2.2, abs=.06) and hit["length"] == pytest.approx(.5, abs=.08)
