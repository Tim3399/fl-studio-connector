"""Maximus' controls are found by the names FL gives them. All names here are invented: the real ones are not known yet."""
import numpy as np
import pytest
from fake_fl import Plugin, choice, exp, lin, none
from test_fllink import fake  # noqa: F401 - the fixture

from fllink.fx.maximus import Maximus, role

RATE = 48000
ONOFF = choice("Off", "On")
STATE = choice("On", "Comp off", "Muted", "Off")


def _long():
    out = {}
    for b in ("Low", "Mid", "High", "Master"):
        out |= {f"{b} - Pre gain": lin(-24, 24, " dB"), f"{b} - Post gain": lin(-24, 24, " dB"),
                f"{b} - Attack": exp(.1, 500, " ms", 1), f"{b} - Release": exp(1, 4000, " ms", 1),
                f"{b} - Release 2": exp(1, 4000, " ms", 1), f"{b} - Curve": choice(*"12345678"),
                f"{b} - Peak/RMS": choice("Peak", "RMS"), f"{b} - Threshold": none,
                f"{b} - Stereo separation": lambda v: "Off" if v == .5 else "separated" if v < .5 else "merged",
                f"{b} - Comp off": ONOFF}
    return out | {"Low cutoff": exp(20, 1000, " Hz", 1), "High cutoff": exp(200, 18000, " Hz", 1),
                  "Low cut": exp(10, 200, " Hz", 1), "Low slope": choice("12 dB", "24 dB"), "LMH delay": lin(0, 20, " ms"),
                  "LMH mix": lin(0, 100, "%"), "Linear phase": ONOFF, "Something new": none}


def _short():
    out = {}
    for b in ("LOW", "MID", "HIGH", "MASTER"):
        out |= {f"{b} PRE": lin(-24, 24, "dB"), f"{b} ATT": exp(.1, 500, "ms", 1), f"{b} REL2": exp(1, 4000, "ms", 1),
                f"{b} state": STATE}
    return out | {"LOW": exp(20, 1000, "Hz", 1), "HIGH": exp(200, 18000, "Hz", 1)}


@pytest.fixture(params=[_long, _short], ids=["long", "short"])
def fx(request, fake, monkeypatch):  # noqa: F811
    return _load(fake, monkeypatch, request.param())


def _load(fake, monkeypatch, names):  # noqa: F811
    monkeypatch.setitem(Plugin.KINDS, "Maximus", names)
    fake.fx[2] = {0: Plugin("Maximus")}
    for n in names:
        if "state" in n or "omp off" in n or n.endswith(" mode"):
            fake.fx[2][0].set(n, 0.0)
    fx = fake.fl.track("Vocals").fx[0]
    assert isinstance(fx, Maximus)
    fx.fake = fake
    return fx


def test_controls_are_set_in_real_units_under_either_naming(fx):
    fx.band("low", pre=3, attack=5, release2=200).band("master", pre=-2).crossovers(120, 5000)
    assert not fx.problems and set(fx.report) == {"low.pre", "low.attack", "low.release2", "master.pre",
                                                  "low_crossover", "high_crossover"}
    m = fx.mapping()["found"]
    assert abs(float(m["low.pre"]["display"].rstrip(" dB")) - 3) < .1 and m["mid.pre"]["display"].startswith("0.0")
    low, high = fx.crossovers()
    assert abs(low - 120) < 2 and abs(high - 5000) < 50


def test_compression_is_switched_per_band_and_muted_bands_stay(fx):
    off = fx.compression_off()
    before = dict(fx.fake.fx[2][0].values)
    assert len(off) == 4 and before == fx.fake.fx[2][0].values
    fx.compression("low", False)
    assert not fx.problems and len(fx.compression_off()) == 3
    fx.compression("low", True)
    assert not fx.problems and fx.compression_off() == off


def test_a_muted_band_is_not_brought_back(fake, monkeypatch):  # noqa: F811
    fx = _load(fake, monkeypatch, _short())
    fx.set("MID state", "Muted")
    assert "MID state" not in fx.compression_off()
    fx.compression("mid", True)
    assert "Muted" in fx.problems["mid.compression"] and fx.get("MID state")["display"] == "Muted"


