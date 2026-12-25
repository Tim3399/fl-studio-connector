"""The reference comparison: known differences in balance, density and width are found back, level is not one of them."""
import json

import numpy as np
import pytest
import soundfile as sf
from scipy.signal import butter, sosfilt
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import cli
from fllink.audio import BANDS, RATE, Clip, measure
from fllink.skills import reference


def _song(seconds=8, seed=0, width=0.3, low=1.0, top=None):
    """Pink-like noise in stereo; `low` scales everything below 120 Hz, `top` cuts everything above it."""
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    f = np.fft.rfftfreq(n, 1 / RATE)
    shape = 1 / np.sqrt(np.maximum(f, 20))
    shape[(f < 120)] *= low
    if top:
        shape[f > top] = 0
    mid, side = (np.fft.irfft(np.fft.rfft(rng.normal(0, 1, n)) * shape, n) for _ in range(2))
    x = np.column_stack([mid + width * side, mid - width * side])
    return 0.1 * x / np.sqrt((x ** 2).mean())


def _deviating(r, what="level"):
    return {d["band"] for d in r["deviations"] if d["what"] == what}


def test_only_the_level_differs():
    x = _song(26)
    r = reference.compare(0.2 * x, x)
    assert r["deviations"] == [] and abs(r["overall"]["difference"]["lufs"] + 14) < 0.2
    assert all(abs(v) < 0.1 for v in r["third_octaves_difference_db"].values())
    assert r["passage"] == {"seconds": [0, 26], "chosen": "whole song"} and r["notes"] == []


def test_bass_is_found_without_pulling_the_other_bands_down():
    r = reference.compare(_song(seed=1, low=2.0), _song())
    level = {b: r["bands"][b]["level"]["difference_db"] for b in BANDS}
    assert 5 < level["sub 20-60"] < 6.5 and 5 < level["bass 60-120"] < 6.5
    assert all(abs(level[b]) < 1 for b in list(BANDS)[2:])
    assert _deviating(r) == {"sub 20-60", "bass 60-120"} and r["deviations"][0]["difference_db"] > 5
    assert r["third_octaves_difference_db"]["80"] > 5 and abs(r["third_octaves_difference_db"]["1000"]) < 1


