"""Sidechain: the ducking measurement and the set-up flow (the user's click in FLLink Tap simulated)."""
import numpy as np
import pytest
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import sidechain as sc
from fllink.bridge import FLError

RATE = 48000


def _kick_and_bass(duck_db: float, hits=(0.5, 1.0, 1.5, 2.0)):
    t = np.arange(int(2.5 * RATE)) / RATE
    kick = np.zeros_like(t)
    bass = 0.3 * np.sin(2 * np.pi * 55 * t)
    for h in hits:
        i = int(h * RATE)
        kick[i: i + int(0.08 * RATE)] = 0.8 * np.sin(2 * np.pi * 60 * t[: int(0.08 * RATE)])
        bass[i: i + int(0.12 * RATE)] *= 10 ** (-duck_db / 20)
    return kick[:, None].repeat(2, 1), bass[:, None].repeat(2, 1)


def test_ducking_is_measured_after_each_hit():
    kick, bass = _kick_and_bass(6)
    r = sc.ducking_db(kick, bass, RATE)
    assert r["hits"] == 4 and 5 <= r["ducking_db"] <= 7
    kick, bass = _kick_and_bass(0)
    assert sc.ducking_db(kick, bass, RATE)["ducking_db"] < 0.5
    assert sc.ducking_db(np.zeros((RATE, 2)), bass[:RATE], RATE) == {"hits": 0, "ducking_db": None}


def test_sidechain_routes_sets_up_and_checks(fake, monkeypatch):  # noqa: F811
    fl = fake.fl
    monkeypatch.setattr("fllink.tap.confirmed", lambda: True)           # the user clicks "Done"
    measured = iter([{"hits": 8, "ducking_db": 0.4}, {"hits": 8, "ducking_db": 4.2}])
    monkeypatch.setattr(sc, "measure", lambda *a: next(measured))
    r = fl.sidechain("Kick", "Vocals")
    assert r["ok"] and r["ducking_db"] == 4.2 and (1, 2) in fake.routes and fake.routes[1, 2] == 0.0
    assert any(f.name == "Fruity Limiter" for f in fake.fx[2].values())
    monkeypatch.setattr(sc, "measure", lambda *a: {"hits": 8, "ducking_db": 0.2})
    with pytest.raises(FLError, match=r"ducks only 0\.2 dB"):
        fl.sidechain("Kick", "Vocals")
    monkeypatch.setattr(sc, "measure", lambda *a: {"hits": 0, "ducking_db": None})
    with pytest.raises(FLError, match="plays no hits"):
        fl.sidechain("Kick", "Vocals")
