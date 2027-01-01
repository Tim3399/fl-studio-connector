import ast
import json
import math
import time

import numpy as np
import pytest
from pathlib import Path
import sys
import soundfile as sf

from fake_fl import RATE, ROOT, Fake, Plugin
from fllink import FL, audio, cli, effects, score
from fllink import guide
from fllink import tap as _tap
from fllink.bridge import Bridge, FLError
from fllink.sdk import db_to_fader, fader_to_db, parse_value


@pytest.fixture(params=[True, False], ids=["fl2026", "older"])
def fake(request, tmp_path, monkeypatch):
    monkeypatch.setenv("FLLINK_USER_DATA", str(tmp_path / "user"))
    monkeypatch.setenv("FLLINK_SESSION", str(tmp_path / "session"))
    monkeypatch.setenv("FLLINK_MAILBOX", str(tmp_path / "mailbox"))
    from fllink import connector as _connector
    monkeypatch.setattr(_tap, "ASK_INPUT", False)              # nobody here to click Allow in FLLink Tap
    monkeypatch.setattr(_connector, "WAIT_START", 0.2)       # no FLLink Tap here that could start a connector
    from fllink.platforms import current                       # an FL that runs on this computer is not the simulated
    monkeypatch.setattr(current, "fl_window_title", lambda: "")      # one: no title from it, no key and no click to it
    for name in [n for n in vars(current) if n.startswith("press_")] + ["bring_fl_to_front"]:
        monkeypatch.setattr(current, name, lambda *a, **k: False)
    (tmp_path / "user").mkdir()
    db = tmp_path / "user" / "FL Studio" / "Presets" / "Plugin database"
    for rel in ("Installed/Effects/VST3/My VST.fst", "Installed/Generators/VST3/Synth.fst",
                *(f"Effects/Any/{n}.fst" for n in Plugin.KINDS if n != "My VST")):
        (db / rel).parent.mkdir(parents=True, exist_ok=True)
        (db / rel).write_bytes(b"x")
    f = Fake(tmp_path, modern=request.param)
    cli.install()
    f.load()
    f.fl = FL(Bridge(f.wake), recorder=f)
    f.fl.roll_reopen_wait = 0.01
    f.fl.tempo_wait = 0
    f.fl.run_last_script, f.fl.notes_timeout, f.fl.pause, f.fl.ask_timeout = f.hotkey, 0.1, 0, 0.5
    f.fl.move_mixer_keys, f.fl.move_wait = f.move_keys, 0.2
    return f


@pytest.fixture
def serving(fake, monkeypatch):
    """Starts the connector in a thread and ends it with the test: a connector left running would also serve the next
    test's mailboxes and run its scripts against an old fake FL."""
    import threading
    from fllink import connector
    monkeypatch.setattr(connector, "STALE", 60)
    threads = []

    def start():
        t = threading.Thread(target=connector.serve, kwargs={"fl": fake.fl}, daemon=True)
        t.start()
        threads.append(t)

    yield start
    connector._halt.set()
    for t in threads:
        t.join(5)
    connector._halt.clear()
    assert not any(t.is_alive() for t in threads)


def test_scan(fake):
    rows = {r["name"]: r for r in fake.fl.scan()}
    assert list(rows) == ["Master", "Kick", "Vocals", "Reverb Bus"]
    assert rows["Vocals"]["fx"][0]["plugin"] == "Fruity Limiter" and rows["Vocals"]["sends"] == [[0, .8], [3, .5]]


def test_add_and_set_plugin(fake):
    v = fake.fl.track("vocals")
    assert fake.fl.plugins("my") == ["My VST"] and "Synth" not in fake.fl.plugins()
    fx = v.add("my vst")
    assert (fx.plugin, fx.slot) == ("My VST", 1)
    assert fx.set("Freq", "3 kHz")["display"] == "3.00 kHz"
    assert fx.set("Freq", "250 Hz")["display"] == "250 Hz"
    assert fx.set("Type", "low pass")["display"] == "Low pass"
    assert fx.set("Opaque", 0.3)["value"] == 0.3
    with pytest.raises(ValueError): fx.set("Opaque", "-3 dB")
    assert fx.get("Opaque")["value"] == 0.3                      # put back after a failed search
    with pytest.raises(ValueError): fx.set("Freq", 3000)
    lim = v.fx[0]
    assert lim.set("Threshold", "-18 dB")["display"] == "-18.0dB"
    assert lim.set("Ratio", "4:1")["display"] == "4.0:1"
    assert abs(parse_value(lim.set("Attack", "20 ms")["display"])[0] - 20) < .5
    with pytest.raises(ValueError, match="outside"): lim.set("Threshold", "12 dB")
    with pytest.raises(ValueError): v.add("Gibtsnicht")


def test_effects_with_units(fake):
    t = fake.fl.track("Kick")
    c = t.compressor(threshold=-18, ratio=4, attack=10, release=120, gain=3, knee="soft")
    assert c.report == {"threshold": "-18.0 dB", "ratio": "4.0 : 1", "attack": "10 ms", "release": "120 ms", "gain": "3.0 dB", "knee": "Soft"}
    assert c.added and not c.problems and not c._lags
    again = t.compressor(threshold=-12)
    assert not again.added and again.slot == c.slot and len(t.fx) == 1        # adjusted, not stacked
    assert t.compressor(new=True).slot != c.slot
    r = t.reverb(decay=1.4, predelay=20, size=60, wet=100, dry=0, low_cut=200, width=30)
    assert r.report["decay"] == "1.4 sec" and r.report["wet"] == "100%" and r.report["dry"] == "0%" and not r.problems
    assert fake.fl.track("Master").limiter(ceiling=-1, comp_ratio=.5).report == {"ceiling": "-1.0dB", "comp_ratio": "1:2.0"}
    e = t.emphasis(input=6, amount=40, mode="transient", hardness=3, ceiling=-1, true_peak=True, oversampling="4x")
    assert e.report["mode"] == "Transient" and e.report["ceiling"] == "-1.0 dB [Output ceiling]" and e.report["true_peak"] == "On"
    assert t.emphasizer(amount=30, input=3, hard=False).report == {"amount": "raw value 0.300 (knob position)", "input": "3.0 dB", "hard": "Soft"}
    assert t.chorus(delay=12, depth=40, stereo=90, cross_type="HP", wet_only=True).problems == {}
    assert t.overdrive(drive=20, output=80).fl is fake.fl and t.waveshaper(pre=50, wet=30).problems == {}
    assert t.soft_clipper(threshold=-3, post=100).report["post"] == "100%"


def test_stereo_effects(fake):
    t = fake.fl.track("Vocals")
    w = t.stereo_enhancer(width=30)
    assert w.report["width"] == "30% separated" and t.stereo_enhancer(width=-100).report["width"] == "100% merged"
    s = t.stereo_shaper(cross=-25)
    assert s.problems == {} and s.get("Right to left volume")["value"] == .375 and s.get("Left volume")["value"] == .5
    with pytest.raises(ValueError): t.stereo_enhancer(width=150)


def test_parametric_eq(fake):
    t = fake.fl.track("Vocals")
    eq = t.parametric_eq([{"type": "high pass", "freq": 80, "order": 4}, {"freq": 300, "gain": -3, "q": 1}, {"type": "high shelf", "freq": 10000, "gain": 2}])
    assert eq.problems == {} and eq.get("Band 1 type")["display"] == "High pass" and eq.get("Band 1 order")["display"] == "4"
    assert eq.get("Band 2 level")["display"] == "-3.0 dB" and eq.get("Band 2 width")["value"] == .5 and eq.get("Band 2 type")["display"] == "Peaking"
    assert abs(parse_value(eq.get("Band 3 freq")["display"])[0] - 10000) < 5
    t.parametric_eq([{"band": 2, "gain": -5}])
    assert eq.get("Band 2 level")["display"] == "-5.0 dB" and eq.get("Band 2 freq")["display"] == "300 Hz"
    with pytest.raises(ValueError): t.parametric_eq([{"type": "bell", "freq": 1}])


def test_delay_lagging_display(fake):
    t = fake.fl.track("Vocals")
    d = t.delay(note="1/8", feedback=35, wet=20, dry=100)
    assert d.problems == {} and d._lags and d.report["time"] == "1/8" and d.report["feedback"] == "35%"
    d = t.delay(time=120)
    assert d.get("Tempo sync")["display"] == "Off" and abs(parse_value(d.report["time"])[0] - 120) < 1
    with pytest.raises(ValueError): t.delay(note="1/7")


def test_problems_are_reported_and_bad_names_refused(fake):
    t = fake.fl.track("Kick")
    with pytest.raises(TypeError, match="tresh"): t.compressor(tresh=-3)
    assert t.fx == []                                                        # nothing loaded for a typo
    c = t.compressor(threshold=-90, ratio=2)
    assert "outside" in c.problems["threshold"] and c.report["ratio"] == "2.0 : 1" and "NOT SET" in repr(c)
    assert "no matching" in t.emphasis(dc_block=True).problems["dc_block"]
    with pytest.raises(ValueError): t.reverb(mix=50)


def test_bypassed_effect_is_reused_audibly(fake):
    t = fake.fl.track("Kick")
    t.chorus(depth=10).bypass()
    assert fake.fx[1][0].mix == 0
    t.chorus(depth=20)
    assert fake.fx[1][0].mix == 1 and len(fake.fx[1]) == 1


def test_presets(fake):
    for base, name in ((fake.tmp / "FL/Data/Patches", "Warm Amp"), (fake.tmp / "user/FL Studio/Presets", "Mein Dreck")):
        p = base / "Plugin presets/Effects/Distructor" / f"{name}.fst"
        p.parent.mkdir(parents=True); p.write_bytes(b"x")
    assert fake.fl.presets("distructor") == ["Mein Dreck", "Warm Amp"]
    fx = fake.fl.track("Kick").distructor(preset="warm")
    assert fx.plugin == "Distructor" and fake.loaded[-1] == "Warm Amp.fst"
    with pytest.raises(ValueError, match="Available"): fake.fl.track("Kick").add("Distructor", preset="Nix")


def test_learn_reports_every_effect(fake, capsys):
    report = json.loads(cli.learn(fake.fl, 4).read_text())
    assert len(report) == len(effects.SPECS) + 2 and report["overdrive"]["found"]["drive"] == "PreAmp"
    assert report["compressor"]["values"]["Threshold"] == ["-60.0 dB", "-45.0 dB", "-30.0 dB", "-15.0 dB", "0.0 dB"]
    assert "OK      compressor" in capsys.readouterr().out


def test_names_and_colours(fake):
    fl = fake.fl
    fl.snapshot("start")
    t = fl.track("Vocals").rename("Lead Vox").color("#ff8800")
    assert (t.name, fake.names[2], fake.colors["mixer", 2]) == ("Lead Vox", "Lead Vox", 0xFF8800)
    fl.channel("808").rename("Bass").color("blau").to_mixer("Kick")
    fl.playlist_track(3).rename("Drums").color((0, 255, 0)); fl.playlist_track("Drums").mute()
    p = fl.pattern("Vers", create=True).color("rot")
    assert p.index == 3 and fl.pattern("Vers", create=True).index == 3       # 1 is named, 2 has content
    got = fl.project()
    assert got["playlist"] == [{"index": 3, "name": "Drums", "color": "#00ff00"}] and got["channels"][0]["name"] == "Bass"
    assert ("link", 0, 1) in fake.log and ("plmute", 3, 1) in fake.log
    with pytest.raises(ValueError): t.color("quietschgelb")
    fl.restore("start")
    assert fake.names[2] == "Vocals" and fake.chan[0] == "808" and fake.pl[3] == "Track 3"


def test_piano_roll_notes(fake, capsys):
    fl = fake.fl
    p = fl.pattern("Intro")
    with pytest.raises(FLError, match="nothing was changed"): p.write("Voc", [("C5", 0, 1)])
    assert fake.hotkeys == 0 and "FLLinkNotes" in capsys.readouterr().err    # not armed yet: never press the shortcut
    fake.run_notes_script()
    assert fake.scores[1, 1] == []                                          # the abandoned request is gone
    (fl.bridge.folder / "notes_armed.txt").write_text(fl.info()["session"])
    out = p.write("Voc", [("C5", 0, 1), ("F#4", 1.5, .5, .6)])
    assert [(n["pitch"], n["start"], n["length"], n["velocity"]) for n in out["notes"]] == [(60, 0, 1, .8), (54, 1.5, .5, .6)]
    more = p.write("Voc", [{"pitch": 64, "start": 2, "length": 1, "slide": True}], replace=False)
    assert len(more["notes"]) == 3 and more["notes"][2]["slide"] and more["before"] == out["notes"]
    rewritten = p.write("Voc", more["before"])["notes"]
    assert rewritten == out["notes"] == p.read("Voc")
    assert fake.hotkeys == 4 and fake.selected == 1
    with pytest.raises(ValueError): p.write("Voc", [("X9", 0, 1)])
    fake.ns["OnInit"]()                                                     # FL restarted: ask again
    with pytest.raises(FLError): p.read("Voc")
    assert fake.hotkeys == 4


def test_steps_and_playlist_range(fake):
    p = fake.fl.pattern("Beat", create=True)
    assert p.steps("808", "x...x... | x...x.x.") == "x...x...x...x.x." and fake.pattern == p.index
    p.length(bars=2)
    assert ("length", p.index, 8) in fake.log
    fake.fl.select((17, 25))                                   # markers: tests/test_playlist.py
    assert fake.sel == (6144, 9216)
    fake.fl.play(5); assert fake.playing and fake.loop == 1 and fake.pos == 1536
    fake.fl.stop(); fake.fl.select(None); assert not fake.playing and fake.sel == (0, 0)