def test_width_and_peaks():
    song = _song()
    r = reference.compare(_song(seed=1, width=0.9), song)
    assert _deviating(r, "side_vs_mid") == set(BANDS)
    assert abs(r["bands"]["mid 400-2k"]["side_vs_mid"]["difference_db"] - 9.5) < 0.5
    pulse = _song(seed=1) * np.where(np.arange(8 * RATE) % RATE < RATE // 8, 1, 0.1)[:, None]
    r = reference.compare(pulse, song)
    assert _deviating(r, "peaks_over_mean") == set(BANDS) and r["overall"]["difference"]["peak_to_loudness"] > 2


def test_loudness_agrees_with_pyloudnorm_also_with_silence():
    x = np.concatenate([_song(10), np.zeros((5 * RATE, 2)), 0.02 * _song(10, 3)])
    assert abs(reference._profile(reference._analyse(x))["loudness"] - measure(x)["lufs"]) < 0.3


def test_loudness_range():
    steady, two = _song(40), np.concatenate([_song(20), 0.316 * _song(20, 1)])
    assert reference._loudness_range(reference._analyse(steady).k) < 0.5
    assert 9 < reference._loudness_range(reference._analyse(two).k) < 11
    assert reference._loudness_range(reference._analyse(_song(20)).k) is None


def test_what_the_reference_does_itself_is_no_deviation():
    """The song's own bass moves by 6 dB, so a mix in between is fine and one far above is not."""
    song = np.concatenate([_song(15, s, low=1 + s % 2) for s in range(3)])
    low = reference.compare(_song(8, 9, low=2), song, at="full")
    lo, hi = low["bands"]["bass 60-120"]["level"]["reference_range_db"]
    assert hi - lo > 4 and "bass 60-120" not in _deviating(low)
    assert "bass 60-120" in _deviating(reference.compare(_song(8, 9, low=4), song, at="full"))


def test_loudest_passage_and_chosen_passage():
    song = np.concatenate([0.3 * _song(12), _song(6, 1), 0.3 * _song(8, 2)])
    r = reference.compare(_song(5, 5), song)
    a, b = r["passage"]["seconds"]
    assert 11.8 <= a <= 13.2 and abs(b - a - 5) < 0.1 and r["passage"]["chosen"].startswith("loudest")
    r = reference.compare(_song(5, 5), song, at=(0, 8))
    assert r["passage"] == {"seconds": [0, 8], "chosen": "as passed"}
    assert reference.compare(_song(5, 5), song, at="full")["passage"]["seconds"] == [0, 26]


def test_lossy_reference_and_mono_reference():
    r = reference.compare(_song(seed=1), _song(top=16000))
    assert any(k in r["notes"][0] for k in ("16 kHz", "16.5 kHz")) and r["bands"]["air 12k-20k"]["unreliable"] and _deviating(r) == set()
    assert "16000" not in r["third_octaves_difference_db"]
    r = reference.compare(_song(seed=1), _song(width=0))
    assert any("mono" in n for n in r["notes"]) and _deviating(r, "side_vs_mid") == set()


def test_a_dark_song_is_not_taken_for_a_lossy_file():
    dark = sosfilt(butter(4, 6000, "low", fs=RATE, output="sos"), _song(), axis=0)
    assert reference._cutoff(dark) is None and reference._cutoff(_song()) is None


@pytest.mark.parametrize("kind", ["wav", "mp3"])
def test_command_records_once_and_reports_both_at_equal_loudness(fake, tmp_path, kind):  # noqa: F811
    folder = tmp_path / "music"
    folder.mkdir()
    file = folder / f"song.{kind}"
    x = _song(18)
    sf.write(file, x if kind == "wav" else x.clip(-1, 1), RATE)
    fl = fake.fl
    r = fl.compare_reference(file, bars=(1, 5))
    assert len(fake.passes) == 1 and r["file"] == str(file) and r["passage"]["chosen"].startswith("loudest")
    json.dumps(r)
    clips, fl.outbox = fl.outbox, []
    assert ["Mix" in clips[0].label, "song." in clips[1].label] == [True, True]
    assert abs(clips[0].stats["lufs"] - clips[1].stats["lufs"]) < 0.3
    assert [p.name for p in folder.iterdir()] == [file.name]                       # nothing next to the user's file
    again = fl.compare_reference(file, mix=Clip(clips[0].path, "Mix", 8), hear=False)
    assert len(fake.passes) == 1 and fl.outbox == [] and again["passage"] == r["passage"]


def test_other_sample_rate(tmp_path):
    x = _song()
    sf.write(tmp_path / "a.wav", x, RATE)
    sf.write(tmp_path / "b.flac", x[:, :1], 44100)
    assert reference.load(tmp_path / "a.wav").shape == x.shape
    y = reference.load(tmp_path / "b.flac")
    assert y.shape[1] == 2 and abs(len(y) - len(x) * RATE / 44100) < 2


def test_wrong_calls_fail_before_recording(fake, tmp_path):  # noqa: F811
    fl = fake.fl
    good, text, silent, surround = (tmp_path / n for n in ("good.wav", "x.m4a", "s.wav", "5.wav"))
    sf.write(good, _song(5), RATE)
    text.write_bytes(b"not audio at all")
    sf.write(silent, np.zeros((2 * RATE, 2)), RATE)
    sf.write(surround, np.ones((2 * RATE, 6)) * .1, RATE)
    for call, why in ((lambda: fl.compare_reference(tmp_path / "no.wav"), "No audio file"),
                      (lambda: fl.compare_reference(text), "cannot be read"),
                      (lambda: fl.compare_reference(silent), "silent"),
                      (lambda: fl.compare_reference(surround), "6 channels"),
                      (lambda: fl.compare_reference(good, at=(3, 60)), "lies outside"),
                      (lambda: fl.compare_reference(good, at=(4, 2)), "0 <= start"),
                      (lambda: fl.compare_reference(good, at="chorus"), "at is")):
        with pytest.raises(ValueError, match=why):
            call()
    assert fake.passes == []


def test_command_line(fake, monkeypatch, capsys, tmp_path):  # noqa: F811
    song, mix = str(tmp_path / "song.wav"), str(tmp_path / "mix.wav")
    sf.write(song, _song(12), RATE)
    sf.write(mix, _song(3, 1), RATE)
    monkeypatch.setattr(cli, "FL", lambda: pytest.fail("two files need no FL"))
    cli.main(["reference", song, "--mix", mix, "--at", "2-6"])
    assert json.loads(capsys.readouterr().out)["passage"]["seconds"] == [2, 6]
    monkeypatch.setattr(cli, "FL", lambda: fake.fl)
    cli.main(["reference", song, "1-3"])
    assert json.loads(capsys.readouterr().out)["passage"]["chosen"].startswith("loudest")
