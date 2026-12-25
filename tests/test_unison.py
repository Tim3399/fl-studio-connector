"""Lead against double on synthetic voices: only a real mistake may be called one."""
import numpy as np
import pytest

from fllink import unison

RATE = 48000


def sing(notes, seconds, rate=RATE, level=1.0):
    """[(midi, start, length)] or (midi, start, length, gain) with overtones, 10 ms fades."""
    x = np.zeros(int(seconds * rate))
    for midi, start, length, *gain in notes:
        t = np.arange(int(length * rate)) / rate
        f = 440 * 2 ** ((midi - 69) / 12)
        tone = sum(np.sin(2 * np.pi * k * f * t) / k for k in range(1, 6)) * 0.15 * (gain[0] if gain else 1)
        at = int(start * rate)
        x[at: at + len(t)] += tone * np.minimum(1, np.minimum(t, t[::-1]) / 0.01)
    return x * level


LEAD = [(57, .2, .6), (59, 1.2, .6), (61, 2.2, .6), (59, 3.2, .8), (57, 4.6, .8)]


def test_only_the_detuned_unison_is_a_candidate():
    """The acceptance test of 0.8.0: a harmony on purpose, one note off, one late ending."""
    double = [(57.05, .22, .6), (62, 1.2, .6), (60.4, 2.2, .6), (59.04, 3.24, .8), (57, 4.85, .9)]
    r = unison.compare(sing(LEAD, 6), sing(double, 6, level=.4), RATE)
    assert [p["verdict"] for p in r["pairs"]] == ["unison", "harmony", "detuned", "unison", "unison"]
    off = r["pairs"][2]
    assert off["cents"] == pytest.approx(-60, abs=4) and off["moves"]["double"] == pytest.approx(60, abs=4)
    assert off["confidence"] == "high" and off["target"] == "C#5"
    assert r["pairs"][4]["late"] == pytest.approx(.25, abs=.04) and r["pairs"][4]["ends_late"] > .3


def test_a_note_apart_is_marked_not_corrected():
    r = unison.compare(sing(LEAD, 6), sing([(57, 3.2, .8)], 6), RATE)["pairs"][0]
    assert r["verdict"] == "other note" and r["cents"] == pytest.approx(-200, abs=4)
    assert unison.judge(-200, [], "unison") == "detuned" and unison.judge(-60, [], "free") == "free"


def test_doubtful_notes_are_unclear():
    t = np.arange(RATE) / RATE
    slide = np.sin(2 * np.pi * np.cumsum(440 * 2 ** ((55 + 3 * t - 69) / 12)) / RATE) * .3
    x = np.zeros(6 * RATE)
    x[int(1.2 * RATE):][:RATE] = slide
    got = unison.compare(sing(LEAD, 6), x + sing([(57, .2, .6)], 6), RATE)["pairs"]
    assert all(p["verdict"] != "detuned" for p in got)
    short = unison.compare(sing(LEAD, 6), sing([(58.3, 1.25, .13), (57, .2, .6)], 6), RATE)["pairs"]
    assert [p["verdict"] for p in short] == ["unison", "unclear"] and "double: short" in short[1]["why"]
    faint = unison.compare(sing(LEAD, 6), sing([(57, .2, .6), (59, 1.2, .6), (60.4, 2.2, .6, .1)], 6), RATE)["pairs"]
    assert faint[2]["verdict"] == "unclear" and faint[2]["confidence"] == "low"


def test_octaves_count_as_unison_and_the_key_picks_the_target():
    r = unison.compare(sing([(57.4, .2, .8)], 2), sing([(68.8, .2, .8)], 2), RATE, key="F# minor")["pairs"][0]
    assert r["octaves"] == 1 and r["verdict"] == "detuned" and r["target"] == "A4"
    assert r["moves"]["lead"] == pytest.approx(-40, abs=4) and r["moves"]["double"] == pytest.approx(20, abs=4)
    assert any("the lead itself" in w for w in r["why"]) and r["confidence"] == "medium"


def test_the_envelope_tells_the_right_place_in_the_source():
    source, take = sing([(n, s + 7, d) for n, s, d in LEAD], 14, 44100), sing(LEAD, 6)
    ok, shift = unison.envelope_match(source, 44100, take, RATE, 7.05, 0, 6)
    assert ok > .95 and shift == pytest.approx(-.05, abs=.02)
    assert unison.envelope_match(source, 44100, take, RATE, 8.0, 0, 5)[0] < .7
    stretched = sing([(n, s * 1.2 + 7, d * 1.2) for n, s, d in LEAD], 15, 44100)
    assert unison.envelope_match(stretched, 44100, take, RATE, 7, 0, 6)[0] < .7
