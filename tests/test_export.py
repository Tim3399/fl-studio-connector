"""Export for a model: size, level, place and the way FLLink chooses to record."""
import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fake_fl import Plugin
from test_fllink import _fake_render, fake  # noqa: F401  (the simulated FL)

from fllink import audio, guide, tap
from fllink.bridge import FLError
from fllink.export import files, offline, route

RATE = audio.RATE


def tone(seconds, level=0.25, hz=1000):
    t = np.arange(round(seconds * RATE)) / RATE
    return np.column_stack([level * np.sin(2 * np.pi * hz * t)] * 2)


@pytest.fixture
def tapped(fake, monkeypatch):  # noqa: F811
    """The simulated FL with FLLink Tap on the master; live recordings come from the simulation."""
    fake.fx[0] = {fake.slots - 1: Plugin("FLLink Tap")}
    rec = tap.PluginTap(fake.fl)
    monkeypatch.setattr(rec, "record", lambda s, start: fake.record(s + 0.2, start)[round(.12 * RATE):][:round(s * RATE)])
    fake.fl.recorder = rec
    return fake


def in_a_moment(do):
    """Run do(job) as soon as an offline render is armed."""
    def wait():
        job = None
        for _ in range(200):
            try:
                job = json.loads(offline._job_file().read_text(encoding="utf-8"))
                break
            except (OSError, ValueError):
                time.sleep(0.02)
        if job is not None:
            do(job)
    threading.Thread(target=wait, daemon=True).start()


# ---- files ----

def test_nothing_clips_in_silence_and_stems_keep_their_balance(fake, tmp_path):  # noqa: F811
    hot, soft = fake.fl._clip(tone(2, 1.5), "hot"), fake.fl._clip(tone(2, 0.15), "soft")
    out = files.write_all([("Master", hot, tmp_path / "a.flac"), ("Bass", soft, tmp_path / "b.flac")], "flac")
    assert out["Master"]["true_peak_db"] == pytest.approx(-1.0, abs=0.15)
    assert out["Master"]["gain_db"] == out["Bass"]["gain_db"] < -4 and "quieter" in out["Bass"]["warning"]
    a, b = (abs(sf.read(tmp_path / n)[0]).max() for n in ("a.flac", "b.flac"))
    assert a / b == pytest.approx(10, rel=0.01)
    clean = files.write_all([("Master", soft, tmp_path / "c.wav")], "wav")["Master"]
    assert "gain_db" not in clean and "warning" not in clean


def test_formats_bits_and_rates(fake, tmp_path):  # noqa: F811
    clip = fake.fl._clip(tone(2, 1.3), "hot")
    for name, bits, want in (("a.wav", 16, "PCM_16"), ("b.aiff", None, "PCM_24"), ("c.flac", 16, "PCM_16"),
                             ("d.ogg", None, "VORBIS"), ("e.wav", 32, "FLOAT")):
        fmt = files.format_of(Path(name), None)
        got = files.write_all([("Master", clip, tmp_path / name)], fmt, bits=bits)["Master"]
        assert sf.info(got["file"]).subtype == want and sf.info(got["file"]).frames == 2 * RATE
    assert got["true_peak_db"] > 2 and "warning" not in got                    # 32-bit float keeps the level
    for kbps in (320, 192, 96):
        got = files.write_all([("Master", clip, tmp_path / f"{kbps}.mp3")], "mp3", bitrate=kbps)["Master"]
        assert Path(got["file"]).stat().st_size * 8 / 2000 == pytest.approx(kbps, rel=0.1) and got["seconds"] == 2
    for bad in ({"fmt": "flac", "bits": 32}, {"fmt": "mp3", "bits": 16}, {"fmt": "wav", "bitrate": 192},
                {"fmt": "mp3", "bitrate": 100}, {"fmt": "wav", "clipping": "x"}):
        with pytest.raises(ValueError):
            files.check(**{"bits": None, "bitrate": None, "clipping": "lower", **bad})


def test_llm_bitrate_keeps_the_file_small():
    assert files.llm_bitrate(180) == 192
    assert all(s * files.llm_bitrate(s) / 8000 <= files.MAX_MB for s in range(10, 830, 20))


def test_export_without_a_path_is_an_mp3_in_a_fixed_place(fake):  # noqa: F811
    out = fake.fl.export(bars=(1, 3))
    m = out["files"]["Master"]
    f = Path(m["file"])
    assert f.parent.parent.name == "exports" and f.name.endswith(" bars 1-3.mp3") and m["kbps"] == 192
    assert out["range"] == "bars 1-3" and out["route"] == "live" and out["tempo"] > 0 and m["mb"] < 0.2
    assert {"lufs", "true_peak_db", "bands_db", "stereo"} <= set(m)
    again = fake.fl.export(bars=(1, 3))["files"]["Master"]["file"]             # never replaces the earlier one
    assert again != m["file"] and f.is_file()


