"""Sibilants are found in a synthetic voice, and the de-esser is set, measured and undone through the simulated FL.

The simulated plug-in really compresses the recording above its crossover. Its parameter names are invented."""
import numpy as np
import pytest
import soundfile as sf
from fake_fl import Plugin, none
from scipy.signal import butter, sosfilt, sosfiltfilt
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import sibilance
from fllink.bridge import FLError
from fllink.fx.base import parse_value
from fllink.fx.multiband import MultibandCompressor, is_deesser, sort_names

RATE = 48000
NAME = "Fruity Multiband Compressor"
AT = (0.7, 1.6, 2.5, 3.3)                                                  # seconds at which an S of 0.12 s starts


def voice(seconds=4.0, s_level=0.12, low=6000, high=9000, seed=0):
    """A vowel (harmonics of 200 Hz, falling) with S sounds: noise between low and high instead of the vowel."""
    t = np.arange(int(seconds * RATE)) / RATE
    x = sum(0.2 / k ** 1.5 * np.sin(2 * np.pi * 200 * k * t + k) for k in range(1, 30))
    x += np.random.default_rng(seed + 1).normal(0, 1e-4, len(t))
    hiss = sosfiltfilt(butter(4, (low, high), "band", fs=RATE, output="sos"),
                       np.random.default_rng(seed).normal(0, 1, len(t)))
    hiss *= s_level / np.sqrt((hiss ** 2).mean())
    for a in AT:
        on = (t >= a) & (t < a + .12)
        x = np.where(on, hiss, x)
    return np.column_stack([x, x])


# ---- detection ----
def test_sibilants_are_found_with_time_bar_level_and_frequency():
    r = sibilance.find(voice(), RATE, start_bar=9, seconds_per_bar=2.0)
    assert r["found"] == 4 and [round(s["time"], 1) for s in r["sibilants"]] == list(AT)
    assert all(.1 <= s["length"] <= .15 and 5750 <= s["peak_hz"] <= 9250 for s in r["sibilants"])
    assert abs(r["sibilants"][1]["bar"] - 9.8) < .02 and 5250 <= r["from_hz"] <= 6500
    louder = sibilance.find(voice(s_level=.24), RATE)
    assert abs(louder["loudest_vs_voice_db"] - r["loudest_vs_voice_db"] - 6) < .3


def test_no_sibilants_in_a_vowel_silence_quiet_breath_or_a_very_short_clip():
    assert sibilance.find(voice(s_level=.0005), RATE)["found"] == 0
    for n in (2 * RATE, 100, 0):
        r = sibilance.find(np.zeros((n, 2)), RATE)
        assert r["found"] == 0 and r["voice_db"] is None and r["sibilants"] == []


def test_levels_are_dbfs_and_long_signals_have_no_seams():
    t = np.arange(25 * RATE) / RATE                                        # longer than one piece (20 s)
    p = sibilance.spectrum(0.5 * np.sin(2 * np.pi * 1000 * t), RATE).sum(axis=1)
    assert len(p) == 2499 and np.allclose(10 * np.log10(p), -9.03, atol=.05)


def test_compare_separates_sibilants_from_gain_and_dullness():
    x = voice()
    hi = sosfiltfilt(butter(4, 5000, "high", fs=RATE, output="sos"), x, axis=0)
    r = sibilance.compare(x, .5 * x, RATE, 5000, 20000)
    assert abs(r["reduction_db"]) < .1 and abs(r["voice_change_db"] + 6) < .1 and abs(r["voice_highs_db"]) < .1
    r = sibilance.compare(x, x - .5 * hi, RATE, 6000, 20000)               # an EQ: S and vowel both lose highs
    assert 5 < r["reduction_db"] < 6.5 and r["voice_highs_db"] < -4


# ---- parameter names ----
def test_names_are_sorted_by_words_in_several_spellings():
    want = {(b, c) for b in ("low", "mid", "high") for c in ("threshold", "ratio", "knee", "attack", "release", "gain")}
    edges = {("filter", e) for e in ("low_to", "mid_from", "mid_to", "high_from")}
    assert set(sort_names(list(Plugin.KINDS[NAME]))) == want | edges
    other = [f"{c} ({b})" for b in ("Low", "Mid", "High") for c in ("Thres", "Ratio", "Knee", "Att", "Rel", "Gain")]
    got = sort_names([*other, "LowFreq", "MidLowFreq", "MidHighFreq", "HighFreq"])
    assert set(got) == want | edges and got["filter", "mid_from"] == "MidLowFreq"


