"""The arrangement, read only, from the saved project file: placements, the "@ bar" check, why a channel is silent."""
import flp_maker
import pytest
from test_fllink import fake  # noqa: F401 - the fixture
from fllink.bridge import FLError

BAR = 4 * 96                                                   # ticks per bar at PPQ 96, 4/4


@pytest.fixture
def song(fake, tmp_path, monkeypatch):  # noqa: F811 - pytest fixture
    kick = [flp_maker.note(0, 0, 96, 60), flp_maker.note(BAR, 0, 96, 60)]
    vocal = [flp_maker.note(0, 1, 96, 64, muted=True)]
    patterns = {1: ("Drums Verse @ 1, 9", kick), 2: ("Hook @ 5", vocal), 3: ("Fill", kick)}
    clips = [(0, 1, 2 * BAR, 1), (16 * BAR, 1, 2 * BAR, 1), (4 * BAR, 2, 4 * BAR, 2), (5 * BAR, 3, BAR, 2)]
    file = tmp_path / "Song.flp"
    marks = [(8 * BAR, "Chorus", None), (24 * BAR, "Bridge", (3, 4))]
    file.write_bytes(flp_maker.flp(clips, patterns, markers=marks))
    monkeypatch.setenv("FLLINK_PROJECT", str(file))
    return fake


def test_arrangement_reads_the_saved_file(song):
    before = song.log[:]
    a = song.fl.arrangement()
    assert a["source"]["kind"] == "saved file" and a["source"]["file"].endswith("Song.flp")
    assert [(c["bar"], c["track"], c["name"]) for c in a["clips"]] == [
        (1, 1, "Drums Verse @ 1, 9"), (5, 2, "Hook @ 5"), (6, 2, "Fill"), (17, 1, "Drums Verse @ 1, 9")]
    assert a["clips"][0]["channels"] == ["808"] and a["clips"][0]["bars"] == 2
    assert a["markers"] == [{"bar": 9, "name": "Chorus"}, {"bar": 25, "name": "Bridge", "time_signature": "3/4"}]
    assert a["time_signature"] == "4/4"
    assert not [e for e in song.log[len(before):] if isinstance(e, tuple) and e[0] in ("plmute", "link")]


def test_check_arrangement_finds_missing_extra_and_overlaps(song):
    r = song.fl.check_arrangement()
    assert not r["ok"] and r["checked"] == 2
    drums = next(p for p in r["patterns"] if p["pattern"] == 1)
    assert drums["missing"] == [9] and drums["extra"] == [17] and drums["channels"] == ["808"]
    text = " ".join(r["problems"])
    assert "should start at bar 9" in text and "also starts at bar 17" in text and "overlaps" in text


def test_promised_bars():
    from fllink.playlist import promised_bars
    assert promised_bars("Bass @17, 33") == [17, 33]
    assert promised_bars("Hook @ bar 49") == [49] and promised_bars("Lead @ Takt 9 + 25") == [9, 25]
    assert promised_bars("Verse") == [] and promised_bars("mail@host") == []


def test_why_silent_walks_the_chain(song):
    fl = song.fl
    assert fl.why_silent("808", 1)["first_problem"] is None
    r = fl.why_silent("Voc", 5)                                 # its only note is muted
    assert r["steps"][0]["check"] == "notes" and "No clip plays a note of 'Voc'" in r["first_problem"]
    song.pl_muted = {1}
    assert "muted playlist track" in fl.why_silent("808", 2)["first_problem"]
    song.pl_muted = set()
    song.ch_muted = {0}
    assert "muted in the channel rack" in fl.why_silent("808", 1)["first_problem"]
    song.ch_muted = set()
    song.mutes.add(song.targets[0])
    assert f"Mixer track {song.targets[0]} is muted" in fl.why_silent("808", 1)["first_problem"]


@pytest.fixture
def edits(fake, tmp_path, monkeypatch):  # noqa: F811 - pytest fixture
    file = tmp_path / "Edit.flp"
    fake.pl_clips = [(0, 1, 2 * BAR, 1), (2 * BAR, 2, 2 * BAR, 2), (8 * BAR, 3, BAR, 1)]
    fake.flp_patterns = {1: ("Drums", []), 2: ("Bass", []), 3: ("Fill", [])}
    fake.pats = {1: "Drums", 2: "Bass", 3: "Fill"}
    file.write_bytes(flp_maker.flp(fake.pl_clips, fake.flp_patterns))
    fake.project = file
    monkeypatch.setenv("FLLINK_PROJECT", str(file))
    monkeypatch.setattr("fllink.sections.platform.press_edit", fake.press_edit)
    fake.fl.edit_wait = 0.01
    return fake


