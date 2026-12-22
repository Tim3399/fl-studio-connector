"""The effect timeline: a known gain change per band is found back, on its own and through the simulated FL."""
import csv
import json
import xml.etree.ElementTree as ET

import numpy as np
import pytest
from fake_fl import Plugin
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import cli, dynamics
from fllink.bridge import FLError

RATE = 48000


def _signals(shift=0, side=False):
    """80 Hz and 6 kHz; the effect takes 6 dB off the low band in second 1..2 and has 0.9 output gain."""
    t = np.arange(4 * RATE) / RATE
    noise = np.random.default_rng(1).normal(0, .001, len(t))               # so that the passes fit at one shift only
    low, high = 0.3 * np.sin(2 * np.pi * 80 * t), 0.1 * np.sin(2 * np.pi * 6000 * t) + noise
    duck = np.where((t >= 1) & (t < 2), 10 ** (-6 / 20), 1.0)
    dry, wet = low + high, 0.9 * (low * duck + high)
    wet = np.concatenate([np.zeros(shift), wet])[: len(wet)]
    return tuple(np.column_stack([x, -x if side else x]) for x in (dry, wet))


@pytest.mark.parametrize("side", [False, True], ids=["mid", "side"])
def test_reduction_is_found_per_band_and_in_time(side):
    dry, wet = _signals(0 if side else 96, side)
    r = dynamics.timeline(dry, wet, RATE, (200, 4000), start_bar=17, seconds_per_bar=2)
    low, high = r["summary"]["low"], r["summary"]["high"]
    assert -6.3 <= low["max_reduction_db"] <= -5.7 and 17.45 <= low["max_at_bar"] <= 18.05
    assert abs(low["resting_change_db"] + 0.92) < 0.1 and 0.23 <= low["time_reduced_over_1db"] <= 0.28
    assert high["max_reduction_db"] > -0.5 and r["moments"]["high"] == []
    assert [b["bar"] for b in r["per_bar"]] == [17, 18] and r["per_bar"][0]["low_max_db"] < -5.7
    assert r["per_bar"][1]["low_mean_db"] > -0.3 and all(17.4 <= m["bar"] <= 18.05 for m in r["moments"]["low"])


def test_shift_is_found_in_both_directions():
    x = np.random.default_rng(0).normal(0, .1, (3 * RATE, 2))
    for a, b in ((x[500:], x), (x, x[500:])):
        d, w, match = dynamics.align(a, b, RATE)
        assert np.allclose(d, w) and match > .98
    assert dynamics.align(x, np.random.default_rng(9).normal(0, .1, x.shape), RATE)[2] < .1


def test_long_signals_are_filtered_in_pieces_without_seams(monkeypatch):
    x = np.random.default_rng(0).normal(0, .1, (4 * RATE, 2))
    whole = dynamics._levels(x, RATE, 200, 4000)
    monkeypatch.setattr(dynamics, "CHUNK", 1.0)
    assert np.allclose(dynamics._levels(x, RATE, 200, 4000), whole, atol=.01)


def test_bands():
    assert dynamics.split((120, 5000)) == {"low": (20, 120), "mid": (120, 5000), "high": (5000, 20000), "total": (20, 20000)}
    assert list(dynamics.split((500,))) == ["20-500Hz", "500-20000Hz", "total"]
    for bad in ((5000, 120), {"a": (0, 100)}, {}):
        with pytest.raises(ValueError, match="Bands"):
            dynamics.split(bad)


def test_silence_gives_no_numbers(tmp_path):
    x = np.zeros((RATE, 2))
    r = dynamics.timeline(x, x, RATE)
    assert r["summary"]["low"]["max_reduction_db"] is None and r["rows"][0]["low_change_db"] is None
    ET.parse(dynamics.save(r, tmp_path / "v1.2 quiet")["svg"])  # noqa: S314 - our own file
    assert (tmp_path / "v1.2 quiet.csv").is_file()


@pytest.fixture
def maximus(fake, monkeypatch):  # noqa: F811
    """Maximus on the master in front of a limiter. "Comp" is an invented parameter name: the real ones are unknown."""
    monkeypatch.setitem(Plugin.KINDS, "Maximus", {"Comp": lambda v: "On" if v >= .5 else "Off"})
    fake.fx[0] = {1: Plugin("Maximus"), 2: Plugin("Fruity Limiter")}
    fake.fx[0][1].mix, fake.takes = .9, []
    dry, wet = _signals()

    def record(seconds, start):
        start()
        m, lim = fake.fx[0][1], fake.fx[0][2]
        fake.takes.append((m.mix, m.values["Comp"], lim.mix, set(fake.solos)))
        x = dry if m.mix == 0 else wet if m.values["Comp"] >= .5 else .9 * dry
        return np.resize(x, (int(seconds * RATE), 2))
    monkeypatch.setattr(fake, "record", record)
    return fake


