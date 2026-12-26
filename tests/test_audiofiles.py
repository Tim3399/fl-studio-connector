"""Own sound files: edited into new files, copied where FL's browser looks, loaded into a channel."""
import numpy as np
import pytest
import soundfile as sf
from test_fllink import fake  # noqa: F401 - the fixture

RATE = 48000


def _tone(path, seconds=2.0):
    t = np.arange(int(seconds * RATE)) / RATE
    sf.write(path, 0.25 * np.sin(2 * np.pi * 440 * t), RATE)
    return path


def test_process_audio_makes_a_new_file(fake, tmp_path):  # noqa: F811
    src = _tone(tmp_path / "riser.wav")
    r = fake.fl.process_audio(src, trim=(0.5, 1.5), fade_in=0.1, fade_out=0.2, reverse=True, normalize_db=-1)
    x, _ = sf.read(r["file"], always_2d=True)
    assert r["seconds"] == 1 and abs(r["peak_db"] + 1) < 0.01 and abs(x[0]).max() < 1e-6 and abs(x[-1]).max() < 1e-6
    assert sf.info(str(src)).duration == 2                                   # the source stays
    assert fake.fl.process_audio(src)["file"] != r["file"]                    # never overwrites
    with pytest.raises(ValueError):
        fake.fl.process_audio(src, trim=(1, 0.5))


def test_import_audio_copies_and_loads(fake, tmp_path, monkeypatch):  # noqa: F811
    src = _tone(tmp_path / "riser.wav")
    loaded = []
    monkeypatch.setattr(type(fake.fl), "ensure_channel", lambda self, name, item, source=None: loaded.append((name, item)) or {"name": name})
    r = fake.fl.import_audio(src, channel="Riser")
    assert r["item"] == "FLLink/riser.wav" and loaded == [("Riser", "FLLink/riser.wav")]
    assert fake.fl.import_audio(src)["item"] == "FLLink/riser.wav"                  # the same file: no second copy
    src.write_bytes(src.read_bytes() + b"\0\0")                                    # another file of that name
    assert fake.fl.import_audio(src)["item"] == "FLLink/riser 2.wav"
    (tmp_path / "notes.txt").write_text("x")
    with pytest.raises(sf.LibsndfileError):
        fake.fl.import_audio(tmp_path / "notes.txt")


def test_process_never_writes_over_a_file(tmp_path):
    import numpy as np
    import pytest
    import soundfile as sf
    from fllink.audiofiles import process
    own = tmp_path / "take.wav"
    sf.write(own, np.ones(4800) * 0.1, 48000)
    before = own.read_bytes()
    with pytest.raises(FileExistsError):
        process(own, out=own, reverse=True)
    assert own.read_bytes() == before