def test_choices_switches_and_separation(fake, monkeypatch):  # noqa: F811
    fx = _load(fake, monkeypatch, _long())
    fx.band("mid", curve=3, detection="RMS", separation=40).setup(low_slope=24, linear_phase=True, lookahead=4, lmh_mix=80, low_cut=30)
    assert not fx.problems, fx.problems
    assert fx.get("Mid - Curve")["display"] == "3" and fx.get("Mid - Peak/RMS")["display"] == "RMS"
    assert fx.get("Mid - Stereo separation")["display"] == "separated" and fx.get("Low slope")["display"] == "24 dB"
    assert fx.get("LMH mix")["display"].startswith("80") and fx.get("Linear phase")["display"] == "On"
    fx.band("mid", saturation=5)
    assert "unit is unknown" in fx.problems["mid.saturation"]


@pytest.mark.parametrize("extra, key, why", [
    ({"Low Pre": lin(-24, 24, " dB")}, "low.pre", "several"),                       # two claim it
    ({"Low - Pre gain": lin(0, 100, "%")}, "low.pre", "not a value in db"),         # the wrong unit
    ({"Low - Pre gain": none}, "low.pre", "not a value in db"),                     # no value at all
])
def test_what_is_not_clear_is_not_set(fake, monkeypatch, extra, key, why):  # noqa: F811
    fx = _load(fake, monkeypatch, _long() | extra)
    before = dict(fake.fx[2][0].values)
    fx.band("low", pre=3)
    assert why in fx.problems[key] and key not in fx.report and fake.fx[2][0].values == before
    assert "NOT SET" in repr(fx)


def test_unknown_names_leave_everything_alone(fake, monkeypatch):  # noqa: F811
    fx = _load(fake, monkeypatch, {"Band 1 A": lin(0, 1), "Low": none, "Param 7": none})
    before = dict(fake.fx[2][0].values)
    fx.band("low", pre=3).crossovers(100, 4000).compression("all", False)
    assert not fx.report and len(fx.problems) == 7 and fake.fx[2][0].values == before
    assert fx.crossovers() is None and fx.mapping()["unassigned"] == ["Band 1 A", "Low", "Param 7"]
    with pytest.raises(ValueError, match="COMP OFF is not clear"):
        fx.compression_off()


def test_crossovers_never_cross_on_the_way(fake, monkeypatch):  # noqa: F811
    fx = _load(fake, monkeypatch, _long())
    fx.crossovers(100, 400).crossovers(900, 5000)
    assert not fx.problems and list(fx.report)[-2:] == ["high_crossover", "low_crossover"]
    fx.crossovers(50, 300)
    assert not fx.problems and list(fx.report)[-2:] == ["low_crossover", "high_crossover"]
    for bad in ((500, 400), (900, None), (10, None)):
        with pytest.raises(ValueError, match="need 20"):
            fx.crossovers(*bad)


def test_names_are_read_strictly():
    assert role("Low cutoff", "120 Hz") == role("Low-mid crossover", "120 Hz") == ("", "low_crossover")
    assert role("Low cut", "20 Hz") == ("", "low_cut") and role("Low", "On") == ("low", "state")
    assert role("HighRelease2", "9 ms") == ("high", "release2") and role("Mid freq", "500 Hz") is None
    for other in ("Pre", "Low pre delay", "Lowpass", "Low high pre", "Low", "Master mid mode"):
        assert role(other, "1") is None, other


def test_command_loads_reuses_and_rejects_typos(fake, monkeypatch):  # noqa: F811
    monkeypatch.setitem(Plugin.KINDS, "Maximus", _long())
    db = fake.tmp / "user" / "FL Studio" / "Presets" / "Plugin database" / "Effects" / "Any" / "Maximus.fst"
    db.write_bytes(b"x")
    t = fake.fl.track("Kick")
    with pytest.raises(TypeError, match="lokahead"):
        t.maximus(lokahead=3)
    assert not t.fx
    fx = t.maximus(low={"pre": 4, "compression": False}, crossovers=(150, 4000), low_cut=25)
    assert fx.added and not fx.problems and "low.compression" in fx.report
    assert not t.maximus(master={"post": 1}).added and len(t.fx) == 1
    with pytest.raises(TypeError, match="points of the curve"):
        fx.band("low", threshold=-20)


