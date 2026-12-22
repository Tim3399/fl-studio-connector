"""The effect timeline: a known gain change per band is found back, also when the passes start apart."""
import numpy as np
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import dynamics

RATE = 48000


def _signals(shift=0):
    t = np.arange(4 * RATE) / RATE
    low, high = 0.3 * np.sin(2 * np.pi * 80 * t), 0.1 * np.sin(2 * np.pi * 6000 * t)
    dry = low + high
    duck = np.where((t > 1) & (t < 2), 10 ** (-6 / 20), 1.0)             # 6 dB less in the low band, second 1..2
    wet = 0.9 * (low * duck) + 0.9 * high                                # and 0.9 output gain everywhere
    wet = np.concatenate([np.zeros(shift), wet])[: len(wet)]
    return dry[:, None].repeat(2, 1), wet[:, None].repeat(2, 1)


def test_reduction_is_found_per_band_and_in_time(tmp_path):
    dry, wet = _signals(shift=96)
    r = dynamics.timeline(dry, wet, RATE, {"low": (20, 200), "high": (4000, 20000)}, start_bar=17, seconds_per_bar=2)
    low, high = r["summary"]["low"], r["summary"]["high"]
    assert -6.6 <= low["max_reduction_db"] <= -5.4 and 17.5 <= low["max_at_bar"] <= 18
    assert abs(low["resting_change_db"] + 0.9) < 0.3 and 0.2 <= low["time_reduced_over_1db"] <= 0.3
    assert high["max_reduction_db"] > -0.5
    files = dynamics.save(r, tmp_path / "maximus")
    head = (tmp_path / "maximus.csv").read_text().splitlines()[0]
    assert head == "time,bar,low_change_db,low_reduction_db,high_change_db,high_reduction_db"
    assert files["json"].endswith("maximus.json")


def test_measure_records_with_and_without_the_effect_and_restores_mix(tmp_path, monkeypatch, fake):  # noqa: F811
    import types

    import soundfile as sf
    dry, wet = _signals()
    sf.write(tmp_path / "dry.wav", dry, RATE); sf.write(tmp_path / "wet.wav", wet, RATE)
    passes = []

    def listen(bars, solo=None, hear=True, label=None, **_):
        on = fake.fx[2][0].mix > 0
        passes.append((solo, on))
        return types.SimpleNamespace(path=tmp_path / ("wet.wav" if on else "dry.wav"))
    monkeypatch.setattr(fake.fl, "listen", listen)
    r = fake.fl.dynamics(2, 0, (17, 19), file=tmp_path / "out")
    assert passes == [(2, True), (2, False)] and fake.fx[2][0].mix == 1
    assert r["plugin"] == "Fruity Limiter" and r["summary"]["low"]["max_reduction_db"] < -5
    assert (tmp_path / "out.csv").is_file()