def test_unclear_names_are_never_guessed():
    assert sort_names(["Band 1 threshold", "Threshold", "Low Mid ratio", "Gain", "Low gain", "Low band volume"]) == {}
    assert sort_names(["Low freq", "High freq", "Mid freq"]) == {}         # not the four filter knobs


# ---- the plug-in class ----
def test_multiband_sets_bands_and_leaves_the_others_neutral(fake):  # noqa: F811
    t = fake.fl.track("Vocals")
    fx = t.multiband(low={"threshold": -24, "ratio": 3, "attack": 10, "release": 120, "gain": 2}, crossovers=(200, 4000))
    assert isinstance(fx, MultibandCompressor) and fx.added and fx.problems == {}
    show = {p["name"]: parse_value(p["display"]) for p in fx.params()}
    assert abs(show["Low band threshold"][0] + 24) < .1 and show["Low band ratio"][0] == 3
    assert show["Mid band ratio"][0] == show["High band ratio"][0] == 1 and show["High band gain"][0] == 0
    assert abs(show["Midband lower limit"][0] - 200) < 5 and abs(show["Highpass lower cutoff"][0] - 4000) < 50
    assert fx.compresses() == {"low"} and not is_deesser(fx)
    again = t.multiband(mid={"ratio": 2})
    assert again.slot == fx.slot and not again.added and again.compresses() == {"low", "mid"}


def test_dynamics_reads_the_crossovers_and_switches_the_ratios(sung):
    fx = sung.fl.track("Vocals").add(NAME)
    fx.neutral().crossovers(200, 5000).band("high", threshold=-40, ratio=4)
    r = sung.fl.dynamics("Vocals", fx.slot, (1, 3), off="compression")
    assert "read from FL" in r["bands"] and abs(r["summary"]["high"]["hz"][0] - 5000) < 100
    assert r["compared_with"]["parameters"] == {"High band ratio": "1"} and r["summary"]["high"]["max_reduction_db"] < -5
    assert fx.compresses() == {"high"}
    fx.set("Midband lower limit", "400 Hz")                                # a gap between low and mid
    assert fx.crossovers() is None


def test_values_outside_the_range_change_nothing(fake):  # noqa: F811
    fx = fake.fl.track("Vocals").multiband()
    before = fx.params()
    for bad in ({"threshold": -70}, {"ratio": .5}, {"attack": 500}, {"gain": 30}):
        with pytest.raises(ValueError, match="range"):
            fx.band("high", **bad)
    with pytest.raises(ValueError, match="bands are"):
        fx.band("treble", ratio=2)
    with pytest.raises(ValueError, match="Crossovers"):
        fx.crossovers(4000, 200)
    assert fx.params() == before


def test_filter_knobs_that_show_no_hz_are_left_alone(fake, monkeypatch):  # noqa: F811
    monkeypatch.setitem(Plugin.KINDS, NAME, {**Plugin.KINDS[NAME], "Midband lower limit": none})
    fx = fake.fl.track("Vocals").add(NAME)
    before = fx.params()
    fx.crossovers(200, 4000)
    assert len(fx.problems) == 4 and fx.report == {} and fx.params() == before


# ---- the whole flow ----
def _compress(x, fx):
    """The simulated plug-in: a feed-forward compressor on the band whose ratio is above 1."""
    v = {k: parse_value(fx.text(k)) for k in fx.fn}
    y = x.copy()
    for b, edge in (("High", ("Highpass lower cutoff", None)), ("Mid", ("Midband lower limit", "Midband upper limit"))):
        ratio, limit = v[f"{b} band ratio"][0], v[f"{b} band threshold"][0]
        if ratio <= 1 or fx.text(f"{b} band state") != "Active":
            continue
        lo, hi = v[edge[0]][0], v[edge[1]][0] if edge[1] else None
        part = sosfiltfilt(butter(2, (lo, hi) if hi else lo, "band" if hi else "high", fs=RATE, output="sos"), x, axis=0)
        env = np.sqrt(np.maximum(sosfilt(butter(1, 50, fs=RATE, output="sos"), (part ** 2).mean(axis=1)), 1e-12))
        over = np.maximum(20 * np.log10(env) - limit, 0)
        y += part * (10 ** (-over * (1 - 1 / ratio) / 20) - 1)[:, None]
    return y