def test_recordings_come_with_an_mp3(fake):  # noqa: F811
    clip = fake.fl._clip(tone(2, 1.5), "hot")
    text = guide.describe(clip)
    mp3 = clip.path.with_suffix(".mp3")
    assert str(mp3) in text and "quieter" in text and sf.info(mp3).format == "MP3"
    assert abs(sf.read(mp3)[0]).max() < 1 and clip.mp3() == mp3


# ---- live or offline ----

def test_the_route_is_decided_by_numbers():
    assert route.choose(16, None, True)[0] == "live" and route.choose(16.1, None, True)[0] == "offline"
    assert route.choose(200, None, False)[0] == "live"                          # not our tap
    assert route.choose(200, None, True, stems=True)[0] == route.choose(200, None, True, solo=True)[0] == "live"
    assert route.choose(200, False, True)[0] == "live" and route.choose(2, True, True)[0] == "offline"
    assert route.patience(18) == 18 and route.patience(200) == 30


def test_long_export_goes_offline_and_selects_the_bars(tapped, tmp_path):
    f, seen = tapped, {}
    f.sel = (10, 20)

    def user(job):
        seen.update(sel=f.sel, armed=f.fx[0][f.slots - 1].live["Offline"])
        _fake_render(job["take"], tone(18), first=2 * RATE)                     # FL renders only the selection
    in_a_moment(user)
    out = f.fl.export(tmp_path / "m.wav", bars=(2, 11))                          # 18 s at 120 BPM
    assert out["route"] == "offline" and out["files"]["Master"]["seconds"] == 18
    assert seen == {"sel": (384, 3840), "armed": 1.0} and f.sel == (10, 20) and f.passes == []
    clip_user = lambda job: _fake_render(job["take"], tone(18), first=2 * RATE)
    in_a_moment(clip_user)
    c = f.fl.listen((2, 11), hear=False)
    assert c.stats["route"]["way"] == "offline" and c.stats["tracks"] == {} and c.seconds == 18


def test_nobody_reacts_so_it_records_live(tapped, tmp_path, monkeypatch):
    monkeypatch.setattr(route, "MAX_WAIT", 0.3)
    f = tapped
    out = f.fl.export(tmp_path / "m.mp3")
    assert out["route"] == "live" and "nobody started" in out["why"] and Path(out["files"]["Master"]["file"]).is_file()
    assert f.fx[0][f.slots - 1].live["Offline"] == 0.0 and not offline._job_file().exists()       # disarmed
    assert f.sel == (0, 0) and len(f.passes) == 1


def test_the_card_offers_live_at_once(tapped, monkeypatch):
    def click(job):
        for _ in range(100):
            if tap._busy and tap._busy.get("confirm") == offline.LIVE_BUTTON:
                (tap.folder() / "confirm.txt").write_text(str(tap._busy["since"]))
                return
            time.sleep(0.02)
    in_a_moment(click)
    began = time.monotonic()
    assert tapped.fl.listen("full", hear=False).stats["route"]["way"] == "live" and time.monotonic() - began < 10


def test_no_fallback_while_fl_is_in_its_export_dialog(tapped, tmp_path, monkeypatch):
    """FL does not answer scripts then: the user is on it, so FLLink keeps waiting for the render."""
    monkeypatch.setattr(route, "MAX_WAIT", 0.2)
    monkeypatch.setattr(offline, "disarm", lambda fl, job: (_ for _ in ()).throw(FLError("FL does not answer")))
    in_a_moment(lambda job: (time.sleep(1), _fake_render(job["take"], tone(24.387))))
    assert tapped.fl.export(tmp_path / "m.wav")["route"] == "offline"


def test_a_render_without_the_bars_is_recorded_live(tapped, tmp_path):
    in_a_moment(lambda job: _fake_render(job["take"], tone(5), first=2 * RATE))
    out = tapped.fl.export(tmp_path / "m.wav", bars=(2, 11))
    assert out["route"] == "live" and "does not hold" in out["why"]


# ---- cutting ----

def blocks(n, first=0, size=512):
    return np.array([(first + k * size, size, 1) for k in range(n)], dtype=[("time", "<i8"), ("frames", "<i4"), ("flags", "<i4")])


def job(**more):
    return {"bars": [3, 5], "tempo": 120, "ppq": 96, "ppb": 384, "song_ms": 24000, "song_ticks": 4608, **more}


