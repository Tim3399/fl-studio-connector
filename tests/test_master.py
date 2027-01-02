"""fl.master_to: the loop between measuring and the limiter, with a stand-in for the real-time recording."""
import types

import pytest
from test_fllink import fake  # noqa: F401 - the fixture

from fllink.bridge import FLError
from fllink.fx.base import parse_value


def _listening(f, monkeypatch, quiet=-20.0, crest=8.0):
    def listen(bars="full", hear=True, label=None, **_):
        lim = f.fl.track(0).limiter()
        gain = parse_value(lim.get("Gain")["display"])[0]
        ceiling = parse_value(lim.get("Limiter ceiling")["display"])[0]
        lufs = quiet + gain
        return types.SimpleNamespace(stats={"lufs": round(lufs, 1), "true_peak_db": round(min(lufs + crest, ceiling + 0.6), 1)})
    monkeypatch.setattr(f.fl, "listen", listen)


def test_master_reaches_loudness_and_true_peak(fake, monkeypatch):  # noqa: F811
    _listening(fake, monkeypatch)
    r = fake.fl.master_to(-14, -1, bars=(1, 9), hear=False)
    assert abs(r["lufs"] + 14) <= 0.5 and r["true_peak_db"] <= -1
    assert len(r["passes"]) >= 2 and r["passes"][0]["lufs"] == -20


def test_master_sets_everything_back_when_the_mix_is_too_quiet(fake, monkeypatch):  # noqa: F811
    _listening(fake, monkeypatch, quiet=-40)
    with pytest.raises(FLError, match="limiter gain"):
        fake.fl.master_to(-14, -1, bars=(1, 9), hear=False)
    with pytest.raises(ValueError):
        fake.fl.master_to(-2)