@pytest.fixture
def sung(fake, monkeypatch):  # noqa: F811
    """Vocals (track 2) sings 4 seconds from bar 1; its fader is at -6 dB, so the threshold is not where it looks."""
    f, f.takes, f.sound, f.asked = fake, [], voice(), []
    f.vol[2] = .62

    def record(seconds, start):
        start()
        rack = f.fx[2]
        f.takes.append({s: p.mix for s, p in rack.items()})
        x = np.resize(f.sound, (int(seconds * RATE), 2))
        for _, p in sorted(rack.items()):
            if p.name == NAME and p.mix > 0:
                x = _compress(x, p)
        return x * .4
    monkeypatch.setattr(f, "record", record)
    monkeypatch.setattr("fllink.tap.confirmed", lambda: f.asked.append(1) or True)
    return f


def _racks(f):
    return [p for _, p in sorted(f.fx[2].items()) if p.name == NAME]


def test_the_sibilants_drop_by_what_was_asked_and_the_voice_stays(sung):
    r = sung.fl.deess("Vocals", bars=(1, 3), reduce=5)
    assert r["needed"] and r["ok"] and 4 <= r["reduction_db"] <= 6 and abs(r["voice_highs_db"]) < 1, r
    assert r["band"] == "high" and r["before"]["found"] == 4 and r["range_hz"][1] == 20000
    assert 3 < r["before"]["loudest_vs_voice_db"] - r["after"]["loudest_vs_voice_db"] < 7
    assert len(sung.takes) == 1 + len(r["tried"]) and "warnings" not in r and not sung.asked and not sung.playing
    assert sung.fx[2][0].mix == 1 and len(_racks(sung)) == 1 and not sung.solos


def test_a_second_run_reuses_the_de_esser_and_measures_without_it(sung):
    first = sung.fl.deess("Vocals", bars=(1, 3), reduce=4)
    again = sung.fl.deess("Vocals", bars=(1, 3), reduce=8)
    assert again["slot"] == first["slot"] and len(_racks(sung)) == 1
    assert again["before"] == first["before"] and 7 <= again["reduction_db"] <= 9


def test_a_multiband_compressor_for_other_work_is_not_taken_over(sung):
    t = sung.fl.track("Vocals")
    other = t.multiband(low={"threshold": -20, "ratio": 2}, high={"threshold": -10, "ratio": 2})
    values = dict(_racks(sung)[0].values)
    r = sung.fl.deess("Vocals", bars=(1, 3))
    assert r["slot"] != other.slot and _racks(sung)[0].values == values
    assert t.multiband(mid={"ratio": 2}).slot == other.slot                # and t.multiband leaves the de-esser alone


def test_a_narrow_range_uses_the_mid_band(sung):
    r = sung.fl.deess("Vocals", bars=(1, 3), freq=(5000, 10000))
    assert r["band"] == "mid" and r["range_hz"] == [5000, 10000] and r["ok"], (r["tried"], r["settings"])
    assert _racks(sung)[0].text("High band ratio").startswith("1.0")


def test_nothing_is_loaded_without_sibilants(sung):
    sung.sound = voice(s_level=.0005)
    r = sung.fl.deess("Vocals", bars=(1, 3))
    assert r["needed"] is False and _racks(sung) == [] and len(sung.takes) == 1


def test_a_plug_in_loaded_into_a_gap_is_measured_against_a_fresh_recording(sung):
    sung.fx[2] = {0: Plugin("Fruity Limiter"), 2: Plugin("Fruity Compressor")}
    r = sung.fl.deess("Vocals", bars=(1, 3))
    assert r["slot"] == 1 and sung.takes[1] == {0: 1, 1: 0, 2: 0} and sung.takes[2] == {0: 1, 1: 1, 2: 0}
    assert sung.fx[2][2].mix == 1 and "behind the de-esser" in r["warnings"][0]