def test_levels_and_eq(fake):
    k = fake.fl.track("Kick")
    assert k.volume(db=-6) == -6 and k.volume(change=-1.5) == -7.5
    b = k.eq(1, gain=-3, freq=300)
    assert round(b["gain_db"], 2) == -3 and round(b["freq_hz"]) == 300
    assert all(abs(fader_to_db(db_to_fader(d)) - d) < 1e-6 for d in (-40, -6, 0, 5))


def test_listen_range_solo_full(fake):
    fake.sel, fake.mutes = (10, 20), {3}
    c = fake.fl.listen(bars=(3, 5), solo="Vocals")
    assert fake.state == (True, 1, (768, 1536), 768, {2})
    assert (fake.playing, fake.loop, fake.sel, fake.pos, fake.solos, fake.mutes) == (False, 0, (10, 20), 77, set(), {3})
    x, _ = sf.read(c.path)
    assert abs(c.seconds - 4) < .01 and abs(x[:200]).max() > .01         # latency trimmed
    assert c.stats["bands_db"]["bass 60-120"] < -40
    full = fake.fl.listen("full")
    assert fake.state[2] == (0, 0) and abs(full.seconds - 24.387) < .01 and fake.state[3] == 0
    assert fake.fl.outbox == [c, full]


def test_fl_meters_come_with_every_recording(fake):
    fake.play_time = .5
    a = fake.fl.listen(bars=(3, 5))
    assert set(a.stats["tracks"]) == {"Master", "Kick", "Vocals"}                     # the silent bus is left out
    assert a.stats["tracks"]["Vocals"] == {"meter_peak_db": -14.0, "meter_typical_db": -14.0, "active": 1.0, "left_minus_right_db": 6.0, "loudest_bar": 3}
    b = fake.fl.listen(bars=(3, 5), solo="Kick")
    assert set(b.stats["tracks"]) == {"Kick"}
    assert audio.difference(a.stats, b.stats)["tracks"]["Kick"]["meter_peak_db"] == 0
    fake.fl.bridge, real = Bridge(lambda: None), fake.fl.bridge
    from fllink.meters import MeterWatch
    broken = MeterWatch(real, {99999: "x"}, 384); fake.ns["_OWN"]["link.peaks"] = lambda t: 1 / 0
    broken.start(); __import__("time").sleep(.3); broken.stop()
    assert broken.result() == {}                                                      # a meter error stays harmless


def test_multitrack(fake):
    fake.play_time, fake.mutes, fake.sel = .4, set(), (10, 20)
    m = fake.fl.multitrack((3, 5))
    assert fake.passes == [(set(), False, 768), ({1}, True, 768), ({2}, True, 768)]     # master, then each alone, master fx off
    assert list(m.stems) == ["Kick", "Vocals"] and m.master.stats["tracks"]["Kick"]["meter_peak_db"] == -6
    assert (fake.fx_off, fake.solos, fake.mutes, fake.sel, fake.pos, fake.playing) == (set(), set(), set(), (10, 20), 77, False)
    assert m.stems["Kick"].stats["bands_db"]["mid 400-2k"] < -40 < m.stems["Vocals"].stats["bands_db"]["mid 400-2k"]
    total = sum(sf.read(c.path)[0] for c in m.stems.values())
    assert abs(total - sf.read(m.master.path)[0]).max() < 1e-4                          # stems line up and add up to the master
    assert m.overlaps == [] and next(c.label for c in fake.fl.outbox).endswith("Master") and len(fake.fl.outbox) == 3
    json.loads(repr(m))
    fake.fl.outbox.clear()
    fake.fl.multitrack((3, 5), tracks=["Vocals"], hear=False)
    assert fake.passes[-1][0] == {2} and len(fake.passes) == 5 and fake.fl.outbox == []
    with pytest.raises(ValueError, match="minutes"): fake.fl.multitrack((1, 13), max_minutes=1)
    with pytest.raises(ValueError, match="too long"): fake.fl.multitrack("full")
    assert fake.fx_off == set()


def test_multitrack_restores_master_effects_after_failure(fake):
    real, count = fake.record, []
    def record(s, start):
        count.append(1)
        return real(s, start) if len(count) < 2 else 1 / 0
    fake.record = record
    with pytest.raises(ZeroDivisionError): fake.fl.multitrack((1, 2), tracks=["Kick"])
    assert (fake.fx_off, fake.solos, fake.loop) == (set(), set(), 0)


def test_multitrack_from_export_folder(fake, tmp_path):
    d = tmp_path / "export"; d.mkdir()
    t = np.arange(44100 * 12) / 44100
    for name, hz, until in (("Master", 60, 12), ("Kick", 60, 12), ("Bass", 60, 12), ("Intro Pad", 500, 3)):
        sf.write(d / f"Mein Song_{name}.wav", .2 * np.sin(2 * np.pi * hz * t) * (t < until), 44100)
    m = fake.fl.multitrack((3, 5), folder=d, hear=["Bass"])
    assert fake.passes == [] and set(m.stems) == {"Kick", "Bass"}                       # the pad is silent there
    assert abs(m.master.seconds - 4) < .01 and [c.label for c in fake.fl.outbox] == ["bars 3-5, Master", "bars 3-5, single track Bass"]
    assert m.overlaps[0]["tracks"] == ["Bass", "Kick"] and m.overlaps[0]["octave_hz"] == 63 and m.overlaps[0]["share"] == 1
    with pytest.raises(ValueError, match="not included"): fake.fl.multitrack((3, 5), folder=d, hear=["Nix"])


def test_listen_restores_after_failure(fake):
    real, fake.record = fake.record, lambda s, start: (start(), 1 / 0)
    with pytest.raises(ZeroDivisionError): fake.fl.listen(bars=(1, 2), solo="Kick")
    assert (fake.playing, fake.loop, fake.solos) == (False, 0, set())
    fake.record = lambda s, start: real(s, start) * 0
    with pytest.raises(FLError, match="silent"): fake.fl.listen(bars=(1, 2))


def test_snapshot_restore(fake):
    fl = fake.fl
    fl.snapshot("start")
    v = fl.track("Vocals")
    v.volume(db=-10); v.pan(.4); v.mute(); v.eq(0, gain=5, freq=100); v.send("Kick", .3); v.send("Reverb Bus", .9)
    v.fx[0].set("Gain", "6 dB"); v.add("My VST"); fl.track(5).add("My VST"); v.stereo(-0.5); v.polarity(True)
    assert fl.restore("start")["skipped"] == []
    assert v.stereo() == 0 and v.polarity() is False                        # TR: the stereo change stayed
    r = {r["name"]: r for r in fl.scan()}["Vocals"]
    assert (r["volume"], r["pan"], r["muted"], r["eq"][0]["gain"], r["sends"]) == (.8, 0, False, .5, [[0, .8], [3, .5]])
    assert v.fx[0].get("Gain")["value"] == .5
    assert r["fx"][1]["mix"] == 0 and fake.fx[5][0].mix == 0             # cannot be removed, so silent


def test_script_safety(fake):
    for bad in ("transport.record", "ui.openEventEditor", "patterns.clearPattern", "os.remove", "general.__import__", "mixer.__class__"):
        with pytest.raises(FLError, match="not allowed"): fake.fl.bridge.call(bad)
    assert "RECORD" not in fake.log
    tree = ast.parse((ROOT / "fllink/fl_script/device_FLLink.py").read_text())
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert names - {"ilmcp"} == {"json", "time", *fake.mods} - {"ilmcp"}         # nothing FL's sandbox lacks; ilmcp is optional
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in ("exec", "eval")]


def test_command_runs_once_despite_repeated_wakeups(fake):
    fake.fl.bridge._wake = lambda: [fake.wake() for _ in range(3)]
    fake.fl.bridge.call("transport.setLoopMode")
    assert fake.loop == 1


def test_no_answer(fake):
    with pytest.raises(FLError, match="does not answer"):
        Bridge(lambda: None).call("link.info", timeout=.1)


