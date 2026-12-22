"""Swing, plug-in mute and automation curves: found at run time, written only when the readback matches."""
import pytest
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import automation
from fllink.bridge import FLError


def _api(f, **extra):
    names = {m: sorted(n for n in dir(f.mods[m]) if not n.startswith("_")) for m in f.mods}
    for full, fn in extra.items():
        module, func = full.split(".")
        setattr(f.mods[module], func, fn)
        names[module].append(func)
    f.fl._api_names = names


def test_swing_finds_the_scale_by_readback(fake):  # noqa: F811
    box = {"v": 0}
    _api(fake, **{"patterns.getSwing": lambda: box["v"], "patterns.setSwing": lambda v: box.update(v=round(v))})
    r = fake.fl.swing(50)
    assert r == {"swing": 50, "raw": 64, "via": "patterns.setSwing", "checked": True}
    assert fake.fl.swing()["raw"] == 64


def test_swing_without_a_function_asks_on_the_tap_card(fake, monkeypatch):  # noqa: F811
    _api(fake)
    seen = []
    monkeypatch.setattr("fllink.tap.ask_until", lambda fl, steps, done, timeout, **k: seen.append(k["confirm"]) or True)
    assert fake.fl.swing(30) == {"swing": 30, "via": "user (FLLink Tap)", "checked": False} and seen == ["Done"]
    with pytest.raises(FLError, match="no readable swing"):
        fake.fl.swing()


def test_mute_uses_fl_when_it_can_and_the_mix_otherwise(fake):  # noqa: F811
    fx = fake.fl.track(2).fx[0]
    _api(fake)
    assert fx.mute() == {"muted": True, "via": "mix 0"} and fake.fx[2][0].mix == 0
    assert fx.mute(False)["via"] == "mix restored" and fake.fx[2][0].mix == 1
    muted = set()
    _api(fake, **{"mixer.isPluginMuted": lambda t, s: (t, s) in muted,
                  "mixer.setPluginMuteState": lambda t, s, v: (muted.add if v else muted.discard)((t, s))})
    assert fx.mute() == {"muted": True, "via": "mixer.setPluginMuteState"} and (2, 0) in muted
    assert fake.fx[2][0].mix == 1


def test_curve_is_linear_and_held_at_the_ends():
    pts = {17: 0.2, 25: 0.6, 33: 0.6}
    assert automation.curve(pts, 1) == 0.2 and automation.curve(pts, 21) == pytest.approx(0.4)
    assert automation.curve(pts, 40) == 0.6


def test_automate_arms_plays_disarms_and_checks(fake, monkeypatch):  # noqa: F811
    fx = fake.fl.track(2).fx[0]
    cards, sent = [], []
    monkeypatch.setattr("fllink.tap.ask_until", lambda fl, steps, done, timeout, **k: cards.append(steps) or True)
    fake.fl.tempo_wait = 0
    placed = []
    monkeypatch.setattr("fllink.sections.place_pattern", lambda fl, p, bar, track, t=None: placed.append((p, bar, track)))
    real, many, recorded = fake.fl.bridge.call, fake.fl.bridge.batch, set()

    def batch(ops, *a, **k):
        if fake.playing and ops[0][0] == "transport.getSongPos":
            fake.pos += 4 * 384                       # the song moves 4 bars per position read
            recorded.add(fake.pattern)
        return many(ops, *a, **k)
    monkeypatch.setattr(fake.fl.bridge, "batch", batch)

    def call(name, *args, **kw):
        if name == "plugins.setParamValue":
            sent.append(args[0])
        return real(name, *args, **kw)
    monkeypatch.setattr(fake.fl.bridge, "call", call)
    r = fake.fl.automate(fx, "Gain", {1: 0.2, 9: 0.8})
    assert "Arm recording" in cards[0] and "Switch FL's recording off" in cards[1] and not fake.playing
    assert sent and min(sent) >= 0.2 and max(sent) <= 0.8
    # FL records into the selected pattern: a new one of its own, never one of the song's
    (p, bar, track), = placed
    assert recorded == {p} and fake.pats[p] == "Gain 1-9" == r["pattern"] and (bar, track) == (1, "Automation")
    assert fake.pattern == 1 and fake.pats[1] == "Intro"
    assert r["experimental"] and not r["ok"] and "does not play the curve" in r["note"]   # the fake records nothing
    monkeypatch.setattr(automation, "param_at", lambda fl, fx, name, bar: automation.curve({1: 0.2, 9: 0.8}, bar))
    assert fake.fl.automate(fx, "Gain", {1: 0.2, 9: 0.8})["ok"]
    assert fake.pats[placed[1][0]] == "Gain 1-9 (2)"
    with pytest.raises(ValueError):
        fake.fl.automate(fx, "Gain", {1: 2, 9: 0.8})