def test_an_inactive_band_is_noticed_and_set_back(sung, monkeypatch):
    monkeypatch.setitem(Plugin.KINDS, NAME, {**Plugin.KINDS[NAME], "High band state": lambda v: "Bypass"})
    with pytest.raises(FLError, match="dropped by only"):
        sung.fl.deess("Vocals", bars=(1, 3))
    assert _racks(sung)[0].mix == 0


def test_a_failed_second_run_brings_the_old_setting_back(sung, monkeypatch):
    sung.fl.deess("Vocals", bars=(1, 3), reduce=4)
    p = _racks(sung)[0]
    values = dict(p.values)
    p.mix = .8
    good = sung.record

    def record(seconds, start):
        if len(sung.takes) >= 5 and p.mix > 0:
            raise FLError("no take")
        return good(seconds, start)
    sung.takes[:] = [{}] * 5
    monkeypatch.setattr(sung, "record", record)
    with pytest.raises(FLError, match="no take"):
        sung.fl.deess("Vocals", bars=(1, 3), reduce=10)
    assert p.mix == .8 and all(abs(p.values[k] - v) < 1e-3 for k, v in values.items())


def test_the_user_is_asked_for_what_scripts_cannot_set(sung, monkeypatch):
    kinds = dict(Plugin.KINDS[NAME])
    kinds["Upper thing"] = kinds.pop("Highpass lower cutoff")              # so the filter knobs are incomplete
    monkeypatch.setitem(Plugin.KINDS, NAME, kinds)
    cards = []

    def by_user(fl, steps, done, *a, **kw):
        cards.append(steps)
        p = _racks(sung)[0]
        for k, hz, (lo, hi) in (("Upper thing", 6000, (1000, 20000)), ("Midband upper limit", 6000, (1000, 20000))):
            p.set(k, float(np.log(hz / lo) / np.log(hi / lo)))
        p.fn = {("Highpass lower cutoff" if k == "Upper thing" else k): v for k, v in p.fn.items()}
        for store in (p.values, p.live):
            store["Highpass lower cutoff"] = store.pop("Upper thing")
        return True
    monkeypatch.setattr("fllink.tap.ask_until", by_user)
    r = sung.fl.deess("Vocals", bars=(1, 3))
    assert len(cards) == 1 and "highpass lower cutoff" in cards[0] and "HIGH threshold" not in cards[0]
    assert r["ok"] and "set by the user" in r["settings"]["filter high_from"]


def test_passes_that_play_differently_stop_it(sung, monkeypatch):
    n = []

    def record(seconds, start):
        start()
        n.append(1)
        return np.resize(voice(seed=len(n), s_level=.5), (int(seconds * RATE), 2)) * (1 if len(n) == 1 else [1, -1])
    monkeypatch.setattr(sung, "record", record)
    with pytest.raises(FLError, match="not alike"):
        sung.fl.deess("Vocals", bars=(1, 3))
    assert _racks(sung)[0].mix == 0


def test_wrong_calls_fail_before_recording(sung):
    fl = sung.fl
    for bad in ({"reduce": 0}, {"reduce": 30}, {"freq": 500}, {"freq": (9000, 5000)}, {"freq": ()}, {"passes": 0}, {"slot": 0}):
        with pytest.raises(ValueError):
            fl.deess("Vocals", bars=(1, 3), **bad)
    with pytest.raises(ValueError, match="own mixer track"):
        fl.deess("Master", bars=(1, 3))
    assert sung.takes == [] and _racks(sung) == []


def test_sibilance_of_a_track_a_clip_and_a_file(sung, tmp_path):
    r = sung.fl.sibilance("Vocals", bars=(1, 3))
    i = sung.fl.info()
    per_bar = i["ppb"] / i["ppq"] * 60 / i["tempo"]
    assert r["found"] >= 3 and all(abs(s["bar"] - 1 - s["time"] / per_bar) < .01 for s in r["sibilants"])
    sf.write(tmp_path / "v.wav", voice(), RATE)
    f = sung.fl.sibilance(str(tmp_path / "v.wav"))
    assert f["found"] == 4 and "bar" not in f["sibilants"][0]
    assert sung.fl.sibilance(sung.fl.listen((1, 3), hear=False))["found"] == 4
    (tmp_path / "x.wav").write_text("no")
    with pytest.raises(FLError, match="cannot read"):
        sung.fl.sibilance(tmp_path / "x.wav")