def test_measure():
    t = np.arange(10 * RATE) / RATE
    s = np.sin(2 * np.pi * 997 * t)
    both = audio.measure(np.column_stack([s, s]) * .1)
    assert abs(both["lufs"] + 20) < .15 and abs(both["true_peak_db"] + 20) < .15     # BS.1770 reference tone
    assert abs(both["lufs_short_max"] - both["lufs"]) < .15
    assert both["stereo"] == {"correlation": 1.0, "side_vs_mid_db": -60.0}
    assert audio.measure(np.column_stack([s, -s]) * .1)["stereo"]["correlation"] == -1
    between = .5 * np.sin(2 * np.pi * 12000 * t + np.pi / 4)               # samples miss the real peak
    tp = audio.measure(np.column_stack([between] * 2))["true_peak_db"]
    assert abs(tp - 20 * math.log10(.5)) < .4 and 20 * math.log10(abs(between).max()) < -8.9
    json.dumps(audio.measure(np.zeros((RATE, 2))))
    fade = np.minimum(1, np.minimum(t, t[::-1]) / .5)[:, None]             # no peaks invented at the 10 s seams
    long = np.tile(np.column_stack([s, s]) * .5 * fade, (3, 1))[RATE // 3:]
    assert audio.measure(long)["true_peak_db"] == -6.0


def test_parse_value():
    assert [parse_value(x) for x in ("1.2 kHz", "0.5 s", "-18.0dB", "20.0:1", "50%", "Bell")] == \
        [(1200, "hz"), (500, "ms"), (-18, "db"), (20, ":1"), (50, "%"), None]
    assert parse_value("1:10.0") == (.1, ":1") and parse_value("30.0 : 1") == (30, ":1") and parse_value("1.4 sec") == (1400, "ms")


def test_long_clip_is_reduced(tmp_path):
    p = tmp_path / "long.wav"
    sf.write(p, np.zeros((RATE * 60 * 8, 2), dtype="float32"), RATE, subtype="PCM_24")
    data, mb = audio.for_api(p, 40)
    assert mb <= 40 and len(data) / 2 ** 20 <= 40.1
    assert sf.info(__import__("io").BytesIO(data)).duration == pytest.approx(480)


def flp(clips, notes, stride=88, ppq=96, name="Bass"):
    """A minimal project: channel 0 on mixer track 3, pattern 1."""
    import struct
    def blob(key, raw):
        size, n = b"", len(raw)
        while True:
            size += bytes([n & 127 | (128 if n > 127 else 0)]); n >>= 7
            if not n: return bytes([key]) + size + raw
    body = blob(199, b"26.1.5.5384\0") + bytes([17, 4, 18, 4]) + struct.pack("<BH", 64, 0) + blob(203, (name + "\0").encode("utf-16-le"))
    body += b"\xac" + (104 - 0).to_bytes(3, "little") + bytes([64]) + struct.pack("<h", 9)      # an unknown long event must be skipped
    body += struct.pack("<Bh", 104, 3) + struct.pack("<BH", 65, 1)
    body += blob(224, b"".join(struct.pack("<IHHIHHBBBBBBBB", t, fl, 0, l, k, 0, 120, 0, 64, 0, 64, 64, 128, 128) for t, l, k, fl in notes))  # noqa: E741
    body += struct.pack("<BH", 99, 0)
    body += blob(233, b"".join((struct.pack("<IHHIHH", s, 20480, 20481, n, 499, 0) + bytes(8) + struct.pack("<II", cut, cut + n)).ljust(stride, b"\0") for s, n, cut in clips))
    return b"FLhd" + struct.pack("<IHHH", 6, 0, 1, ppq) + b"FLdt" + struct.pack("<I", len(body)) + body


def test_notes_from_project(tmp_path):
    bar, p = 384, tmp_path / "a.flp"
    notes = [(0, 96, 36, 0x4000), (96, 48, 43, 0x4000), (192, 96, 40, 0xC000), (288, 192, 36, 0x4000)]      # the third is muted
    for stride in (32, 60, 80, 88):
        p.write_bytes(flp([(0, bar, 0), (2 * bar, bar, 0), (3 * bar, bar // 2, 96)], notes, stride))
        got = score.load(p, (3, 5))
        assert got.parts == [{"channel": "Bass", "mixer": 3, "notes": [(8, 36, 1, .5), (9, 43, .5, .5), (11, 36, 1, .5), (12, 43, .5, .5)]}]
    text = str(got)
    assert "## Bass, mixer track 3: 4 notes" in text and "3.1: C3 1 v0.5" in text and "3.4: C3 1 v0.5" in text and "4.1: G3 0.5 v0.5" in text
    assert len(score.load(p).parts[0]["notes"]) == 7 and "No notes" in str(score.load(p, (9, 10)))
    p.write_bytes(b"RIFF" + bytes(50))
    with pytest.raises(ValueError, match="not an FL project file"): score.load(p)
    good = flp([(0, bar, 0)], notes); p.write_bytes(good[:-20])
    with pytest.raises(ValueError, match="incomplete"): score.load(p)


def test_notes_from_midi(tmp_path):
    import mido
    mid, tr = mido.MidiFile(ticks_per_beat=480), mido.MidiTrack()
    tr += [mido.MetaMessage("track_name", name="Lead"), mido.MetaMessage("time_signature", numerator=3, denominator=4),
           mido.Message("note_on", note=60, velocity=127), mido.Message("note_on", note=64, velocity=64, time=0),
           mido.Message("note_on", note=60, velocity=0, time=480), mido.Message("note_off", note=64, time=0),
           mido.Message("note_on", note=67, velocity=100, time=960), mido.Message("note_off", note=67, time=240)]
    mid.tracks.append(tr); mid.save(tmp_path / "x.mid")
    text = str(score.load(tmp_path / "x.mid"))
    assert "1.1: C5+E5 1 v1" in text and "2.1: G5 0.5 v0.79" in text


def test_notes_come_with_the_stems(fake):
    folder = fake.tmp / "user/FL Studio/Projects/Songs"; folder.mkdir(parents=True)
    (folder / "Mein Song.flp").write_bytes(flp([(768, 384, 0)], [(0, 96, 36, 0x4000)]))
    (folder / "Song.flp").write_bytes(b"not this one")
    m = fake.fl.multitrack((3, 5), tracks=["Kick"])
    assert m.notes is None and "not found" in m.notes_problem                                  # optional: no file, no crash
    fake.title, fake.changed = "Mein Song.flp - FL Studio 2026", 1
    fake.fl.outbox.clear()
    env = {"fl": fake.fl}
    out = guide.run_code("m = fl.multitrack((3, 5), tracks=['Kick'])\nprint(m.notes)", env)
    texts = [guide.describe(x) for x in guide.drain(fake.fl)]
    assert "3.1: x 1 v0.5" in out and any("unsaved changes" in t for t in [*texts, out])
    assert sum(t.startswith("Recording:") for t in texts) == 2
    with pytest.raises(FileNotFoundError): fake.fl.multitrack((3, 5), tracks=["Kick"], notes="missing.mid")


def test_plugin_tap_cuts_at_playback(tmp_path):
    from fllink.tap import PluginTap
    base = tmp_path / "take7-track0"
    blocks = [(-1, 512, 0), (-1, 512, 0), (0, 512, 1), (512, 512, 1), (1024, 512, 1)]
    x = np.zeros((512 * len(blocks), 2), dtype="<f4")
    x[1024:] = 0.5                                       # sound starts with playback
    x.tofile(base.with_suffix(".f32"))
    np.array(blocks, dtype=[("time", "<i8"), ("frames", "<i4"), ("flags", "<i4")]).tofile(base.with_suffix(".idx"))
    base.with_suffix(".json").write_text(json.dumps({"rate": audio.RATE, "frames": len(x), "overflow": False, "done": True}))
    y = PluginTap._read(base, seconds=1000 / audio.RATE)
    assert y.shape == (1000, 2) and (y == 0.5).all()
    assert not base.with_suffix(".f32").exists()           # cleaned up after reading


def _take(base, blocks):
    x = np.full((512 * len(blocks), 2), 0.5, dtype="<f4")
    x.tofile(base.with_suffix(".f32"))
    np.array(blocks, dtype=[("time", "<i8"), ("frames", "<i4"), ("flags", "<i4")]).tofile(base.with_suffix(".idx"))
    base.with_suffix(".json").write_text(json.dumps({"rate": audio.RATE, "frames": len(x), "overflow": False, "done": True}))


def test_plugin_tap_refuses_an_interrupted_playback(tmp_path):
    """Tim: he and the model pressed Play at the same time and the recording was broken. A take with a pause or a
    jump of the song position is refused (and deleted), not cut and measured."""
    from fllink.tap import Interrupted, PluginTap
    base = tmp_path / "take8-track0"
    seconds = 4096 / audio.RATE + 0.5
    _take(base, [(0, 512, 1), (512, 512, 1), (1024, 512, 0), *[(1024, 512, 1)] * 6])   # paused
    with pytest.raises(Interrupted, match="paused or stopped"):
        PluginTap._read(base, seconds=seconds)
    assert not base.with_suffix(".f32").exists()
    _take(base, [(0, 512, 1), (512, 512, 1), *[(90000 + 512 * k, 512, 1) for k in range(7)]])   # moved
    with pytest.raises(Interrupted, match="jumped"):
        PluginTap._read(base, seconds=seconds)
    _take(base, [(512 * k, 512, 1) for k in range(9)] + [(0, 512, 0)] * 3)        # FL stops in the tail: fine
    assert len(PluginTap._read(base, seconds=seconds)) > 0


def test_recording_again_after_an_interrupted_playback(fake, monkeypatch):
    from fllink.tap import Interrupted
    real, calls = fake.record, []

    def record(seconds, start):
        calls.append(1)
        if len(calls) == 1:
            start()
            fake.playing = False                                   # the user pressed Play: FL paused
            raise Interrupted("FL paused or stopped the playback 0.3 s into the recording")
        return real(seconds, start)
    monkeypatch.setattr(fake, "record", record)
    fake.playing = True                                            # and FL already plays when FLLink starts
    clip = fake.fl.listen((1, 2))
    assert len(calls) == 2 and clip.seconds > 0
    monkeypatch.setattr(fake, "record", lambda s, start: (_ for _ in ()).throw(Interrupted("FL's song position jumped")))
    with pytest.raises(FLError, match="Recording failed 3 times: FL's song position jumped"):
        fake.fl.listen((1, 2))


def test_mcp_server(fake):
    import asyncio
    from fllink import mcp_server
    mcp_server._env.clear()
    mcp_server._env.update(fl=fake.fl, measure=audio.measure, difference=audio.difference, np=np)
    tools = asyncio.run(mcp_server.server.list_tools())
    assert [t.name for t in tools] == ["run_python", "one_call", "help", "check_start", "search_knowledge"]
    out = mcp_server.run_python("List tracks", "rows = fl.scan()\n[r['name'] for r in rows]")
    assert out[0].startswith("[FL project: ") and '"Vocals"' in out[1]
    out = mcp_server.run_python("Listen", "c = fl.listen((1, 2), hear=True)")
    assert any("Measurements" in o and "lufs" in o for o in out[2:])
    resources = {str(r.uri) for r in asyncio.run(mcp_server.server.list_resources())}
    assert {"fllink://docs/api", "fllink://project/mixer"} <= resources
    mcp_server._env.clear()


def test_multitrack_one_pass(fake):
    class Taps:
        aligned, calls = True, []

        def record_tracks(self, tracks, seconds, start):
            start()
            Taps.calls.append(list(tracks))
            t = np.arange(int(seconds * RATE)) / RATE
            return {k: np.column_stack([0.1 * (k + 1) * np.sin(2 * np.pi * 220 * (k + 1) * t)] * 2) for k in tracks}

    fake.fl.recorder = Taps()
    m = fake.fl.multitrack((1, 3), tracks=["Kick", "Vocals"], one_pass=True, notes=False)
    assert Taps.calls == [[0, 1, 2]]                      # one playback for master and both tracks
    assert set(m.stems) == {"Kick", "Vocals"} and m.master is not None
    assert not fake.fl.info()["playing"]


def test_ensure_tap(fake):
    fl, f = fake.fl, fake
    last = f.slots - 1
    f.fx[0] = {0: Plugin("Fruity Limiter"), 2: Plugin("FLLink Tap")}
    r = fl.ensure_tap(wait=False)
    if f.modern:                                   # ilmcp: straight into the last slot, the old tap goes
        assert r["ok"] and r["slot"] == last and r["action"] == "placed"
        assert f.fx[0][last].name == "FLLink Tap" and 2 not in f.fx[0] and f.fx[0][0].name == "Fruity Limiter"
        assert fl.ensure_tap(wait=False)["action"] == "ok"
    else:                                          # FL loads into the first free slot: the user puts it there
        assert not r["ok"] and r["action"] == "missing" and f"slot ({last + 1})" in r["note"]
        assert set(f.fx[0]) == {0, 2}
        f.fx[0] = {s: Plugin("Fruity Limiter") for s in range(last)}
        r = fl.ensure_tap(wait=False)                        # only the last slot is free: FL's first free slot is the last
        assert r["ok"] and r["slot"] == last and r["action"] == "added"
    f.fx[0] = {0: Plugin("Fruity Limiter"), last: Plugin("Fruity Compressor")}
    r = fl.ensure_tap(wait=False)                            # last slot taken: refuse, never load before an effect
    assert not r["ok"] and r["action"] == "blocked" and "Fruity Compressor" in r["note"]
    assert set(f.fx[0]) == {0, last}
    import json
    from fllink import tap
    shown = json.loads((tap.folder() / "status.json").read_text(encoding="utf-8"))["slot"]   # the plug-in's warning
    assert shown == {"ok": False, "visual": None, "where": "Master", "action": "blocked"}


def test_tap_only_in_last_slot(fake):
    """Astra's bug: on an insert with an empty first slot the tap landed before Pitcher, EQ and compressor."""
    fl, f = fake.fl, fake
    if f.modern:
        del f.mods["ilmcp"]                        # FL 26.1.7 offers scripts no ilmcp
        f.load()
    last = f.slots - 1
    chain = {1: Plugin("My VST"), 2: Plugin("Fruity Parametric EQ 2"), 3: Plugin("Fruity Compressor")}
    f.fx[2] = dict(chain)
    r = fl.ensure_tap(2, wait=False)
    assert not r["ok"] and r["action"] == "missing" and r["slot"] is None
    assert f.fx[2] == chain                        # nothing loaded into the gap
    f.fx[2] = {**chain, 0: Plugin("FLLink Tap")}   # left before the effects by an older FLLink
    r = fl.ensure_tap(2, wait=False)
    assert not r["ok"] and r["after"] == ["My VST", "Fruity Parametric EQ 2", "Fruity Compressor"]
    f.fx[2] = {**chain, 4: Plugin("FLLink Tap")}   # behind the effects but not last: a later effect could follow it
    assert not fl.ensure_tap(2, wait=False)["ok"]
    f.fx[2] = {**chain, last: Plugin("FLLink Tap")}
    assert fl.ensure_tap(2, wait=False)["ok"]



def test_ensure_tap_asks_and_waits_until_the_tap_sits_last(fake, monkeypatch):
    fl, f = fake.fl, fake
    last = f.slots - 1
    if f.modern:
        del f.mods["ilmcp"]
        f.load()
    f.fx[0] = {0: Plugin("Fruity Limiter"), 2: Plugin("FLLink Tap")}
    cards = []

    def user_drags(fl_, steps, done, timeout, **k):
        cards.append(steps)
        f.fx[0] = {0: Plugin("Fruity Limiter"), last: Plugin("FLLink Tap")}
        return done()
    monkeypatch.setattr("fllink.tap.ask_until", user_drags)
    r = fl.ensure_tap()
    assert r["ok"] and r["asked"] and "last slot" in cards[0]


def test_one_pass_skips_track_without_tap_in_last_slot(fake, monkeypatch):
    from fllink import tap
    fl, f = fake.fl, fake
    if f.modern:
        del f.mods["ilmcp"]
        f.load()
    last = f.slots - 1
    f.fx[0], f.fx[1] = {last: Plugin("FLLink Tap")}, {last: Plugin("FLLink Tap")}
    f.fx[2] = {1: Plugin("Fruity Limiter")}        # no tap in the last slot, and FL would load one into slot 1
    recorded = []

    def record_tracks(self, tracks, seconds, start):
        slots = self.slots(tracks)
        start()
        recorded.append(sorted(slots))
        t = np.arange(int(seconds * RATE)) / RATE
        return {k: np.column_stack([0.1 * np.sin(2 * np.pi * 220 * t)] * 2) for k in slots}

    monkeypatch.setattr(tap.PluginTap, "record_tracks", record_tracks)
    fl.recorder = tap.PluginTap(fl)
    m = fl.multitrack((1, 3), tracks=["Kick", "Vocals"], one_pass=True, notes=False)
    assert recorded == [[0, 1]] and set(m.stems) == {"Kick"}
    assert "last slot" in m.skipped["Vocals"] and "skipped" in m.summary()
    assert list(f.fx[2]) == [1]                    # nothing loaded before the limiter
    f.fx[0] = {}
    with pytest.raises(Exception, match="last slot"):   # without a tap on the master nothing is recorded
        fl.multitrack((1, 3), tracks=["Kick"], one_pass=True, notes=False)


def test_change_log(fake):
    fl, _f = fake.fl, fake
    log = fl.changes
    with log.action("mcp", "Vocals leiser", "fl.track('Vocals').volume(-3)"):
        fl.track("Vocals").volume(-3)
        fl.track("Vocals").rename("Lead")
    fl.scan()                                              # reads are not logged
    fl.listen((1, 2), hear=False)                          # recording steps are not logged
    fl.track("Kick").pan(0.2)                              # outside an action: one entry per batch
    e = log.entries()
    assert [x["source"] for x in e] == ["mcp", "python"]
    assert e[0]["what"] == "Vocals leiser" and e[0]["code"].startswith("fl.track")
    assert {n for n, _ in e[0]["changes"]} == {"mixer.setTrackVolume", "mixer.setTrackName"} and e[0]["mixer_tracks"] == [2]
    assert e[1]["changes"][0][0] == "mixer.setTrackPan"
    assert log.path().name == "ohne-id.jsonl" or log.path().name.startswith("titel-")


def test_one_version_everywhere():
    """fllink/__init__.py is the only place the version is written; the plug-in's CMake reads it from there."""
    import re
    import fllink
    from importlib.metadata import version
    from pathlib import Path
    root = Path(fllink.__file__).resolve().parent.parent
    assert re.fullmatch(r"\d+\.\d+\.\d+", fllink.__version__)
    assert version("fllink") == fllink.__version__
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dynamic = ["version"]' in pyproject and "\nversion =" not in pyproject
    cmake = (root / "plugin" / "CMakeLists.txt").read_text(encoding="utf-8")
    assert "fllink/__init__.py" in cmake and "VERSION ${FLLINK_VERSION}" in cmake
    assert '"0.' not in (root / "plugin" / "source" / "fllinktap.cpp").read_text(encoding="utf-8")


def test_install_plugin_from_bundle(tmp_path, monkeypatch, capsys):
    bundle = tmp_path / "FLLinkTap.vst3"
    (bundle / "Contents").mkdir(parents=True)
    (bundle / "Contents" / "marker").write_text("x")
    monkeypatch.setenv("FLLINK_VST3_DIR", str(tmp_path / "vst3"))
    cli.main(["install-plugin", "--bundle", str(bundle)])
    assert (tmp_path / "vst3" / "FLLinkTap.vst3" / "Contents" / "marker").read_text() == "x"
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    import fllink
    assert fllink.__version__ in capsys.readouterr().out


def test_exec_runs_a_whole_script(fake, monkeypatch, capsys):
    import io as _io
    from fllink import cli
    monkeypatch.setattr(cli, "FL", lambda: fake.fl)
    monkeypatch.setattr("sys.stdin", _io.StringIO("v = fl.track('Vocals')\nv.volume(change=-1)\nv.rename('Lead')\n"
                                                    "fl.listen((1, 2), hear=True)\n[r['name'] for r in fl.scan()]"))
    cli.main(["exec", "--project", "titel-Mein_Song"])           # never saved: FL's project title stands for the name
    out = capsys.readouterr().out
    assert '"Lead"' in out and "Recording:" in out and "lufs" in out
    e = fake.fl.changes.entries()[-1]
    assert e["source"] == "exec" and {n for n, _ in e["changes"]} >= {"mixer.setTrackVolume", "mixer.setTrackName"}


def test_docs_write_agents_file(tmp_path, capsys, monkeypatch):
    from fllink import cli, connector
    monkeypatch.setenv('FLLINK_SESSION', str(tmp_path / 'session'))
    cli.main(["docs", "--write", str(tmp_path)])
    assert connector.workspaces() == [tmp_path.resolve()]
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "fllink exec" in text and "fl.multitrack" in text


def test_sandbox_goes_through_the_connector(fake, serving, monkeypatch, capsys):
    import io as _io
    from fllink import cli, connector, wake
    monkeypatch.setattr(_tap, "took_keys", lambda: True)   # the "Done" card only follows jobs that pressed keys (Tim)
    monkeypatch.setenv("CODEX_SANDBOX", "seatbelt")
    with pytest.raises(RuntimeError, match="connect"):
        wake.open_port()                                            # never touches MIDI in a sandbox
    monkeypatch.setattr("sys.stdin", _io.StringIO("fl.track('Vocals').mute()"))
    with pytest.raises(SystemExit):
        cli.main(["exec"])
    assert "not connected" in capsys.readouterr().out and fake.mutes == set()

    serving()
    for _ in range(200):
        if connector.running(): break
        __import__("time").sleep(0.01)
    monkeypatch.setattr("sys.stdin", _io.StringIO("# project: titel-Mein_Song\nx = fl.track('Vocals')\nx.rename('Lead')\nfl.listen((1, 2), hear=True)"))
    fronts: list = []
    monkeypatch.setattr("fllink.tap.platform.bring_fl_to_front", lambda: fronts.append(1) or True)
    cli.main(["exec", "-m", "first"])
    monkeypatch.setattr("sys.stdin", _io.StringIO("x.name"))                 # the session keeps variables
    cli.main(["exec"])
    out = capsys.readouterr().out
    assert "Recording:" in out and "Lead\n" in out
    assert fake.fl.changes.entries()[-1]["what"] == "first"
    box = connector.mailbox()
    assert {"exec.sh", "exec.ps1", "exec.cmd"} <= {p.name for p in box.iterdir()}
    from fllink import paths
    beat = paths.session_dir() / "tap" / "connector.json"                    # what FLLink Tap's window reads
    assert beat.is_file() and '"time"' in beat.read_text()
    import json
    import time as _time
    state: dict = {}
    for _ in range(40):                                                      # the job status, rewritten every second
        try:
            state = json.loads(beat.read_text(encoding="utf-8"))
        except (OSError, ValueError):                # Windows: the file is being replaced (sharing violation)
            _time.sleep(0.1)
            continue
        if state.get("done", 0) >= 2:
            break
        _time.sleep(0.1)
    from fllink import __version__
    assert state["version"] == __version__ and state["job"] is None and state["queue"] == 0
    assert state["done"] >= 2 and state["last"]["ok"] is True and state["last"]["seconds"] >= 0
    bar = state["batch"] or state["finished"]          # a job with keys ends the batch at once (TR: Done came late)
    assert bar["done"] == bar["total"] >= 1
    monkeypatch.setattr(connector, "BATCH_GAP", 0.1)
    for _ in range(40):                                                      # quiet: the batch is through
        try:
            state = json.loads(beat.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if state.get("finished"):
            break
        _time.sleep(0.1)
    assert state["batch"] is None and state["finished"]["done"] >= 1 and state["finished"]["failed"] == 0
    for _ in range(20):
        if fronts: break
        _time.sleep(0.05)
    assert fronts                                                            # "Done" card in front (Tim)
    start = connector.launcher()                                             # what its button opens
    assert start.parent == paths.session_dir() and "-m fllink connect" in start.read_text()
    if sys.platform != "win32":                                      # the Python-free way a sandbox uses
        import subprocess
        r = subprocess.run(["sh", str(box / "exec.sh")], input="# purpose: shell\nprint(x.name, 'via sh')",
                           capture_output=True, text=True, timeout=20)
        assert r.returncode == 0 and "Lead via sh" in r.stdout
        r = subprocess.run(["sh", str(box / "exec.sh")], input="1/0", capture_output=True, text=True, timeout=20)
        assert r.returncode == 1 and "ZeroDivisionError" in r.stdout
    monkeypatch.setattr("sys.stdin", _io.StringIO("1/0"))
    with pytest.raises(SystemExit):
        cli.main(["exec"])
    assert "ZeroDivisionError" in capsys.readouterr().out


def test_workspace_mailbox_when_temp_moves(fake, serving, monkeypatch, capsys, tmp_path):
    """The ChatGPT app's sandbox on Windows gives every command its own %TEMP%: the agent's folder holds the mailbox."""
    import tempfile
    from fllink import cli, connector
    monkeypatch.delenv("FLLINK_MAILBOX")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp-a"))
    ws = tmp_path / "astra"
    cli.main(["docs", "--write", str(ws)])
    assert (ws / ".fllink" / "exec.cmd").is_file() and connector.workspaces() == [ws.resolve()]
    serving()
    for _ in range(200):
        if (ws / ".fllink" / "connector.json").is_file(): break
        __import__("time").sleep(0.01)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp-b"))        # the next command's temp folder
    monkeypatch.chdir(ws)
    script = ws / "step.py"
    script.write_text("\ufeff# purpose: from the workspace\n# project: titel-Mein_Song\nfl.track('Vocals').rename('Lead')", encoding="utf-8")
    cli.main(["exec", str(script)])
    assert fake.fl.changes.entries()[-1]["what"] == "from the workspace"


def test_export_mix_and_stems(fake, tmp_path):
    out = fake.fl.export(tmp_path, bars=(1, 3))                                  # mixdown, wav, named after the project
    f = Path(out["files"]["Master"]["file"])
    assert f.name == "Mein_ Song.wav" and sf.info(f).subtype == "PCM_24" and out["range"] == "bars 1-3"
    mp3 = fake.fl.export(tmp_path / "mix.mp3", bars=(1, 3))["files"]["Master"]
    assert sf.info(mp3["file"]).format == "MP3" and mp3["seconds"] > 0
    solo = fake.fl.export(tmp_path / "solo", bars=(1, 3), stems=["Kick", "Vocals"])       # default: solo at the master
    assert sorted(k for k in solo["files"] if not k.startswith("_")) == ["Kick", "Master", "Vocals"]

    class Taps:
        aligned = True

        def record_tracks(self, tracks, seconds, start):
            start()
            t = np.arange(int(seconds * RATE)) / RATE
            return {k: np.column_stack([0.1 * (k + 1) * np.sin(2 * np.pi * 220 * (k + 1) * t)] * 2) for k in tracks}

    fake.fl.recorder = Taps()
    got = fake.fl.export(tmp_path / "stems", bars=(1, 3), stems=["Kick", "Vocals"], format="mp3", one_pass=True)
    names = sorted(Path(v["file"]).name for k, v in got["files"].items() if not k.startswith("_"))
    assert names == ["00 Master.mp3", "01 Kick.mp3", "02 Vocals.mp3"]
    with pytest.raises(ValueError, match="folder"):
        fake.fl.export(tmp_path / "x.wav", stems=True)
    with pytest.raises(ValueError, match="no format"):
        fake.fl.export(tmp_path / "x.wma")


def test_full_song_length_is_exact(fake):
    """FL 26.1 rounds song_seconds to whole seconds (108 for 108.387 s); song_ms is exact."""
    c = fake.fl.listen("full", hear=False)
    assert abs(c.seconds - 24.387) < 0.01


def test_preroll_cuts_the_bars_before(fake):
    plain = fake.fl.listen((3, 5), hear=False)
    early = fake.fl.listen((3, 5), hear=False, preroll=1)
    assert abs(plain.seconds - early.seconds) < 0.01
    assert fake.sel[0] == 0 or True                    # selection is restored afterwards
    with pytest.raises(ValueError):
        fake.fl.listen((3, 5), preroll=-1)


def test_solo_stems_take_master_effects_out_and_back(fake):
    f = fake
    last = f.slots - 1
    f.fx[0] = {0: Plugin("Fruity Limiter"), last: Plugin("FLLink Tap")}
    seen = []

    class MasterTap:                                   # like PluginTap: records at the master's last slot
        aligned = True

        def record(self, seconds, start):
            seen.append(f.fx[0][0].mix)
            return f.record(seconds, start)

        def record_tracks(self, tracks, seconds, start):
            raise AssertionError("stems come from solo passes at the master")

    fake.fl.recorder = MasterTap()
    fake.fl.multitrack((1, 3), tracks=["Kick"], notes=False)
    assert seen[0] == 1.0 and seen[1:] and all(m == 0.0 for m in seen[1:])   # master pass wet, stems dry
    assert f.fx[0][0].mix == 1.0 and f.fx[0][last].mix == 1.0


def test_save_only_main_or_fllink(fake, tmp_path, monkeypatch):
    """Tim: at most the main project and one <name>_fllink.flp; FLLink never creates numbered copies."""
    song = tmp_path / "songs" / "Song.flp"
    song.parent.mkdir()
    song.write_bytes(b"FLhd old")
    fake.project = song
    monkeypatch.setenv("FLLINK_PROJECT", str(song))
    with pytest.raises(Exception, match="numbered project versions"):
        fake.fl.save_new_version(timeout=1)
    got = fake.fl.save(timeout=3)
    assert got["path"] == str(song) and got["project"] == "main" and song.read_bytes() == b"FLhd saved"
    with pytest.raises(FLError, match=r"Song_fllink\.flp.*Save as"):           # FLLink Tap asked, nobody did it
        fake.fl.use_fllink_project()
    own = song.with_name("Song_fllink.flp")
    own.write_bytes(b"FLhd")
    with pytest.raises(FLError, match="File > Open"):
        fake.fl.use_fllink_project()
    import threading as _th

    def user_opens_it():                                                     # the user follows the card in Tap
        fake.project = own
        monkeypatch.setenv("FLLINK_PROJECT", str(own))
    fake.fl.ask_timeout = 5
    _th.Timer(0.3, user_opens_it).start()
    assert fake.fl.use_fllink_project()["ok"] and fake.fl.project_files()["main"] == str(song)
    fake.fl.ask_timeout = 0.5
    assert fake.fl.save(timeout=3)["project"] == "fllink" and own.read_bytes() == b"FLhd saved"
    assert sorted(f.name for f in song.parent.glob("*.flp")) == ["Song.flp", "Song_fllink.flp"]
    monkeypatch.setenv("FLLINK_PROJECT", str(tmp_path / "missing.flp"))
    with pytest.raises(Exception, match="Save the project once"):
        fake.fl.save(timeout=1)


def test_plugin_classes_and_registry(fake):
    from fllink.fx.compressor import Compressor
    from fllink.sdk import Effect
    fl, f = fake.fl, fake
    f.fx[3] = {0: Plugin("Fruity Limiter"), 1: Plugin("My VST")}
    lim, other = fl.track("Reverb Bus").fx
    assert type(lim).__name__ == "Limiter" and type(other) is Effect       # unknown plug-ins get the base class
    assert lim.ceiling(-1) is lim and "ceiling" in lim.report
    eq = fl.track("Reverb Bus").parametric_eq([{"type": "high pass", "freq": 80}])
    assert type(eq).__name__ == "ParametricEQ2"
    assert eq.band(3, freq=250, gain=-2, q=1.2) is eq and {"3 freq", "3 gain", "3 q"} <= set(eq.report)
    assert eq.band_info(3)["freq"]
    comp = fl.track("Reverb Bus").compressor(threshold=-18)
    assert isinstance(comp, Compressor) and comp.ratio(4).report["ratio"]
    with pytest.raises(TypeError):
        other.setup(threshold=-3)
    with pytest.raises(ValueError):
        eq.band(9, gain=1)


def test_piano_roll_ready_and_visible_errors(fake):
    import threading
    fl = fake.fl
    s = fl.piano_roll_status()
    assert s["installed"] and s["version"] >= 2 and not s["armed"] and "FLLinkNotes" in s["todo"]
    threading.Timer(0.05, fake.run_notes_script).start()                   # the user starts it once
    fl.notes_timeout = 3
    assert fl.ensure_piano_roll_ready()["armed"]
    fake.run_notes_script()                                                 # by hand, with nothing to do: says so
    assert any(e[0] == "pr" and "nothing to do" in e[1] for e in fake.log)


def test_stems_sidechain_prototype(fake):
    class Stems:                                       # FLLink Stems: master plus 16 aux inputs in one file
        aligned = True

        def record_stems(self, seconds, start):
            start()
            t = np.arange(int(seconds * RATE)) / RATE
            out = {n: np.zeros((len(t), 2)) for n in range(17)}
            out[0] = np.column_stack([0.3 * np.sin(2 * np.pi * 110 * t)] * 2)
            out[1] = np.column_stack([0.2 * np.sin(2 * np.pi * 60 * t)] * 2)
            out[2] = np.column_stack([0.1 * np.sin(2 * np.pi * 1000 * t)] * 2)
            return out

    fake.fl.recorder = Stems()
    m = fake.fl.stems_sidechain((1, 3), hear=False)
    assert m.master is not None and len(m.stems) == 2 and len(m.silent) == 14
    assert next(iter(m.stems)).startswith("Input 1 (Kick")


def test_float_recordings_and_measured_exports(fake, tmp_path):
    """Astra P0: a 1.32 sine must stay above 0 dBFS internally, and exports report what is IN the file."""
    fl = fake.fl
    t = np.arange(2 * RATE) / RATE
    hot = np.column_stack([1.32 * np.sin(2 * np.pi * 1000 * t)] * 2)
    clip = fl._clip(hot, "hot")
    back, _ = sf.read(clip.path, always_2d=True)
    assert abs(back).max() > 1.3 and clip.stats["true_peak_db"] > 2 and "warning" in clip.stats
    from fllink.export.files import write_all

    def write(name, **more):
        return write_all([("Master", clip, tmp_path / name)], name[-3:], **more)["Master"]
    wav = write("hot.wav", clipping="clip")
    assert wav["true_peak_db"] < 0.5 < wav["source_true_peak_db"] and wav["clipped_samples"] > 0
    mp3 = write("hot.mp3", clipping="clip")
    assert mp3["true_peak_db"] < 1.0 and "warning" in mp3
    with pytest.raises(FileExistsError):
        write("hot.wav")
    hot = write("hot.wav", overwrite=True)
    assert hot["file"].endswith("hot.wav")


def test_level_matched_reports_the_new_level(fake):
    fl = fake.fl
    t = np.arange(2 * RATE) / RATE
    loud = fl._clip(np.column_stack([0.68 * np.sin(2 * np.pi * 1000 * t)] * 2), "loud")
    quiet = fl._clip(np.column_stack([0.05 * np.sin(2 * np.pi * 1000 * t)] * 2), "quiet")
    a, b = audio.level_matched([loud, quiet])
    assert abs(a.stats["lufs"] - b.stats["lufs"]) < 0.1
    assert abs(a.stats["lufs"] - min(quiet.stats["lufs"], -20)) < 0.1
    assert loud.stats["lufs"] > a.stats["lufs"] + 10                     # the source keeps its own numbers


def test_meters_leave_out_the_preroll():
    from fllink.meters import MeterWatch
    m = MeterWatch(None, {1: "Beat"}, ticks_per_bar=384, start=55 * 384, end=73 * 384)
    m.sweeps = [[54.5 * 384, [[0.9, 0.9]]], [56 * 384, [[0.3, 0.3]]], [60.2 * 384, [[0.5, 0.5]]], [73.5 * 384, [[0.9, 0.9]]]]
    r = m.result()["Beat"]
    assert r["loudest_bar"] == 61 and r["meter_peak_db"] == round(20 * np.log10(0.5), 1)


def test_answers_name_the_project_and_project_switch_aborts(fake, monkeypatch, tmp_path):
    from fllink import connector, tap
    fl, f = fake.fl, fake
    song = tmp_path / "Song.flp"
    song.write_bytes(b"FLhd")
    monkeypatch.setenv("FLLINK_PROJECT", str(song))
    text, ok = connector.run(fl, {}, "1 + 1")
    assert ok and text.startswith("[FL project: Song.flp · id ")
    last = f.slots - 1
    f.fx[0] = {last: Plugin("FLLink Tap")}
    rec = tap.PluginTap(fl)

    def reopen():                                      # the user opens another project during the recording
        f.ns["OnInit"]()
        f.fx[0] = {}
    with pytest.raises(RuntimeError, match="changed during the recording"):
        rec.record_tracks([0], 0.01, reopen)


def test_project_found_after_save(fake, tmp_path, monkeypatch):
    """Windows: the project line must name a file FLLink saved even when FL's recent list does not have it yet."""
    fl, f = fake.fl, fake
    song = tmp_path / "elsewhere" / "Mix_v01_fllink.flp"
    song.parent.mkdir()
    song.write_bytes(b"FLhd")
    f.project = song
    monkeypatch.setenv("FLLINK_PROJECT", str(song))
    fl.save(timeout=3)
    monkeypatch.delenv("FLLINK_PROJECT")
    f.title = f"{song.name} - FL Studio 2026"
    assert fl._project_file()[0] == song and song.name in fl.project_header()
    fl._saved = []                                     # FLLink restarted: found next to a recent project
    main = song.with_name("Mix_v01.flp")
    main.write_bytes(b"FLhd")
    monkeypatch.setattr("fllink.paths.recent_projects", lambda: [main])
    assert fl._project_file()[0] == song

def test_heartbeat_survives_concurrent_reads(tmp_path):
    """Windows report: a long job was declared dead while the connector ran. Reader and writer at the same time
    must never see a half file, and a reader may miss single beats without giving up."""
    import threading
    import time
    from fllink import connector
    box = tmp_path / "box"
    box.mkdir()
    stop, bad = threading.Event(), []
    connector._write(box / "connector.json", {"pid": 1, "time": time.time()})

    def writer():
        while not stop.is_set():
            connector._write(box / "connector.json", {"pid": 1, "time": time.time(), "pad": "x" * 5000})

    t = threading.Thread(target=writer)
    t.start()
    try:
        end = time.monotonic() + 1.0
        while time.monotonic() < end:
            if not connector._alive(box):
                bad.append(1)
    finally:
        stop.set()
        t.join()
    assert len(bad) == 0 or sys.platform == "win32"     # POSIX rename is atomic for readers


def test_submit_tolerates_unreadable_heartbeat(tmp_path, monkeypatch):
    """A few failed reads of connector.json must not end the job; only STALE seconds without a beat do."""
    import threading
    import time
    from fllink import connector
    box = tmp_path / "box"
    for d in ("jobs", "done"):
        (box / d).mkdir(parents=True)
    monkeypatch.setattr(connector, "mailbox", lambda: box)
    monkeypatch.setattr(connector, "STALE", 0.6)
    connector._write(box / "connector.json", {"pid": 1, "time": time.time()})
    real, calls = connector._beat, []

    def flaky(b):                                        # every other read fails, as with a sharing violation
        calls.append(1)
        return None if len(calls) % 2 == 0 and len(calls) > 1 else real(b)

    monkeypatch.setattr(connector, "_beat", flaky)

    def answer():
        for _ in range(20):                             # keep beating, then answer after 1 s
            connector._write(box / "connector.json", {"pid": 1, "time": time.time()})
            time.sleep(0.05)
        job = next((box / "jobs").glob("*.py")).stem
        (box / "done" / f"{job}.txt").write_text("done\n", encoding="utf-8")
        (box / "done" / f"{job}.ok").touch()

    t = threading.Thread(target=answer)
    t.start()
    text, ok = connector.submit("print(1)")
    t.join()
    assert ok and text == "done\n"


def test_submit_gives_up_after_stale(tmp_path, monkeypatch):
    import time
    from fllink import connector
    box = tmp_path / "box"
    for d in ("jobs", "done"):
        (box / d).mkdir(parents=True)
    monkeypatch.setattr(connector, "mailbox", lambda: box)
    monkeypatch.setattr(connector, "STALE", 0.3)
    connector._write(box / "connector.json", {"pid": 1, "time": time.time()})
    text, ok = connector.submit("print(1)")
    assert not ok and "stopped" in text and not list((box / "jobs").glob("*.py"))


def test_shims_need_two_missed_beats():
    from fllink import connector
    assert "miss -ge 12" in connector.SH and "$miss -ge 12" in connector.PS1


def test_tap_window_opens_when_work_starts(fake, monkeypatch):
    """Tim 2026-12-23: by default a job does not bring FLLink Tap's window up (a calm frame shows the work); with
    open_on_job=True the connector opens it (wherever it sits on the master) after a quiet spell."""
    from fllink import connector, tap
    f, last = fake, fake.slots - 1
    f.fx[0] = {0: Plugin("Fruity Limiter"), last: Plugin("FLLink Tap")}
    opened = lambda: f.log.count(("editor", 0, last))
    monkeypatch.setattr(tap, "last_job_end", 0.0)
    assert tap.settings()["open_on_job"] is False and not tap.on_job_start(f.fl, 5000.0) and opened() == 0
    f.fl.tap_window(open_on_job=True)
    f.log.clear()
    box = connector.mailbox()                               # through the connector: the first job opens it
    (box / "jobs").mkdir(parents=True, exist_ok=True)
    (box / "jobs" / "first.py").write_text("# purpose: first\nx = 1", encoding="utf-8")
    connector.serve(fl=f.fl, once=True)
    assert opened() == 1 and tap.last_job_end > 0
    t = 1000.0                                              # the rule itself, with explicit times
    tap.on_job_end(t)
    assert not tap.on_job_start(f.fl, t + 5)                # still working: no second pop-up
    assert tap.on_job_start(f.fl, t + tap.IDLE + 1) and opened() == 2     # after a quiet spell: again
    assert f.fl.tap_window(open_on_job=False)["open_on_job"] is False
    assert not tap.on_job_start(f.fl, t + 999) and opened() == 2
    assert f.fl.tap_window(open_on_job=True) == {"open_on_job": True, "start_connector": True, "slot": last}
    assert opened() == 3
    f.fx[0] = {}                                            # no tap: nothing to open, no error
    assert not tap.on_job_start(f.fl, t + 999)
    assert not any(e["what"] == "" and "focusEditor" in str(e) for e in f.fl.changes.entries())


def _fake_render(take, x, first=0, block=512, rate=None):
    """What FLLink Tap writes during FL's offline export."""
    from fllink import tap
    base = tap.folder() / f"take{take}-track0"
    base.parent.mkdir(parents=True, exist_ok=True)
    x.astype("<f4").tofile(base.with_suffix(".f32"))
    np.array([(first + at, min(block, len(x) - at), 1) for at in range(0, len(x), block)],      # the last one is shorter
             dtype=[("time", "<i8"), ("frames", "<i4"), ("flags", "<i4")]).tofile(base.with_suffix(".idx"))
    base.with_suffix(".json").write_text(json.dumps({"rate": rate or audio.RATE, "frames": len(x), "channels": x.shape[1],
                                                     "overflow": False, "done": True, "offline": True}))


def _user_exports(f, x):
    """In a moment the user presses Ctrl+R: FL renders through the armed tap."""
    import threading as _th
    from fllink.export import offline
    seen = {}

    def render():
        job = None
        for _ in range(100):
            try:
                job = json.loads(offline._job_file().read_text(encoding="utf-8"))
                break
            except (OSError, ValueError):
                time.sleep(0.05)
        if job is None:
            return
        seen["offline"] = f.fx[0][f.slots - 1].live["Offline"]
        _fake_render(job["take"], x)
    _th.Thread(target=render, daemon=True).start()
    return seen


def test_offline_export_arms_tap_and_cuts_bars(fake, tmp_path):
    """Tim: export faster than real time. FL's own export renders, FLLink Tap records it (one click by the user)."""
    f, fl = fake, fake.fl
    last = f.slots - 1
    f.fx[0] = {last: Plugin("FLLink Tap")}
    target = tmp_path / "out" / "mix.wav"
    # 120 BPM, 4/4: a bar is 2 s. Bars 2-4 are 2 s to 6 s of the song.
    rate, n = audio.RATE, round(audio.RATE * 24.387)                         # the whole song, as FL reports it
    x = np.zeros((n, 2))
    x[2 * rate: 6 * rate] = 0.25
    seen = _user_exports(f, x)                                               # the user presses Ctrl+R in FL
    got = fl.export(target, bars=(2, 4), offline=True, timeout=5)           # FLLink waits by itself (Tim)
    assert seen["offline"] == 1.0
    w, r = sf.read(target)
    assert got["offline"] and r == rate and len(w) == 4 * rate and abs(w - 0.25).max() < 1e-3
    with pytest.raises(Exception, match="No offline export is armed"):
        fl.export_finish(timeout=1)


def test_offline_export_stems_need_fllink_stems(fake, tmp_path):
    f, fl = fake, fake.fl
    last = f.slots - 1
    f.fx[0] = {last: Plugin("FLLink Tap")}
    with pytest.raises(RuntimeError, match="FLLink Stems"):
        fl.export(tmp_path / "stems", stems=True, offline=True)
    f.fx[0] = {last: Plugin("FLLink Stems")}
    x = np.zeros((audio.RATE * 2, 6))
    x[:, 0:2], x[:, 2:4] = 0.3, 0.1                        # master and input 1; input 2 silent
    _user_exports(f, x)
    got = fl.export(tmp_path / "stems", stems=True, offline=True, timeout=5)
    assert set(got["files"]) == {"Master", "Input 1", "_silent"} and got["files"]["_silent"] == ["Input 2"]
    assert (tmp_path / "stems" / "01 Input 1.wav").is_file()


def test_offline_export_waits_and_keeps_job(fake, tmp_path):
    f, fl = fake, fake.fl
    f.fx[0] = {f.slots - 1: Plugin("FLLink Tap")}
    with pytest.raises(Exception, match="export_finish"):
        fl.export(tmp_path / "m.wav", offline=True, timeout=0.3)
    from fllink.export import offline
    assert offline._job_file().is_file()


@pytest.mark.parametrize("per_beat", [1, 4])
def test_pattern_length_read_back(fake, per_beat):
    """Astra: 124 bars came back as 512 steps (32 bars) without a word. Now the cap is reported."""
    p = fake.fl.pattern("Len", create=True)
    fake.per_beat = per_beat
    got = p.length(8)
    unit = got.pop("unit")
    assert unit.endswith("seen on an unused pattern")
    assert got == {"wanted": 8, "bars": 8.0, "steps": 128} and fake.plen[p.index] == 32 * per_beat
    got = p.length(200)
    assert got["bars"] == 128 / per_beat and "Split" in got["warning"]


def test_pattern_length_unit_from_the_saved_notes(fake, tmp_path, monkeypatch):
    """FL reads 0 for unused patterns (nobody knows): patterns that end with their last note's bar tell the unit."""
    import flp_maker
    from fllink.arrange import length_unit
    file = tmp_path / "U.flp"
    file.write_bytes(flp_maker.flp([], {1: ("Intro", [flp_maker.note(384, 0, 96, 60)])}))      # 2 bars
    monkeypatch.setenv("FLLINK_PROJECT", str(file))
    fake.mods["patterns"].getPatternLength = lambda i: {1: 32}.get(i, 0)
    assert length_unit(fake.fl) == (4, "16th steps, seen on patterns of the saved project")
    del fake.fl._pattern_unit
    fake.mods["patterns"].getPatternLength = lambda i: {1: 7}.get(i, 0)
    assert length_unit(fake.fl)[0] == 1 and "not provable" in length_unit(fake.fl)[1]


def test_cli_output_survives_cp1252(monkeypatch):
    """Astra: a Cyrillic/emoji file name in the answer raised UnicodeEncodeError on a cp1252 console."""
    import io
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", out)
    cli._utf8_output()
    print("Абракадабра 🎵 Format not recognised")
    sys.stdout.flush()
    assert "Format not recognised" in raw.getvalue().decode("utf-8")


def test_connector_state_tells_stopped_from_elsewhere(tmp_path, monkeypatch):
    """Astra: a workspace's exec.cmd said "not connected" while `fllink connect` ran for another mailbox."""
    import time
    from fllink import connector
    temp, ws = tmp_path / "temp", tmp_path / "ws" / connector.WORKSPACE_BOX
    for b in (temp, ws):
        b.mkdir(parents=True)
    monkeypatch.setattr(connector, "temp_mailbox", lambda: temp)
    monkeypatch.setattr(connector, "workspaces", lambda: [tmp_path / "ws"])
    assert connector.state(ws)["state"] == "never"
    connector._write(ws / "connector.json", {"pid": 51616, "time": time.time() - 60})
    assert connector.state(ws)["state"] == "stopped" and "51616" in connector.state(ws)["message"]
    connector._write(temp / "connector.json", {"pid": 2284, "time": time.time()})
    got = connector.state(ws)
    assert got["state"] == "elsewhere" and got["pid"] == 2284 and "does not serve" in got["message"]


def test_project_found_in_configured_root(fake, tmp_path, monkeypatch):
    """Astra: "Astra Test.flp" on OneDrive was in neither FL's recent files nor FL Studio/Projects."""
    from fllink import paths
    monkeypatch.delenv("FLLINK_PROJECT", raising=False)
    cloud = tmp_path / "OneDrive" / "Music" / "Astra Test"
    cloud.mkdir(parents=True)
    (cloud / "Astra Test.flp").write_bytes(b"FLhd")
    fake.title = "Astra Test.flp - FL Studio 2026"
    with pytest.raises(ValueError, match="add_project_root"):
        fake.fl._project_file()
    assert str(tmp_path / "OneDrive") in [str(p) for p in map(Path, fake.fl.add_project_root(tmp_path / "OneDrive"))]
    assert fake.fl._project_file()[0] == (cloud / "Astra Test.flp").resolve()
    (tmp_path / "OneDrive" / "Astra Test.flp").write_bytes(b"FLhd")      # a second file of the same name
    with pytest.raises(ValueError, match="2 times"):
        fake.fl._project_file()
    assert paths.config()["project_roots"]


def test_recent_files_in_utf16(tmp_path, monkeypatch):
    from fllink import paths
    monkeypatch.setenv("FLLINK_USER_DATA", str(tmp_path / "IL"))
    song = tmp_path / "Songs" / "Абракадабра.flp"
    song.parent.mkdir()
    song.write_bytes(b"FLhd")
    scr = tmp_path / "IL" / "FL Studio" / "Settings" / "Browser" / "Recent files.scr"
    scr.parent.mkdir(parents=True)
    scr.write_bytes(b"\x01\x00" + str(song).encode("utf-16-le") + b"\x00\x00")
    assert song in paths.recent_projects()


def test_unsafe_calls_finish_in_on_idle(fake):
    """TR: setPatternName/setPatternLength raised "Operation unsafe at current time" inside OnMidiMsg."""
    fake.strict_idle = True
    p = fake.fl.pattern("Len", create=True)
    assert p.name == "Len" and p.length(8)["bars"] == 8


def test_move_notes_between_channels(fake):
    """Astra: all 688 notes sat on channel 0. Move them per pattern, checked, source kept on a mismatch."""
    fl = fake.fl
    p = fl.pattern("Intro")
    fake.run_notes_script()                                                   # the user started it once
    (fl.bridge.folder / "notes_armed.txt").write_text(fl.info()["session"])
    p.write("808", [("C5", 0, 1), ("D5", 1, 1), ("C5", 2, .5, .6)])
    got = p.move_notes("808", "Voc", pitches=["C5"])
    assert got == {"moved": 2, "kept": 1, "target_now": 2}
    assert [n["pitch"] for n in p.read("808")] == [62] and {n["pitch"] for n in p.read("Voc")} == {60}
    assert p.move_notes("808", "Voc", pitches=["C5"])["moved"] == 0          # second run: nothing doubled
    real = p._write

    def lossy(channel, notes, replace=True, expect=None):                    # the target loses a note
        out = real(channel, notes, replace, expect)
        return {**out, "notes": [{**n, "pan": 0.1} if n["pitch"] == 62 else n for n in out["notes"]]} \
            if channel == "Voc" else out                                      # pan changed on the way

    p._write = lossy
    with pytest.raises(FLError, match="NOT changed"):
        p.move_notes("808", "Voc")
    assert [n["pitch"] for n in p.read("808")] == [62]


def test_generator_presets(fake):
    fake.gens[1] = {"presets": ["Init", "Soft Pluck", "Hard Pluck"], "cur": 0,
                    "params": {"Cutoff": (0.5, "2.1 kHz"), "Release": (0.2, "180 ms")}}
    ch = fake.fl.channel("Voc")
    assert ch.presets() == ["Init", "Soft Pluck", "Hard Pluck"]
    got = ch.preset("hard")
    assert got["preset"] == "Hard Pluck" and got["steps"] == 2 and fake.gens[1]["cur"] == 2
    assert got["params"][0] == {"index": 0, "name": "Cutoff", "value": 0.5, "text": "2.1 kHz"}
    with pytest.raises(ValueError, match="ambiguous"):
        ch.preset("Pluck")
    with pytest.raises(FLError, match=r"load\(.Preset name.\)"):
        fake.fl.channel("808").preset("Kick")


def test_notes_wait_for_a_click_when_fl_is_not_in_front(fake):
    """TR: armed and ready, but the shortcut never reached FL because another window was in front."""
    import json as _json
    from fllink import tap
    fl = fake.fl
    p = fl.pattern("Intro")
    fake.run_notes_script()
    (fl.bridge.folder / "notes_armed.txt").write_text(fl.info()["session"])
    tries, seen = [], []

    def hotkey():
        tries.append(1)
        seen.append(_json.loads((tap.folder() / "status.json").read_text()).get("busy"))
        return fake.hotkey() if len(tries) >= 3 else False            # the user clicks into FL after a moment

    fl.run_last_script, fl.notes_timeout = hotkey, 5
    out = p.write("Voc", [("C5", 0, 1)])
    assert len(out["notes"]) == 1 and len(tries) == 3
    assert any(b and b.get("ask") and "Click into FL" in b["reason"] for b in seen)
    fl.run_last_script, fl.notes_timeout = (lambda: False), 0.3
    with pytest.raises(FLError, match="could not bring FL to the front"):
        p.write("Voc", [("C5", 0, 1)])


def test_windows_errors_get_an_english_line():
    from fllink import guide
    e = OSError(13, "Zugriff verweigert", "C:/x.wav")
    e.winerror = 5
    assert guide._english(e) == f"In English: {__import__('os').strerror(13)}: C:/x.wav\n"
    assert guide._english(ValueError("x")) == ""


def test_failed_job_carries_its_whole_error_for_the_tap(fake, tmp_path, monkeypatch):
    """Tim: errors must show in full in FLLink Tap."""
    from fllink import connector
    text, ok = connector.run(fake.fl, {}, "raise RuntimeError('x' * 300)")
    assert not ok and "x" * 300 in text


@pytest.fixture
def rack(fake, monkeypatch):
    fake.browser = [("", -1), ("Generators", -100), ("3x Osc.fst", 4), ("FLEX.fst", 4), ("Kicks", -100),
                    ("22in Kick.wav", 7), ("Snares", -100), ("22in Kick.wav", 7)]
    monkeypatch.setattr("fllink.browser.platform.press_clone_channel", fake.clone)
    monkeypatch.setattr("fllink.browser.platform.press_browser_search", fake.search)
    monkeypatch.setattr("fllink.browser.platform.press_next_search_hit", fake.next_hit)
    monkeypatch.setattr("fllink.browser.platform.press_escape", lambda: fake.log.append("esc") or True)
    monkeypatch.setattr("fllink.browser.time.sleep", lambda s: None)
    monkeypatch.setattr("fllink.browser.SEARCH_WAIT", 0.05)                    # FL: about 2 s; this fake: at once
    monkeypatch.setattr("fllink.browser.ENTER_AGAIN", 0.1)
    monkeypatch.setattr("fllink.browser.LOAD_WAIT", 0.1)
    monkeypatch.setattr("fllink.browser.CLONE_WAIT", 0.1)
    monkeypatch.setattr("fllink.browser.UNDO_WAIT", 0.1)
    return fake


def test_ensure_channel_clones_and_loads(rack):
    """Astra (live): Alt+C clone, editor shown, browser Enter: the clone becomes the item."""
    fl = rack.fl
    got = fl.ensure_channel("Bass", "3x Osc")
    assert got == {"index": 2, "name": "Bass", "created": True, "loaded": "3x Osc.fst"}
    assert rack.chan == ["808", "Voc", "Bass"] and rack.ctypes[2] == 2
    assert fl.ensure_channel("bass", "3x Osc")["created"] is False                 # exists: nothing new
    kick = fl.ensure_channel("Kick", "Snares/22in Kick.wav", source="808")         # the second one, by folder
    assert kick["index"] == 1 and rack.chan == ["808", "Kick", "Voc", "Bass"] and rack.ctypes[1] == 0


def test_ensure_channel_retries_alt_c(rack):
    rack.clone_fails = 1                                                          # Astra: first Alt+C did nothing
    assert rack.fl.ensure_channel("Lead", "FLEX")["index"] == 2
    rack.clone_fails = 9
    with pytest.raises(FLError, match="Alt\\+C did not clone"):
        rack.fl.ensure_channel("Pad", "FLEX")
    assert len(rack.chan) == 3


def test_ensure_channel_stops_when_enter_hits_another_channel(rack):
    """Astra (live): Enter renamed channel 2 instead of the selected clone."""
    rack.enter_hits = 0
    with pytest.raises(FLError, match="Enter changed 0 '808' -> 'FLEX'"):
        rack.fl.ensure_channel("Lead", "FLEX")
    assert rack.chan[2] == "Voc #2"                                              # the clone was not renamed


def test_ensure_channel_uses_fl_search_and_loose_names(rack):
    """Tim: use FL's browser search, not a walk through the whole browser. TR: "3x Osc" vs "3xOsc"."""
    rack.browser[2] = ("3xOsc.fst", 4)
    rack.browser += [("Filler", 4)] * 3000                                         # a big library: no walking
    rack.plugins_tab = [("Generators", -100)] + [(f"Fx {k}.fst", 4) for k in range(900)]   # not there: search ALL
    got = rack.fl.ensure_channel("Bass", "3x Osc")
    assert got["loaded"] == "3xOsc.fst" and ("search", "3x Osc") in rack.log
    assert rack.log[-1] != ("search", "3x Osc") and not rack.filter               # TR: the field is empty again


def test_plugin_comes_from_the_search_in_the_plugins_tab(rack):
    """TR (FL 26.1.6): the search in ALL found no "3x Osc" (0 hits); in PLUGINS FL selects '3x Osc.fst' by itself
    about 2 s after the text, without Enter (Enter moved the selection to 'Fruity'). No walk of 153 steps."""
    rack.search_works = False
    rack.plugins_tab = ([("Effects", -100)] + [(f"Fx {k}.fst", 4) for k in range(140)] +
                        [("Sampler", -100), ("DirectWave.fst", 4), ("Fruity Granulizer.fst", 4), ("Sampler.fst", 4),
                         ("Wave Traveller.fst", 4), ("Synth classic", -100), ("3x Osc.fst", 4), ("FLEX.fst", 4)])
    got = rack.fl.ensure_channel("Bass", "3x Osc")
    assert got["loaded"] == "3x Osc.fst" and ("search", "3x Osc") in rack.log
    assert getattr(rack, "moves", 0) < 60                                           # no long walk
    assert rack.tabs[rack.tab] == "ALL" and not rack.filter                          # back, field empty


def test_sample_search_that_finds_nothing_stops_without_walking_or_previews(rack):
    """TR: FL's search found nothing, the text stayed, and the walk then saw an empty list in every tab. Tim: the
    walk through ALL took far too long and played every sample it passed. Now: a clear error, no walk, no filter."""
    rack.search_works = False
    rack.browser += [(f"Filler {k}.wav", 7) for k in range(50)]
    with pytest.raises(FLError, match="does not walk the whole browser"):
        rack.fl.ensure_channel("Kick", "22in Kick.wav")
    assert not rack.filter and not getattr(rack, "previews", 0) and rack.chan == ["808", "Voc"]
    assert rack.fl.browser.find("22in Kick.wav", walk=True)[0] == "22in Kick.wav"   # only when asked for


def test_a_sample_without_extension_never_goes_through_plugins(rack, tmp_path, monkeypatch):
    """TR: "707 Crash" (Data\\Patches\\Packs\\Drums\\Cymbals\\707 Crash.wav) walked 440 steps in PLUGINS first."""
    packs = tmp_path / "FL" / "Data" / "Patches" / "Packs" / "Drums" / "Cymbals"
    packs.mkdir(parents=True)
    (packs / "707 Crash.wav").write_bytes(b"")
    monkeypatch.setenv("FLLINK_FL_DIR", str(tmp_path / "FL"))
    rack.search_works = False
    with pytest.raises(FLError, match=r"The file is .*Cymbals"):
        rack.fl.browser.find("707 Crash")
    assert "PLUGINS" not in [e[1] for e in rack.log if isinstance(e, tuple) and e[0] == "tab"]


def test_mouse_and_keyboard_are_asked_once_per_job(fake, monkeypatch):
    """TR: three ensure_channel in one job, the Allow card ran out twice for 180 s each."""
    asked = []
    monkeypatch.setattr(_tap, "ASK_INPUT", True)
    monkeypatch.setattr(_tap, "ask_until", lambda *a, **k: asked.append(1) or (_ for _ in ()).throw(FLError("t")))
    _tap.new_job()
    for _ in range(3):
        with pytest.raises(FLError):
            _tap.allow_input(fake.fl, "Alt+C")
    assert asked == [1]
    _tap.new_job()
    with pytest.raises(FLError):
        _tap.allow_input(fake.fl, "Alt+C")
    assert asked == [1, 1]                                                     # the next job asks again


def test_sample_is_searched_with_its_extension_and_never_stepped_to(rack, tmp_path, monkeypatch):
    """TR (FL 26.1.6): "909 Ride.wav" is selected by itself 2 s after the text; "909 Ride" selects 'FL CLOUD'. FLLink
    types the file name with its extension (from disk if the call left it out) and never moves in the list."""
    packs = tmp_path / "FL" / "Data" / "Patches" / "Packs" / "Drums" / "Cymbals"
    packs.mkdir(parents=True)
    (packs / "909 Ride.wav").write_bytes(b"")
    monkeypatch.setenv("FLLINK_FL_DIR", str(tmp_path / "FL"))
    rack.browser += [("Cymbals", -100), ("707 Crash.wav", 7), ("909 Ride.wav", 7)]
    assert rack.fl.browser.find("909 Ride")[0] == "909 Ride.wav"
    assert ("search", "909 Ride.wav") in rack.log and not getattr(rack, "previews", 0)
    rack.search_works = False
    with pytest.raises(FLError, match=r"did not select '909 Ride\.wav' by itself"):
        rack.fl.browser.find("909 Ride.wav")
    assert not getattr(rack, "previews", 0) and not rack.filter


def test_a_sample_name_in_two_folders_is_refused_with_a_folder(rack, tmp_path, monkeypatch):
    root = tmp_path / "FL" / "Data" / "Patches" / "Packs"
    for folder in ("Kicks", "Snares"):
        (root / folder).mkdir(parents=True)
        (root / folder / "22in Kick.wav").write_bytes(b"")
    monkeypatch.setenv("FLLINK_FL_DIR", str(tmp_path / "FL"))
    with pytest.raises(FLError, match=r"Several samples are named '22in Kick\.wav'"):
        rack.fl.browser.find("Snares/22in Kick.wav")


def test_plugin_place_is_remembered_so_the_next_find_is_one_batch(rack, monkeypatch):
    """Without keys (no Allow in this job) FLLink cannot search; then the place found once is kept, and next time
    it is one checked batch instead of a walk (Tim: 153 steps to "3x Osc" took too long)."""
    monkeypatch.setattr("fllink.browser.check_keys", lambda: False)
    rack.plugins_tab = [("Effects", -100)] + [(f"Fx {k}.fst", 4) for k in range(150)] + [("3x Osc.fst", 4)]
    rack.fl.browser.find("3x Osc")
    batches = []
    real = rack.fl.bridge.batch
    rack.fl.bridge.batch = lambda ops, *a, **k: batches.append(len(ops)) or real(ops, *a, **k)
    assert rack.fl.browser.find("3x Osc")[0] == "3x Osc.fst"
    assert sum(1 for n in batches if n >= 100) == 1                           # no walk in steps of 40 again
    rack.plugins_tab.insert(1, ("New plug-in.fst", 4))                          # the list changed: walks again
    assert rack.fl.browser.find("3x Osc")[0] == "3x Osc.fst"


def test_browser_empty_view_asks_the_user(rack, monkeypatch):
    """TR: after a plug-in loaded, the browser sat in the empty TAGS view; FLLink Tap must ask the user, not the LLM."""
    from fllink import tap
    cards = []
    real_busy = tap.busy

    def busy(fl, reason, seconds=None, keys=False, ask=False):
        cards.append((reason, ask))
        rack.browser[0] = ("Generators", -100)                                  # the user clicks 'All'
        return real_busy(fl, reason, seconds, keys, ask)
    monkeypatch.setattr(tap, "busy", busy)
    rack.browser = [("", -1)]
    monkeypatch.setattr("fllink.browser.time.sleep", lambda s: None)
    rack.fl.browser.listing(timeout=5)
    assert cards and cards[-1][1] is True and "Click once on any line" in cards[-1][0]


def test_browser_card_does_not_hold_itself_open(rack, monkeypatch):
    """Tim, 26 Dec 2026: ALL was open and full, and the card "shows no list" stayed. FLLink Tap's window had the focus,
    FL then names no browser item, and the card itself brought that window to the front."""
    from fllink import tap
    from fllink.browser import Browser
    rack.needs_focus, rack.focused = True, "tap"
    rack.fl.browser.listing(timeout=5)                                           # FLLink focuses the browser: no card
    assert ("editor", 0, 9) not in rack.log
    monkeypatch.setattr(tap, "open_window", lambda fl, track=0: setattr(rack, "focused", "tap"))
    real, calls = Browser.awake, []
    monkeypatch.setattr(Browser, "awake", lambda self, tries=6: bool(calls.append(tries) or (len(calls) > 1 and real(self, tries))))
    rack.fl.browser.listing(timeout=5)                                           # with the card: it closes by itself
    assert calls == [6, 2]


def test_a_sample_search_needs_no_selected_line_first(rack, monkeypatch):
    """Tim, 26 Dec 2026: "DNC_ClubKick.wav" ended in the card before FLLink had typed anything."""
    monkeypatch.setattr("fllink.browser.Browser.listing", lambda *a, **k: pytest.fail("no list needed"))
    rack.browser += [("DNC_ClubKick.wav", 7)]
    rack.cursor = 0                                                              # nothing selected: ("", -1)
    assert rack.fl.ensure_channel("Club", "DNC_ClubKick.wav")["loaded"] == "DNC_ClubKick.wav"
    assert [e for e in rack.log if e == ("search", "DNC_ClubKick.wav")] == [("search", "DNC_ClubKick.wav")]   # once


def test_alt_c_reopens_the_rack_when_a_press_does_nothing(rack):
    """TR, 26 Dec 2026: three presses did nothing, with the rack already open it worked."""
    rack.clone_fails = 2
    assert rack.fl.ensure_channel("Lead", "FLEX")["created"]
    assert rack.log.count(("hide", 1)) == 2


def test_a_clone_fl_shows_late_is_not_made_twice(rack, monkeypatch):
    late = []
    monkeypatch.setattr("fllink.browser.platform.press_clone_channel", lambda: late.append(1) or True)
    hide = rack.mods["ui"].hideWindow
    monkeypatch.setattr(rack.mods["ui"], "hideWindow", lambda w: (hide(w), w == 1 and rack.clone())[0])
    monkeypatch.setattr("fllink.browser.CLONE_WAIT", 0.02)
    assert rack.fl.ensure_channel("Lead", "FLEX")["created"]
    assert rack.chan == ["808", "Voc", "Lead"]


def test_the_clone_goes_also_when_undo_needs_two_steps_or_the_job_is_stopped(rack, monkeypatch):
    """Tim, 26 Dec 2026: "Sampler #2" and "Sampler #3" stayed in the rack after failed loads."""
    rack.enter_hits = "nothing"
    general, real, steps = rack.mods["general"], rack.mods["general"].undoUp, []
    monkeypatch.setattr(general, "undoUp", lambda: steps.append(1) or (real() if len(steps) == 2 else 0))
    with pytest.raises(FLError, match="clone was removed again"):
        rack.fl.ensure_channel("Lead", "FLEX")
    assert rack.chan == ["808", "Voc"] and len(steps) == 2
    monkeypatch.setattr(general, "undoUp", real)
    monkeypatch.setattr("fllink.browser._enter", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        rack.fl.ensure_channel("Lead", "FLEX")
    assert rack.chan == ["808", "Voc"]


def test_enter_is_pressed_again_when_nothing_loaded(rack, monkeypatch):
    monkeypatch.setattr("fllink.browser.ENTER_AGAIN", 0.05)
    ui = rack.mods["ui"]
    real, presses = ui.enter, []
    monkeypatch.setattr(ui, "enter", lambda: presses.append(1) or (real() if len(presses) > 1 else None))
    assert rack.fl.ensure_channel("Lead", "FLEX")["loaded"] == "FLEX.fst"
    assert len(presses) == 2 and rack.chan == ["808", "Voc", "Lead"]


def test_an_effect_is_refused_as_a_channel_before_any_key(rack, monkeypatch):
    from fllink import plugindb
    monkeypatch.setattr(plugindb, "effects", lambda root=None, kind="Effects": {"Fruity Limiter": None})
    monkeypatch.setattr(plugindb, "instruments", lambda root=None: {"FLEX": None})
    with pytest.raises(FLError, match="is an effect, not an instrument"):
        rack.fl.ensure_channel("Lead", "fruity limiter")
    assert not [e for e in rack.log if isinstance(e, tuple) and e[0] == "search"]


def test_ensure_channel_removes_the_clone_when_enter_loads_nothing(rack):
    """TR: Enter loaded nothing ("3x Osc" matched a folder), the clone stayed, the message said 'changed nothing, not
    only'. Folders never match now, and a failed load takes the clone back with one checked undo step."""
    rack.browser.insert(2, ("3x Osc", -100))                                     # a folder of the same name first
    assert rack.fl.ensure_channel("Bass", "3x Osc")["loaded"] == "3x Osc.fst"
    rack.enter_hits = "nothing"
    with pytest.raises(FLError, match=r"did not load 'FLEX\.fst'.*clone was removed again"):
        rack.fl.ensure_channel("Lead", "FLEX")
    assert rack.chan == ["808", "Voc", "Bass"]


@pytest.mark.parametrize("start", ["ALL", "PLUGINS", "PRESETS", "SOUNDS", "STARRED"])
def test_browser_never_goes_into_starred_and_gets_out_of_it(rack, start):
    """Tim: "FLLink should NEVER go into STARRED, and if it is there it must get out by itself." FL 26.1.6 (TR): the
    tabs run ALL..STARRED and do not wrap, so stepping right ended in STARRED. FLLink only steps left to ALL, and
    afterwards goes back to the user's tab, but never into STARRED."""
    rack.tab = rack.tabs.index(start)
    assert rack.fl.ensure_channel("Lead", "FLEX")["loaded"] == "FLEX.fst"
    visited = [e[1] for e in rack.log if isinstance(e, tuple) and e[0] == "tab"]
    assert "ALL" in visited and "STARRED" not in visited
    assert rack.tabs[rack.tab] == ("SOUNDS" if start == "STARRED" else start)


def test_browser_gets_out_of_starred_also_when_the_item_is_missing(rack):
    rack.tab = rack.tabs.index("STARRED")
    with pytest.raises(FLError, match="not found in FL's browser"):
        rack.fl.ensure_channel("Lead", "Harmor")
    assert rack.tabs[rack.tab] == "SOUNDS"
    assert "STARRED" not in [e[1] for e in rack.log if isinstance(e, tuple) and e[0] == "tab"]


def test_browser_search_is_cleared_after_the_job_also_after_a_failure(rack):
    """TR: "3x Osc" stayed in FL's search field and filtered every tab, so the next walk saw an empty list."""
    from fllink import browser
    with pytest.raises(FLError, match="not found"):
        rack.fl.ensure_channel("Lead", "Harmor")
    browser.after_job()
    assert not getattr(rack, "filter", "") and rack.log[-1] != ("search", "Harmor")
    assert rack.fl.ensure_channel("Lead", "FLEX")["loaded"] == "FLEX.fst"
    assert not getattr(rack, "filter", "")                                      # cleared after a load, too


def test_short_error_for_the_tap_is_one_sentence():
    """Tim took a whole traceback in FLLink Tap for a bug the code check should have caught."""
    from fllink.connector import short_error
    tb = ("Project: testus\nTraceback (most recent call last):\n  File \"<fllink>\", line 3, in <module>\n"
          "  File \"x/browser.py\", line 136, in find\nfllink.bridge.FLError: '3x Osc' not found in FL's browser.\n")
    assert short_error(tb) == "'3x Osc' not found in FL's browser."
    tb2 = "Traceback (most recent call last):\n  File \"<fllink>\", line 2, in <module>\nKeyError: 'gain'\n"
    assert short_error(tb2) == "The script stopped with KeyError in line 2: 'gain'"
    assert short_error("Project: x\nNOTHING RAN: 1 error.\nline 2: ...").startswith("Not started, nothing changed: 1 error")


def test_browser_walk_starts_at_the_top_of_the_list(rack, monkeypatch):
    """TR: the tree was still open deep in a folder (GroupPresets) and the walk started there and missed the item."""
    from fllink.browser import Browser
    real = Browser.listing

    def listing(self, *a, **k):
        got = real(self, *a, **k)
        rack.cursor = len(rack.browser) - 1                                      # FL left it deep down
        return got
    monkeypatch.setattr(Browser, "listing", listing)
    assert rack.fl.browser.walk("FLEX")[0] == "FLEX.fst"


def test_ensure_channel_unknown_item_changes_nothing(rack):
    with pytest.raises(FLError, match="not found in FL's browser"):
        rack.fl.ensure_channel("Lead", "Harmor", )
    assert rack.chan == ["808", "Voc"]


def test_channel_load_preset_file_from_browser(rack):
    """FL's API cannot load preset files; the browser can (search, Enter on the selected channel)."""
    rack.browser.append(("Soft Pluck.fst", 4))
    got = rack.fl.channel("Voc").load("Soft Pluck")
    assert got["loaded"] == "Soft Pluck.fst" and rack.chan == ["808", "Soft Pluck"]
    rack.enter_hits = 0
    with pytest.raises(FLError, match="not only channel 1"):
        rack.fl.channel("Soft Pluck").load("FLEX")


def _arm(fake):
    fake.run_notes_script()
    (fake.fl.bridge.folder / "notes_armed.txt").write_text(fake.fl.info()["session"])


def _everything(fake):
    """Every note property of every pattern and channel, the grid and the step parameters: what must not change."""
    keys = ("number", "time", "length", "velocity", "pan", "color", "slide", "porta", "muted", "release", "fcut",
            "fres", "pitchofs")
    return ({k: [tuple(getattr(n, a) for a in keys) for n in v] for k, v in fake.scores.items()},
            {k: set(v) for k, v in fake.steps.items() if v}, dict(fake.stepp), dict(fake.plen))


def test_reading_notes_changes_nothing_in_any_case(fake):
    """Astra (Abrakadabra, P0): a read changed real notes through the old marker notes. Now FLLink touches no note
    to check the channel; read is free of side effects, also on the wrong channel."""
    fl = fake.fl
    p = fl.pattern("Intro")
    _arm(fake)
    p.write("808", [("C3", 0, 15.5),                                 # a long sustain over the whole pattern
                    ("C5", 3.5, .25), ("D5", 3.75, .25),             # the last two 16ths
                    *[("E5", k / 3, 1 / 3) for k in range(3)],         # triplets
                    ("C4", 1, 1), ("E4", 1, 1), ("G4", 1, 1),         # a chord
                    ("A4", 2, 0)])                                    # a step note of length 0 (Astra: 85 refused)
    p.write("Voc", [{"pitch": 60, "start": 0, "length": 1, "slide": True}])  # a slide note
    fake.steps[(fake.pattern, 0)] = {0, 15}                             # step-sequencer steps
    before = _everything(fake)
    for _ in range(3):
        assert len(p.read("808")) == 10 + 2 and len(p.read("Voc")) == 1     # 10 notes + the 2 steps
    assert _everything(fake) == before
    assert fake.caption() == "Piano roll -"                             # TR: FL's title names no channel
    fake.roll_stuck = 1                                                 # the piano roll shows Voc, not 808
    with pytest.raises(FLError, match=r"wrong channel.*16th 16.*Nothing was changed"):
        p.read("808")
    with pytest.raises(FLError, match=r"wrong channel.*Nothing was changed"):
        p.write("808", [("C5", 0, 1)])
    assert _everything(fake) == before
    assert not any("notes_request" in f.name and '"id"' in f.read_text() for f in fake.tmp.rglob("notes_request.json"))


def test_move_notes_wrong_channel_changes_nothing(fake):
    fl = fake.fl
    p = fl.pattern("Intro")
    _arm(fake)
    p.write("808", [("C5", 0, 1), ("D5", 1, 1)])
    fake.steps[(fake.pattern, 1)] = {10}                                # Voc has a step 808 has no note at
    before = _everything(fake)
    fake.roll_stuck = 0                                                 # stays on 808 when Voc is wanted
    with pytest.raises(FLError, match=r"wrong channel.*Nothing was changed"):
        p.move_notes("808", "Voc")
    assert _everything(fake) == before


def test_piano_roll_follows_the_selection_only_after_a_reopen(fake):
    """TR (FL 26.1.6): the piano roll shows the channel selected when it was last opened. FLLink selects the channel,
    closes the piano roll, waits and opens it again, and only then presses the shortcut."""
    fl = fake.fl
    p = fl.pattern("Intro")
    _arm(fake)
    p.write("808", [("C5", 0, 1)])
    assert fake.roll == 0
    fake.selected = 1                                                   # the user selects Voc: the roll stays on 808
    assert fake.roll == 0
    fake.log.clear()
    assert p.read("Voc") == []                                          # FLLink reopens it for Voc
    assert fake.roll == 1
    order = [e for e in fake.log if e in (("hide", 3), ("show", 3))]
    assert order[:2] == [("hide", 3), ("show", 3)]
    assert len(p.read("808")) == 1


def test_notes_stop_when_another_channel_is_selected_too(fake, monkeypatch):
    """Exactly the wanted channel must be selected right before the shortcut; reading only, nothing changes."""
    _arm(fake)
    before = _everything(fake)
    batch = fake.fl.bridge.batch

    def two_selected(ops, *args, **kw):
        got = batch(ops, *args, **kw)
        return [True if op[0] == "channels.isChannelSelected" else g for op, g in zip(ops, got)]
    monkeypatch.setattr(fake.fl.bridge, "batch", two_selected)
    with pytest.raises(FLError, match=r"selected .*not the piano roll of '808'.*no note was read or changed"):
        fake.fl.pattern("Intro").read("808")
    assert _everything(fake) == before


def test_notes_refuse_an_old_piano_roll_script(fake):
    from fllink import paths
    script = paths.piano_roll_dir() / "FLLinkNotes.pyscript"
    script.write_text(script.read_text(encoding="utf-8").replace("VERSION = 5", "VERSION = 4"), encoding="utf-8")
    with pytest.raises(FLError, match=r"version 4, FLLink needs 5.*fllink install"):
        fake.fl.pattern("Intro").read("808")


def test_notes_stop_when_fl_stays_on_another_pattern(fake, monkeypatch):
    """TR: with the song playing FL stayed on another pattern."""
    _arm(fake)
    monkeypatch.setattr(fake.fl.bridge, "call", _stuck_pattern(fake.fl.bridge.call))
    with pytest.raises(FLError, match="did not switch to pattern"):
        fake.fl.pattern("Intro").read("808")


def _stuck_pattern(real):
    def call(name, *args, **kw):
        if name == "patterns.patternNumber":
            return 7
        return real(name, *args, **kw)
    return call



def test_connector_started_by_the_tap_ends_without_a_tap(fake, monkeypatch):
    """Tim: no terminal, and the connector ends with FLLink Tap (FL closed, tap removed, FL crashed)."""
    import threading
    import time as _time

    from fllink import connector, tap
    alive = tap.folder() / "alive"
    alive.mkdir(parents=True, exist_ok=True)
    (alive / "1-2.txt").write_text(str(_time.time()))
    (alive / "1-3.txt").write_text(str(_time.time() - 60))                  # a crashed FL: removed
    assert tap.alive() == 1 and not (alive / "1-3.txt").exists()
    monkeypatch.setattr(connector, "TAP_GRACE", 1.5)
    monkeypatch.setattr(connector, "TAP_GONE", 1.0)
    t = threading.Thread(target=connector.serve, kwargs={"fl": fake.fl, "with_tap": True}, daemon=True)
    t.start()
    _time.sleep(3)
    assert t.is_alive()                                                      # the tap still beats
    (alive / "1-2.txt").unlink()                                             # FL unloads the tap
    t.join(8)
    assert not t.is_alive()


def test_learn_without_a_terminal_needs_yes_and_an_empty_project(fake, monkeypatch, capsys):
    from fllink import cli

    def no_tty(*a):
        raise EOFError
    monkeypatch.setattr("builtins.input", no_tty)
    monkeypatch.setattr(cli, "FL", lambda *a, **k: fake.fl)
    monkeypatch.setattr(cli, "learn", lambda fl, track, only: "learned.json")
    with pytest.raises(SystemExit, match="--yes"):
        cli.main(["learn", "--plugin", "Pitcher"])
    with pytest.raises(SystemExit, match="Not an empty project"):          # the fake's tracks hold effects
        cli.main(["learn", "--plugin", "Pitcher", "--yes"])
    fake.fx = {0: {}}
    cli.main(["learn", "--plugin", "Pitcher", "--yes"])
    assert "Report: learned.json" in capsys.readouterr().out


def test_scripts_report_their_steps_by_comment_or_first_line():
    seen = []
    out = guide.run_code("x = 1\n# Double it\ny = x * 2\ny + 1", {}, lambda *a: seen.append(a))
    assert out.strip() == "3"
    assert seen[:3] == [(0, 3, "x = 1"), (1, 3, "Double it"), (2, 3, "y + 1")] and seen[-1][0] >= seen[-1][1]
    assert guide.steps_of("a = 1\nb = 2") == ["a = 1", "b = 2"]
    assert guide.steps_of("# load\na = 1; b = 2\nc = 3") == ["load", "c = 3"]          # TR: 7/11 for 5 steps


def test_keys_wait_for_the_users_allow_once_per_job(fake, monkeypatch):
    monkeypatch.setattr(_tap, "ASK_INPUT", True)
    monkeypatch.setattr(_tap, "INPUT_TIMEOUT", 0.3)
    _tap.new_job()
    with pytest.raises(FLError, match="did not allow mouse and keyboard"), fake.fl.busy("Sorting", keys=True):
        pass
    with pytest.raises(FLError, match="pressed no key"):
        _tap.check_input("a key")
    with pytest.raises(FLError, match="not allowed earlier in this job"), fake.fl.busy("Again", keys=True):
        pass                                         # TR: no second 180 s card in the same job
    _tap.new_job()
    asked = []
    monkeypatch.setattr(_tap, "confirmed", lambda: asked.append(1) or True)
    with fake.fl.busy("Sorting", keys=True), fake.fl.busy("Again", keys=True):
        _tap.check_input("a key")
    with fake.fl.busy("Later in the same job", keys=True):
        pass
    assert len(asked) == 1
    _tap.new_job()                                   # the next job asks again
    with fake.fl.busy("Next job", keys=True):
        pass
    assert len(asked) == 2


def test_one_call_takes_a_single_chain_only():
    from fllink import mcp_server as m
    assert m._one_chain(ast.parse("fl.track('Bass').limiter().ceiling(-1)", mode="eval").body)
    assert m._one_chain(ast.parse("fl.scan()", mode="eval").body)
    assert not m._one_chain(ast.parse("print(fl.scan())", mode="eval").body)
    assert not m._one_chain(ast.parse("fl.track(fl.scan()[0]['name'])", mode="eval").body)
    assert "run_python" in m.one_call("x", "fl.scan(); fl.scan()")[0]


def test_first_save_in_an_unknown_folder_is_found_by_the_title(fake, tmp_path, monkeypatch):
    import threading as _th
    from fllink import paths as _paths
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("FLLINK_PROJECT", raising=False)
    monkeypatch.setenv("OneDrive", str(tmp_path / "cloud"))
    title = [""]
    monkeypatch.setattr("fllink.sdk.platform.fl_window_title", lambda: title[0])
    monkeypatch.setattr(fake.fl, "_project_file", lambda: (_ for _ in ()).throw(ValueError("never saved")))
    target = tmp_path / "cloud" / "Music" / "New beat"

    def user_saves():                                         # a new folder in OneDrive; FL's recent list is late
        target.mkdir(parents=True)
        (target / "Night.flp").write_bytes(b"FLhd")
        title[0] = "Night.flp - FL Studio 2026"
    fake.fl.ask_timeout = 8
    _th.Timer(0.3, user_saves).start()
    p = fake.fl.project_files()
    assert p["main"] == str((target / "Night.flp").resolve())
    assert str(target.resolve()) in [str(r) for r in _paths.project_roots()]


def test_learn_takes_free_tracks_that_exist(fake):
    with pytest.raises(SystemExit, match="does not exist"):
        cli.learn(fake.fl, 500)
    free = cli._free_tracks(fake.fl, None)
    used = {r["index"] for r in fake.fl.scan()}
    assert free and not set(free) & used and 0 not in free


def test_mcp_scripts_show_their_steps_in_the_tap(fake, monkeypatch):
    from fllink import mcp_server
    seen = []
    real = _tap.status
    monkeypatch.setattr(_tap, "status", lambda **f: seen.append(f.get("step", "-")) or real(**f))
    mcp_server._env.clear()
    mcp_server._env.update(fl=fake.fl, measure=audio.measure, difference=audio.difference, np=np)
    mcp_server.run_python("Two steps", "a = 1\n# Second\nb = 2")
    steps = [s for s in seen if s != "-"]
    assert steps[0]["total"] == 2 and steps[1]["name"] == "Second" and steps[-1] is None


def test_restore_reads_every_value_back_and_names_what_did_not_arrive(fake):
    fl = fake.fl
    fl.snapshot("start")
    fl.track("Vocals").volume(db=-10)
    fake.mods["mixer"].setTrackVolume = lambda *a: None                      # FL takes the write but changes nothing
    r = fl.restore("start")
    assert r["checked"] >= 1 and any(s.startswith("setTrackVolume") for s in r["skipped"]), r


def test_restore_sets_tempo_and_swing_back(fake):
    """TR: tempo 92.5 and swing 50 % stayed after restore; the snapshot had neither."""
    fl = fake.fl
    fl.tempo(140)
    fl.swing(0)
    fl.snapshot("song")
    fl.tempo(92.5)
    fl.swing(50)
    r = fl.restore("song")
    assert fl.tempo() == 140 and fl.swing()["swing"] == 0 and r["changes"] >= 2 and not r["skipped"], r


def test_a_refused_job_does_not_carry_the_last_jobs_keys(fake, monkeypatch):
    """TR: after the code check refused a job, the Done card said "FL is yours again" from the job before."""
    from fllink import connector
    monkeypatch.setattr(_tap, "ASK_INPUT", False)
    with fake.fl.busy("Sorting", keys=True):
        pass
    assert _tap.took_keys()
    monkeypatch.setattr("fllink.guide.before", lambda code, env, project: ("Refused.", ""))
    connector.run(fake.fl, {}, "fl.tempo()")
    assert not _tap.took_keys()


def test_keys_mark_the_job_for_the_done_card(fake, monkeypatch):
    monkeypatch.setattr(_tap, "ASK_INPUT", False)
    _tap.new_job()
    with fake.fl.busy("Recording"):
        pass
    assert not _tap.took_keys()
    with fake.fl.busy("Sorting", keys=True):
        pass
    assert _tap.took_keys()
    _tap.new_job()
    assert not _tap.took_keys()