def _where(f):
    return sorted((c["bar"], c["track"], c["name"]) for c in f.fl.arrangement()["clips"])


def test_duplicate_copy_and_delete_bars_are_checked(edits):
    fl = edits.fl
    r = fl.duplicate_bars((1, 5))
    assert len(r["changed"]) == 2 and (5, 1, "Drums") in _where(edits) and (7, 2, "Bass") in _where(edits)
    fl.copy_bars((1, 3), to=17)
    assert (17, 1, "Drums") in _where(edits)
    fl.delete_bars((5, 9))
    assert _where(edits) == [(1, 1, "Drums"), (3, 2, "Bass"), (9, 1, "Fill"), (17, 1, "Drums")]
    assert any(e[0] == "edit" for e in edits.log if isinstance(e, tuple))


def test_an_unexpected_playlist_change_is_undone(edits, monkeypatch):
    def wrong(action):                                     # FL does something else than the key should do
        edits.pl_undo.append(list(edits.pl_clips))
        edits.pl_clips = edits.pl_clips[1:]
        return True
    monkeypatch.setattr("fllink.sections.platform.press_edit", wrong)
    before = _where(edits)
    with pytest.raises(FLError, match=r"did not change as expected.*FLLink undid the step"):
        edits.fl.duplicate_bars((1, 5))
    assert _where(edits) == before


def test_ensure_playlist_track_takes_the_next_free_one(edits):
    fl = edits.fl
    edits.pl[4] = "Vocals"
    t = fl.ensure_playlist_track("Drums Bus", color="#ff8800")
    assert t.index == 5 and edits.pl[5] == "Drums Bus"              # after the named track 4 and the clips on 1, 2
    assert fl.ensure_playlist_track("drums bus").index == 5
    edits.pl[6] = "Vocals"
    with pytest.raises(FLError, match="2 playlist tracks are named 'Vocals'"):
        fl.ensure_playlist_track("Vocals")


def test_place_pattern_asks_the_user_and_checks_the_saved_file(edits):
    import threading
    fl = edits.fl
    fl.ask_timeout = 10
    assert fl.place_pattern("Drums", 1, 1)["already"]

    def user_clicks():                                     # the user follows FLLink Tap's card
        edits.pl_clips = [*edits.pl_clips, (16 * BAR, 2, 2 * BAR, 3)]
        edits.changed = 1
    threading.Timer(0.3, user_clicks).start()
    r = fl.place_pattern("Bass", 17, 3)
    assert r["placed"] and r["other_changes"] == [] and edits.pattern == 2
    assert (17, 3, "Bass") in _where(edits)


def test_ensure_automation_waits_for_the_new_clip_and_names_it(edits):
    import threading
    fl = edits.fl
    fl.ask_timeout = 10

    def user_creates():
        edits.chan.append("Cutoff")
        edits.ctypes.append(5)
        edits.targets.append(0)
        edits.pl_clips = [*edits.pl_clips, (0, -3, 8 * BAR, 4)]          # FL puts the clip of channel 2 there
        edits.changed = 1
    threading.Timer(0.3, user_creates).start()
    r = fl.ensure_automation("Bass Cutoff", "the Cutoff knob of 'Bass'")
    assert r == {"index": 2, "name": "Bass Cutoff", "created": True, "in_playlist": True}
    assert fl.ensure_automation("bass cutoff", "x")["created"] is False


def test_marker_is_added_once_and_checked_in_the_saved_file(edits):
    r = edits.fl.marker(9, "Drop")
    assert r["added"] and edits.fl.markers() == [{"bar": 9, "name": "Drop"}]
    assert edits.fl.marker(9, "Drop")["added"] is False and len(edits.markers) == 1


def test_tempo_at_reads_each_bar_and_puts_the_position_back(edits):
    edits.fl.tempo_wait = 0
    edits.tempo_map = {32 * BAR: 128000}
    edits.pos = 5
    assert edits.fl.tempo_at(1) == 120 and edits.fl.tempo_at(33) == 128 and edits.pos == 5
    assert edits.fl.tempo_changes({1: 120, 33: 128}) == {"tempos": {1: 120, 33: 128}, "asked": False}


