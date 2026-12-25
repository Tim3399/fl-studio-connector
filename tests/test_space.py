"""Reading reverbs and delays, and one effect on against off."""
import numpy as np
import pytest
import soundfile as sf
from fake_fl import Plugin
from test_fllink import fake  # noqa: F401 - the fixture

from fllink.skills import effect_ab, space


def test_each_share_is_read_apart(fake):  # noqa: F811
    reverb, delay = Plugin("Fruity Reeverb 2"), Plugin("Fruity Delay 3")
    reverb.mix = 0.4
    fake.fx[2] = {0: reverb, 3: delay, 4: Plugin("Fruity Limiter")}
    fake.fl.track("Kick").send("Vocals", 0.3)
    before = (dict(reverb.values), reverb.mix, fake.saves)
    r = fake.fl.space("Vocals")
    assert (dict(reverb.values), reverb.mix, fake.saves) == before
    a, b = r["effects"]
    assert a["slot_mix"] == 0.4 and a["direct"] == {"Dry level": "62%"} and a["not_shown"] == []
    assert set(a) >= {"wet", "early", "predelay", "decay"} and "delay_time" not in a
    assert list(b["sync"]) == ["Tempo sync"] and list(b["delay_time"]) == ["Time"] and "input" in b
    assert [(s["track"], s["level"]) for s in r["sends_into_it"]] == [("Kick", 0.3)]
    assert sum("twice" in w for w in r["warnings"]) == 2 and any("slot mix 0.40" in w for w in r["warnings"])


def test_nothing_is_guessed_for_a_silent_plugin(fake, monkeypatch):  # noqa: F811
    monkeypatch.setitem(Plugin.KINDS, "Spaces II", {"Mix": lambda v: "", "Dry": lambda v: "", "MIDI CC #1 Decay": lambda v: "3"})
    fake.fx[2] = {0: Plugin("Spaces II")}
    (row,) = fake.fl.space("Vocals")["effects"]
    assert row["not_shown"] == ["direct", "wet", "predelay", "decay"] and row["without_value"] == ["Dry"]
    assert "does not tell" in row["impulse_response"]


def test_zero_is_read_from_the_display():
    assert space._zero("0%") and space._zero("-INF dB") and space._zero("0,0 %")
    assert not space._zero("0.0 dB") and not space._zero("35%") and not space._zero("on")


def test_an_effect_on_and_off_at_equal_loudness(fake, monkeypatch):  # noqa: F811
    rate = 48000
    limiter = Plugin("Emphasis")
    limiter.mix = 0.8
    fake.fx[0] = {**fake.fx.get(0, {}), 2: limiter}
    slot = 2

    def record(seconds, start):
        start()
        t = np.arange(int(seconds * rate)) / rate
        x = 0.05 * np.sin(2 * np.pi * 60 * t) + 0.04 * np.sin(2 * np.pi * 900 * t)
        x += 0.7 * np.sin(2 * np.pi * 900 * t) * np.exp(-(t % 0.5) / 0.004)
        if limiter.mix:
            x = np.clip(4 * x, -0.5, 0.5)
        return np.column_stack([x, x])
    monkeypatch.setattr(fake, "record", record)
    r = fake.fl.compare_effect("Master", slot, (1, 4))
    assert limiter.mix == 0.8 and r["recorded"] == "in the mix" and r["slot_mix"] == 0.8
    d = r["at_equal_loudness"]["difference"]
    assert r["difference"]["lufs"] > 5 and abs(d["lufs"]) <= 0.1
    assert d["true_peak_db"] < -3 and d["transients_db"] < -1
    assert {"lufs_short_max", "bass_share_percent"} <= set(d) and sf.info(r["files"]["with"]).duration > 5
    assert len(fake.fl.outbox) == 2
    limiter.mix = 0
    with pytest.raises(ValueError, match="at mix 0"):
        fake.fl.compare_effect("Master", slot, (1, 4))
    with pytest.raises(ValueError, match="no effect in slot 7"):
        fake.fl.compare_effect("Master", 7, (1, 4))
    assert effect_ab.transients(np.zeros((rate, 2)), rate) is None