def test_cut_follows_tempo_changes():
    """Bars 1-2 at 120 BPM (4 s), from bar 3 at 60 BPM (4 s a bar): bars 3-5 are 4 s to 12 s."""
    n = 24 * RATE // 512
    t = np.arange(n) * 512 / RATE
    beats = np.where(t < 4, t * 2, 8 + (t - 4))
    x = np.arange(n * 512, dtype=float)[:, None]
    y = offline.cut(x, blocks(n), RATE, job(song_ms=40000), beats)
    assert len(y) == pytest.approx(8 * RATE, abs=2) and y[0, 0] == pytest.approx(4 * RATE, abs=2)
    with pytest.raises(RuntimeError, match="changes its tempo"):
        offline.cut(x, blocks(n), RATE, job(song_ms=40000), None)              # an older tap cannot know


def test_cut_of_a_rendered_selection():
    n = 4 * RATE // 512
    x = np.arange(n * 512, dtype=float)[:, None]
    for first in (4 * RATE, 0):                                                # FL may count from the song or from 0
        y = offline.cut(x, blocks(n, first), RATE, job(from_tick=768))
        assert y[0, 0] == 0 and len(y) == 4 * RATE
    y = offline.cut(x, blocks(n), RATE, job(from_tick=768), np.arange(n) * 512 / RATE * 2)
    assert y[0, 0] == 0 and len(y) == 4 * RATE


# ---- the end of the song ----

def test_full_export_keeps_the_tail_and_cuts_the_silence(fake, tmp_path, monkeypatch):  # noqa: F811
    seen = []

    def record(seconds, start):
        start()
        seen.append((seconds, fake.sel))
        x = np.zeros((round(seconds * RATE), 2))
        x[: 26 * RATE] = 0.2                                                    # rings 1.6 s past the song (24.387 s)
        return x
    monkeypatch.setattr(fake, "record", record)
    out = fake.fl.export(tmp_path / "m.wav", offline=False)["files"]["Master"]
    assert out["seconds"] == pytest.approx(26.25, abs=0.02)
    assert seen[0][0] > 32 and seen[0][1] == (0, 4608 + 8 * 2 * 96) and fake.sel == (0, 0)
    assert fake.fl.export(tmp_path / "n.wav", tail=0)["files"]["Master"]["seconds"] == pytest.approx(24.39, abs=0.01)
    with pytest.raises(ValueError, match="whole song"):
        fake.fl.listen((1, 3), tail=2)


def test_tail_ends_where_fl_starts_over(tmp_path):
    base = tmp_path / "take9-track0"
    song = [(k * 512, 512, 1) for k in range(100)]
    for after, frames in (([(k * 512, 512, 1) for k in range(20)], 100 * 512),          # FL loops to bar 1
                          ([(0, 512, 0)] * 20, 120 * 512)):                             # FL stops, the reverb rings out
        idx = np.array(song + after, dtype=[("time", "<i8"), ("frames", "<i4"), ("flags", "<i4")])
        idx.tofile(base.with_suffix(".idx"))
        np.full((len(idx) * 512, 2), 0.5, "<f4").tofile(base.with_suffix(".f32"))
        base.with_suffix(".ppq").write_bytes(b"")
        base.with_suffix(".json").write_text(json.dumps({"rate": RATE, "overflow": False, "done": True}))
        x = tap.PluginTap._read(base, 120 * 512 / RATE + .5, tail=20 * 512 / RATE + .1)
        assert len(x) == frames and not base.with_suffix(".ppq").exists()


def test_stems_of_the_whole_song(fake, tmp_path):  # noqa: F811
    out = fake.fl.export(tmp_path / "stems", stems=["Kick"])
    assert out["route"] == "live" and len(fake.passes) == 2
    assert out["files"]["Kick"]["seconds"] == out["files"]["Master"]["seconds"] > 24


def test_a_recording_that_stops_waiting_disarms_the_tap(tapped, monkeypatch):
    """Else FLLink Tap would record the user's next export, and their selection would stay changed."""
    from fllink.export import offline
    f, fl = tapped, tapped.fl
    f.sel = (100, 200)

    def stop(*a, **k):
        assert f.fx[0][f.slots - 1].values["Offline"] == 1
        raise KeyboardInterrupt
    monkeypatch.setattr(offline, "_wait", stop)
    with pytest.raises(KeyboardInterrupt):
        fl.listen((1, 13), offline=True)
    assert f.fx[0][f.slots - 1].values["Offline"] == 0 and f.sel == (100, 200)
    assert not offline._job_file().exists()