def test_tempo_changes_asks_for_the_points_and_checks_them(edits, monkeypatch):
    edits.fl.tempo_wait = 0
    asked = []
    monkeypatch.setattr("fllink.sections.ensure_automation", lambda fl, name, what, timeout=None: asked.append(name))

    def user_sets_points(fl, steps, done, timeout, **kw):
        asked.append(kw.get("confirm"))
        edits.tempo_map = {16 * BAR: 140000}
        return True
    monkeypatch.setattr("fllink.tap.ask_until", user_sets_points)
    r = edits.fl.tempo_changes({1: 120, 17: 140})
    assert r == {"tempos": {1: 120, 17: 140}, "asked": True} and asked == ["Tempo", "Done"]
    edits.tempo_map = {}
    monkeypatch.setattr("fllink.tap.ask_until", lambda *a, **k: True)
    with pytest.raises(FLError, match="does not play"):
        edits.fl.tempo_changes({17: 140})


def test_split_by_channel_makes_one_checked_pattern_per_channel(fake, tmp_path, monkeypatch):  # noqa: F811
    from fllink.arrange import Pattern
    kick, snare = flp_maker.note(0, 0, 96, 60), flp_maker.note(BAR, 1, 96, 62)
    file = tmp_path / "Split.flp"
    fake.pl_clips = [(0, 1, 2 * BAR, 1), (8 * BAR, 1, 2 * BAR, 1)]
    fake.flp_patterns = {1: ("Drums", [kick, snare])}
    fake.pats = {1: "Drums"}
    file.write_bytes(flp_maker.flp(fake.pl_clips, fake.flp_patterns))
    fake.project = file
    monkeypatch.setenv("FLLINK_PROJECT", str(file))
    rolls = {(1, "808"): [{"pitch": 60, "start": 0, "length": 1}], (1, "Voc"): [{"pitch": 62, "start": 4, "length": 1}]}
    monkeypatch.setattr(Pattern, "read", lambda self, ch: list(rolls.get((self.index, ch), [])))

    def write(self, ch, notes, replace=True):
        rolls[(self.index, ch)] = list(notes)
    monkeypatch.setattr(Pattern, "write", write)
    orig_clone = Pattern.clone

    def clone(self, name=None):
        c = orig_clone(self, name)
        for (i, ch), n in list(rolls.items()):
            if i == self.index:
                rolls[(c.index, ch)] = list(n)
        return c
    monkeypatch.setattr(Pattern, "clone", clone)
    r = fake.fl.pattern("Drums").split_by_channel(names={"Voc": "Snare"})
    assert r["split"] and r["placements"] == [1, 9]
    assert [(p["name"], p["channel"], p["notes"]) for p in r["patterns"]] == [("Drums | 808", "808", 1), ("Snare", "Voc", 1)]
    assert rolls[(1, "808")] and rolls[(1, "Voc")]                       # the original is unchanged
    monkeypatch.setattr(Pattern, "write", lambda self, ch, notes, replace=True: None)   # FL keeps the other notes
    with pytest.raises(FLError, match="unchanged"):
        fake.fl.pattern("Drums").split_by_channel()


def test_check_song_reports_gaps_mutes_and_the_recording(song, tmp_path, monkeypatch):
    import types

    import numpy as np
    import soundfile as sf

    from fllink import audio
    t = np.arange(48000 * 60) / 48000
    x = np.column_stack([0.9 * np.sin(2 * np.pi * 50 * t), 0.9 * np.sin(2 * np.pi * 50 * t + 2)])   # loud, wide bass
    path = tmp_path / "song.wav"
    sf.write(path, x, 48000)
    monkeypatch.setattr(song.fl, "listen", lambda bars, hear=True, label=None, **k:
                        types.SimpleNamespace(path=path, stats=audio.measure(x, 48000)))
    song.ch_muted.add(0)                                                 # "808" plays the drum clips
    r = song.fl.check_song()
    text = [p["what"] for p in r["problems"]]
    assert not r["ok"]
    assert any("Bars 3-4 are empty" in w for w in text) and any("Bars 9-16 are empty" in w for w in text)
    assert any("'808' is muted" in w for w in text)
    assert any("not mono" in w for w in text) and any("still runs at the song end" in w for w in text)
    assert [s["name"] for s in r["sections"]][:3] == ["", "Chorus", "Bridge"]
    assert song.fl.check_song(listen=False)["master"] is None
