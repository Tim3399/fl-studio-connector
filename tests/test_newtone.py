"""Pitch measurement on synthetic voices, and the NewTone flow with the user's clicks simulated."""
import flp_maker
import numpy as np
import pytest
import soundfile as sf
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import pitchtrack
from fllink.bridge import FLError

BAR = 4 * 96
RATE = 44100


def _voice(notes, vibrato=0.0, rate=RATE):
    """[(midi, seconds)] sung one after another with overtones and 0.1 s of silence between; midi None is a rest."""
    out = []
    for midi, seconds in notes:
        t = np.arange(int(seconds * rate)) / rate
        if midi is None:
            out.append(np.zeros(len(t)))
            continue
        semis = midi + vibrato * np.sin(2 * np.pi * 5.5 * t)
        phase = 2 * np.pi * np.cumsum(440 * 2 ** ((semis - 69) / 12)) / rate
        tone = sum(np.sin(k * phase) / k for k in range(1, 6)) * 0.15
        fade = np.minimum(1, np.minimum(t, t[::-1]) / 0.01)
        out += [tone * fade, np.zeros(int(0.1 * rate))]
    return np.concatenate(out)


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("midi", [40.0, 57.3, 64.75, 81.0])
def test_pitch_is_measured_within_a_few_cents(midi, rate):
    r = pitchtrack.tuning(_voice([(midi, 0.6)], rate=rate), rate)
    assert len(r["notes"]) == 1 and abs(r["notes"][0]["midi"] - midi) < 0.04


def test_notes_have_times_names_and_vibrato_does_not_split_them():
    r = pitchtrack.tuning(_voice([(60.2, 0.5), (None, 0.3), (63.7, 0.8), (67, 0.5)], vibrato=0.3), RATE)
    assert [n["note"] for n in r["notes"]] == ["C5", "E5", "G5"]
    assert [n["start"] for n in r["notes"]] == pytest.approx([0, 0.9, 1.8], abs=0.06)
    assert r["notes"][0]["cents"] == pytest.approx(20, abs=5) and r["notes"][1]["cents"] == pytest.approx(-30, abs=5)
    assert 15 < r["notes"][2]["spread"] < 35


def test_a_legato_step_starts_a_new_note():
    t = np.arange(RATE) / RATE
    semis = np.where(t < 0.5, 60, 62)
    x = 0.3 * np.sin(2 * np.pi * np.cumsum(440 * 2 ** ((semis - 69) / 12)) / RATE)
    assert [n["note"] for n in pitchtrack.tuning(x, RATE)["notes"]] == ["C5", "D5"]


def test_a_key_moves_the_targets_of_foreign_notes():
    x = _voice([(57, 0.5), (61.2, 0.5), (64, 0.5)])
    assert [n["target"] for n in pitchtrack.tuning(x, RATE)["notes"]] == ["A4", "C#5", "E5"]
    r = pitchtrack.tuning(x, RATE, key="A minor")
    assert [n["target"] for n in r["notes"]] == ["A4", "D5", "E5"] and r["worst"][0]["note"] == "C#5"


def test_silence_and_noise_have_no_notes():
    assert pitchtrack.tuning(np.zeros(RATE), RATE)["notes"] == []
    assert pitchtrack.tuning(np.zeros(10), RATE)["notes"] == []
    noise = np.random.default_rng(1).normal(0, 0.1, RATE)
    assert pitchtrack.tuning(noise, RATE)["notes"] == []


SUNG = [(60.35, 0.6), (62.3, 0.6), (66.1, 0.6), (67.4, 0.6)]
GOOD = [(60, 0.6), (62, 0.6), (67, 0.6), (67, 0.6)]            # in C major the F#5 (66.1) belongs on F5 or G5