def test_dynamics_takes_crossovers_and_comp_off_from_the_plug_in(fake, monkeypatch):  # noqa: F811
    fx = _load(fake, monkeypatch, _long())
    fx.crossovers(150, 3000)
    fake.fx[0] = {4: fake.fx[2].pop(0)}
    m, seen = fake.fx[0][4], []

    def record(seconds, start):
        start()
        t = np.arange(int(seconds * RATE)) / RATE
        off = [n for n, v in m.values.items() if n.endswith("Comp off") and v >= .5]
        seen.append((m.mix, len(off)))
        x = .3 * np.sin(2 * np.pi * 80 * t) * (1 if off else np.where(t % 2 < 1, .5, 1))
        return np.column_stack([x, x])
    monkeypatch.setattr(fake, "record", record)
    r = fake.fl.dynamics("Master", bars=(1, 3), off="compression")
    assert seen == [(1, 0), (1, 4)] and "read from FL" in r["bands"]
    assert abs(r["summary"]["low"]["hz"][1] - 150) < 3 and -6.3 < r["summary"]["low"]["max_reduction_db"] < -5.7
    assert not any(v >= .5 for n, v in m.values.items() if n.endswith("Comp off"))
    for n in list(m.values):
        if n.endswith("Comp off"):
            m.set(n, 1.0)
    with pytest.raises(ValueError, match="No band"):
        fake.fl.dynamics("Master", bars=(1, 3), off="compression")
    with pytest.raises(ValueError, match="for a Maximus"):
        fake.fx[0] = {4: Plugin("Fruity Limiter")}
        fake.fl.dynamics("Master", 4, (1, 3), off="compression")


def _fl26():
    """The names and display styles FL 26.1 shows on Windows (fllink learn, API 45)."""
    out = {"Low band frequency": exp(30, 16000, "Hz"), "Low band slope": choice("12dB", "24dB"),
           "High band frequency": exp(30, 16000, "Hz"), "High band slope": choice("12dB", "24dB"),
           "LMH lookahead delay": exp(1, 1000, "ms", 2), "LMH mix": lin(0, 100, "%", 0), "Low cut": choice("Off", "10Hz", "20Hz", "40Hz", "80Hz")}
    for b in ("Low band", "Mid band", "High band", "Master"):
        out |= {f"{b} mode": choice("on", "compression off", "muted", "off"), f"{b} pre gain": lin(-24, 24, "dB"),
                f"{b} post gain": lin(-24, 24, "dB"), f"{b} stereo separation": lambda v: "Original" if v == .5 else
                f"{abs(v - .5) * 200:.0f}% {'separated' if v < .5 else 'merged'}",
                f"{b} soft saturation threshold": lambda v: "No saturation" if v == .5 else "50% mode A",
                f"{b} soft saturation ceiling": lin(-24, 18, "dB"), f"{b} attack time": exp(1, 1000, "ms", 2),
                f"{b} release 2 time": exp(1, 2000, "ms", 2), f"{b} attack / release 2 curve": choice(*"12345678"),
                f"{b} release time": exp(1, 2000, "ms", 2), f"{b} release curve": choice(*"12345678"),
                f"{b} sustain window": exp(1, 1000, "ms", 2), f"{b} sustain mode": choice("PEAK", "RMS")}
    return out


def test_fl26_names_are_taken_as_they_are(fake, monkeypatch):  # noqa: F811
    fx = _load(fake, monkeypatch, _fl26())
    m = fx.mapping()
    assert not m["ambiguous"] and not m["unassigned"], m
    assert set(m["missing"]) == {f"{b}.solo" for b in ("low", "mid", "high", "master")} | {"linear_phase"}
    fx.band("low", pre=3, curve=5, attack_curve=2, detection="RMS", ceiling=-1).crossovers(120, 5000)
    assert not fx.problems, fx.problems
    assert fx.get("Low band release curve")["display"] == "5" and fx.get("Low band sustain mode")["display"] == "RMS"
    assert fx.get("Low band attack / release 2 curve")["display"] == "2"
    fx.band("low", solo=True).setup(linear_phase=True)
    assert "FL 26.1 offers none" in fx.problems["low.solo"] and "FL 26.1 offers none" in fx.problems["linear_phase"]
    fx.compression("mid", False)
    assert fx.get("Mid band mode")["display"] == "compression off"