def test_two_passes_without_the_limiter_behind_it(maximus, tmp_path):
    f = maximus
    r = f.fl.dynamics("Master", bars=(1, 3), file=tmp_path / "comp")
    assert [t[0] for t in f.takes] == [.9, 0] and [t[2] for t in f.takes] == [0, 0]
    assert f.fx[0][1].mix == .9 and f.fx[0][2].mix == 1 and not f.playing
    assert r["bypassed_meanwhile"] == ["Fruity Limiter (track 0, slot 2)"] and "warning" not in r
    assert -6.4 <= r["summary"]["low"]["max_reduction_db"] <= -5.6 and r["compared_with"] == "mix 0"
    with open(r["files"]["csv"], encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["bar"] == "1.0" and float(min(rows, key=lambda x: float(x["low_reduction_db"]))["low_reduction_db"]) < -5.6
    with open(r["files"]["json"], encoding="utf-8") as fh:
        assert json.load(fh)["plugin"] == "Maximus"
    assert "low" in "".join(ET.parse(r["files"]["svg"]).getroot().itertext())  # noqa: S314 - our own file


def test_switching_the_compression_off_measures_it_alone(maximus):
    r = maximus.fl.dynamics("Master", bars=(1, 3), off={"Comp": 0.0})
    assert [t[:2] for t in maximus.takes] == [(.9, .5), (.9, 0)] and maximus.fx[0][1].values["Comp"] == .5
    low = r["summary"]["low"]
    assert low["resting_change_db"] is None and -6.3 <= low["max_reduction_db"] <= -5.7      # 0.9 gain is in both passes


def test_everything_is_put_back_when_the_second_pass_fails(maximus, monkeypatch):
    good = maximus.record

    def record(seconds, start):
        if maximus.takes:
            raise FLError("no take")
        return good(seconds, start)
    monkeypatch.setattr(maximus, "record", record)
    with pytest.raises(FLError, match="no take"):
        maximus.fl.dynamics("Master", bars=(1, 3))
    assert maximus.fx[0][1].mix == .9 and maximus.fx[0][2].mix == 1


def test_wrong_calls_fail_before_recording(maximus):
    fl = maximus.fl
    for call in (lambda: fl.dynamics("Vocals", bars=(1, 3)), lambda: fl.dynamics("Master", 7, (1, 3)),
                 lambda: fl.dynamics("Master", bars=(1, 3), bands=(9, 1)),
                 lambda: fl.dynamics("Master", bars=(1, 3), off={"Nope": 1})):
        with pytest.raises(ValueError):
            call()
    maximus.fx[0][1].mix = 0
    with pytest.raises(ValueError, match="mix 0"):
        fl.dynamics("Master", bars=(1, 3))
    assert maximus.takes == []


def test_a_track_plays_solo_with_everything_behind_it_bypassed(maximus):
    f = maximus
    f.fx[2] = {0: Plugin("My VST"), 1: f.fx[0][1], 3: Plugin("Fruity Limiter")}
    f.fx[3] = {0: Plugin("Fruity Reeverb 2")}                              # Vocals send into the Reverb Bus
    f.fl.dynamics("Vocals", bars=(1, 3))
    assert [t[3] for t in f.takes] == [{2}, {2}]
    rows = f.fl.scan()
    assert dynamics.behind(rows, 2, 1) == [(0, 1, .9), (0, 2, 1), (2, 3, 1), (3, 0, 1)]
    f.routes[2, 3] = 0                                                     # a sidechain link carries no sound
    assert all(t != 3 for t, *_ in dynamics.behind(f.fl.scan(), 2, 1))


def test_passes_that_play_differently_get_a_warning(maximus, monkeypatch):
    rng = np.random.default_rng(0)

    def record(seconds, start):
        start()
        return rng.normal(0, .1, (int(seconds * RATE), 2))
    monkeypatch.setattr(maximus, "record", record)
    assert "not alike" in maximus.fl.dynamics("Master", bars=(1, 3))["warning"]


def test_command_line(maximus, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cli, "FL", lambda: maximus.fl)
    cli.main(["dynamics", "Master", "1-3", "--bands", "150,3000", "--out", str(tmp_path / "x")])
    out = json.loads(capsys.readouterr().out)
    assert out["summary"]["low"]["hz"] == [20, 150] and (tmp_path / "x.svg").is_file()


def test_whole_song_is_accepted(maximus):
    assert maximus.fl.dynamics("Master")["bars"] == "full"