@pytest.fixture
def vox(fake, tmp_path, monkeypatch):  # noqa: F811 - pytest fixture
    """Channel 1 "Voc" is an audio clip on bars 5 and 13; `clicks` answers FLLink Tap's cards."""
    raw, tuned = tmp_path / "take.wav", tmp_path / "take_tuned.wav"
    sf.write(raw, _voice(SUNG), RATE)
    fake.ctypes[1] = 4
    fake.samples = {1: str(raw)}
    fake.pl_clips = [(4 * BAR, -2, 2 * BAR, 1), (12 * BAR, -2, 2 * BAR, 1)]
    fake.project = tmp_path / "Song.flp"
    fake.project.write_bytes(flp_maker.flp(fake.pl_clips, None, samples=fake.samples))
    monkeypatch.setenv("FLLINK_PROJECT", str(fake.project))
    fake.cards, fake.tuned, fake.result = [], tuned, [(pitchtrack.target(m, fake_key), s) for m, s in SUNG]

    def user(fl, steps, done, timeout, every=0.5, what="", confirm=None):
        fake.cards.append(steps)
        if confirm:
            return True
        if "Send to playlist" in steps:
            sf.write(tuned, _voice(fake.result), RATE)
            fake.chan.append("take_tuned")
            fake.ctypes.append(4)
            fake.targets.append(0)
            fake.samples[2] = str(tuned)
            fake.pl_clips = [*fake.pl_clips, (4 * BAR, -3, 2 * BAR, 5)]
        else:
            fake.pl_clips = [*fake.pl_clips, (12 * BAR, -3, 2 * BAR, 5)]
        fake.changed = 1
        return done()
    monkeypatch.setattr("fllink.tap.ask_until", user)
    return fake


fake_key = "C major"


def test_tuning_takes_a_channel_or_a_file(vox, tmp_path):
    by_channel, by_file = vox.fl.tuning("Voc"), vox.fl.tuning(tmp_path / "take.wav")
    assert by_channel == by_file and [n["note"] for n in by_file["notes"]] == ["C5", "D5", "F#5", "G5"]
    with pytest.raises(FLError, match="has no audio file"):
        vox.fl.tuning("808")


def test_newtone_corrects_checks_and_replaces_the_clip(vox):
    r = vox.fl.newtone("Voc", key=fake_key)
    assert r["needed"] and r["moved"] == 1 and r["before_cents"] > 25 and r["after_cents"] < 5
    assert r["tuned_channel"] == 2 and vox.chan[2] == "Voc tuned" and vox.ch_muted == {1}
    load, move, send, place = vox.cards
    assert "take.wav" in load and "F#5 to" in move and "Send to playlist" in send
    assert "bar 13 " in place and "bar 5 " not in place
    assert sum(p.name == "NewTone" for p in vox.fx[2].values()) == 1


def test_newtone_reuses_its_slot(vox):
    vox.fl.track(2).add("NewTone")
    vox.fl.newtone("Voc", key=fake_key)
    assert sum(p.name == "NewTone" for p in vox.fx[2].values()) == 1


def test_a_bad_correction_leaves_the_original_playing(vox):
    vox.result = SUNG
    with pytest.raises(FLError, match=r"is not right.*plays as before"):
        vox.fl.newtone("Voc", key=fake_key)
    assert vox.ch_muted == {2}


def test_a_sent_selection_is_noticed(vox):
    vox.result = SUNG[:2]
    with pytest.raises(FLError, match="only a selection"):
        vox.fl.newtone("Voc")


def test_newtone_changes_nothing_when_not_needed_or_not_possible(vox, tmp_path):
    sf.write(tmp_path / "take.wav", _voice(GOOD), RATE)
    assert vox.fl.newtone("Voc")["needed"] is False
    sf.write(tmp_path / "take.wav", np.random.default_rng(1).normal(0, 0.1, RATE), RATE)
    with pytest.raises(FLError, match="no single clear pitch"):
        vox.fl.newtone("Voc")
    with pytest.raises(FLError, match="not an audio clip"):
        vox.fl.newtone("808")
    assert vox.cards == [] and not any(p.name == "NewTone" for t in vox.fx.values() for p in t.values())
