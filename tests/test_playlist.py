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


def test_keys_without_effect_undo_nothing(edits, monkeypatch):
    """An undo here would take back the user's own last step."""
    monkeypatch.setattr("fllink.sections.platform.press_edit", lambda action: True)
    before = _where(edits)
    with pytest.raises(FLError, match="did not take the keys"):
        edits.fl.delete_bars((1, 5))
    assert _where(edits) == before and "undo" not in edits.log
    r = edits.fl.delete_bars((40, 44))                     # nothing there: no key at all
    assert r["changed"] == [] and "note" in r


def test_an_undo_that_hit_something_else_is_redone(edits, monkeypatch):
    real = edits.press_edit

    def wrong(action):
        real(action)
        edits.pl_undo[-1] = [(0, 3, BAR, 9)]               # FL's undo leads elsewhere
        edits.pl_clips = edits.pl_clips[1:]
        return True
    monkeypatch.setattr("fllink.sections.platform.press_edit", wrong)
    with pytest.raises(FLError, match="did not bring the playlist back"):
        edits.fl.duplicate_bars((1, 5))
    assert "redo" in edits.log


def test_no_key_goes_to_another_window(edits):
    edits.scores[1, 0] = ["a note"]
    edits.focus_stuck = 3
    edits.fl.ask_timeout = 0.5
    with pytest.raises(FLError, match="a click into the playlist"):
        edits.fl.delete_bars((1, 5))
    assert edits.scores[1, 0] == ["a note"] and edits.sel == (0, 0)


def test_no_key_without_the_time_selection(edits):
    """FL's manual: with nothing selected Delete and Ctrl+B act on ALL clips."""
    edits.mods["arrangement"].selectionSet = lambda *a: None
    with pytest.raises(FLError, match="ALL clips"):
        edits.fl.delete_bars((1, 5))
    assert not any(e[0] == "edit" for e in edits.log if isinstance(e, tuple))


def test_the_project_from_before_a_playlist_step_is_kept(edits):
    from fllink import paths, score
    edits.fl.delete_bars((1, 5))
    kept = paths.session_dir() / "backups" / "Edit.flp.before"
    assert len(score.read_flp(kept).clips) == 3 and len(edits.fl.arrangement()["clips"]) == 1


def test_playlist_steps_need_a_readable_file_with_one_arrangement(edits, monkeypatch):
    from fllink import score
    real = score.read_flp
    for change, text in (({"arrangements": 2}, "2 arrangements"), ({"warnings": ["Unknown format"]}, "cannot read"),
                         ({"beats_per_bar": 3}, "beats per bar")):
        def odd(path, change=change):
            song = real(path)
            song.__dict__.update(change)
            return song
        monkeypatch.setattr(score, "read_flp", odd)
        with pytest.raises(FLError, match=text):
            edits.fl.delete_bars((1, 5))
    assert not any(e[0] == "edit" for e in edits.log if isinstance(e, tuple))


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


@pytest.fixture(params=[False, True], ids=["appended", "inserted"])
def split(fake, tmp_path, monkeypatch, request):  # noqa: F811 - pytest fixture
    """A drum pattern of two channels, with another pattern behind it that must never change."""
    fake.clone_shifts = request.param
    fake.ctypes = [0, 0]
    file = tmp_path / "Split.flp"
    fake.pl_clips = [(0, 1, 2 * BAR, 1), (8 * BAR, 1, 2 * BAR, 1)]
    fake.flp_patterns = {1: ("Drums", [flp_maker.note(0, 0, 96, 60), flp_maker.note(BAR, 1, 96, 62)]),
                         2: ("Bass", [flp_maker.note(0, 1, 96, 40)])}
    fake.pats = {1: "Drums", 2: "Bass"}
    file.write_bytes(flp_maker.flp([], {1: ("Drums", []), 2: ("Bass", [])}))
    fake.project = file
    monkeypatch.setenv("FLLINK_PROJECT", str(file))
    fake.run_notes_script()                                              # the user started FLLinkNotes once
    (fake.fl.bridge.folder / "notes_armed.txt").write_text(fake.fl.info()["session"])
    fl = fake.fl
    fl.pattern("Drums").write("808", [(60, 0, 1)])
    fl.pattern("Drums").write("Voc", [(62, 4, 1)])
    fl.pattern("Bass").write("Voc", [(40, 0, 1)])
    fl.save()
    return fake


def _notes(f):
    return {(f.pats.get(p, p), c): [n.number for n in rows] for (p, c), rows in f.scores.items() if rows}


def test_split_by_channel_makes_one_checked_pattern_per_channel(split):
    r = split.fl.pattern("Drums").split_by_channel(names={"Voc": "Snare"})
    assert r["split"] and r["placements"] == [1, 9]
    assert [(p["name"], p["channel"], p["notes"]) for p in r["patterns"]] == [("Drums | 808", "808", 1), ("Snare", "Voc", 1)]
    assert [split.pats[p["pattern"]] for p in r["patterns"]] == ["Drums | 808", "Snare"]     # still right after a shift
    assert _notes(split) == {("Drums", 0): [60], ("Drums", 1): [62], ("Bass", 1): [40], ("Drums | 808", 0): [60],
                             ("Snare", 1): [62]}


def test_split_by_channel_stops_when_fl_keeps_the_other_notes(split, monkeypatch):
    from fllink.arrange import Pattern
    monkeypatch.setattr(Pattern, "_write", lambda self, *a, **k: None)
    before = _notes(split)
    with pytest.raises(FLError, match="unchanged"):
        split.fl.pattern("Drums").split_by_channel()
    assert before.items() <= _notes(split).items()


def test_a_clone_that_cannot_be_told_apart_is_never_touched(split):
    real = split.mods["patterns"].clonePattern

    def and_more(i):                                                     # FL changed another pattern as well
        real(i)
        split.pats[7] = "Surprise"
    split.mods["patterns"].clonePattern = and_more
    before = _notes(split)
    with pytest.raises(FLError, match="cannot be told apart"):
        split.fl.pattern("Drums").split_by_channel()
    assert before.items() <= _notes(split).items()


def test_the_piano_roll_must_hold_the_saved_notes(split):
    """FL reports no unsaved change, so the saved file says what the right piano roll holds; another channel's roll
    has other notes. FLLink then changes nothing."""
    split.roll_stuck = 1                                                 # FL keeps showing Voc
    before = _notes(split)
    with pytest.raises(FLError, match=r"wrong notes.*Nothing was changed"):
        split.fl.pattern("Drums").write("808", [(72, 0, 1)])
    assert _notes(split) == before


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


def test_a_range_that_cuts_through_a_clip_presses_no_key(edits):
    from fllink.sections import NotAsExpected
    before = _where(edits)
    for call in (lambda: edits.fl.delete_bars((2, 5)), lambda: edits.fl.duplicate_bars((1, 4))):
        with pytest.raises(NotAsExpected, match=r"reach over the edge.*clean bar edges near") as e:  # Bass 3-4
            call()
        assert e.value.undone
    assert _where(edits) == before and not any(x[0] == "edit" for x in edits.log if isinstance(x, tuple))


def test_clean_edges_skip_long_clips():
    from fllink.sections import _near, clean_edges
    clips = [{"bar": 1, "bars": 64.9}, {"bar": 32.938, "bars": 0.075}, {"bar": 97, "bars": 2}]
    edges = clean_edges(clips)
    assert edges[:2] == [1, 66] and 33 not in edges and 98 not in edges
    assert _near(edges, 33) == "1, 66, 67"


def test_clean_edges_look_at_every_track():
    from fllink.sections import _near, clean_edges
    clips = [{"track": 3, "bar": 1, "bars": 64.9}]
    clips += [{"track": 1, "bar": b, "bars": 8} for b in range(1, 97, 8)]        # 8-bar clips on another track
    clips += [{"track": 2, "bar": b, "bars": 8} for b in range(5, 93, 8)]        # shifted by 4 bars on a third
    clips += [{"track": 4, "bar": 97, "bars": 1}, {"track": 4, "bar": 98, "bars": 1}]
    edges = clean_edges(clips)
    assert edges == [1, 97, 98, 99]
    assert _near(edges, 33) == "1, 97, 98"


def test_clean_edges_with_clips_from_a_real_song():
    """Measured on Windows: clips near bar 64 on many tracks, a 65-bar audio clip, short hats over bars 81 and 89."""
    from fllink.sections import _overhang, clean_edges
    clips = [{"track": 3, "bar": 1, "bars": 64.883}, {"track": 16, "bar": 64.0026, "bars": 9.4349},
             {"track": 17, "bar": 64.1875, "bars": 9.25}, {"track": 11, "bar": 64.2031, "bars": 9.3724},
             {"track": 26, "bar": 80.9375, "bars": 0.0755}, {"track": 26, "bar": 88.9375, "bars": 0.0755},
             {"track": 1, "bar": 73, "bars": 24}, {"track": 4, "bar": 97, "bars": 2}]
    edges = clean_edges(clips)
    assert 66 not in edges and 67 not in edges and 81 not in edges and 89 not in edges
    assert edges[0] == 1 and 97 in edges and 99 in edges
    assert _overhang(clips[4], 81, 85) == ", only 0.013 bars over bar 81" and _overhang(clips[1], 66, 70) == ""


def test_after_allow_a_click_gives_the_playlist_the_keyboard_and_the_selection_is_set_again(edits, monkeypatch):
    """TR: after the click on Allow FLLink Tap held the focus; a click into the playlist clears the time selection."""
    edits.focused = edits.focus_stuck = "tap"
    asked = []

    def user_clicks(fl, steps, done, timeout, **k):
        asked.append(steps)
        edits.focus_stuck = None
        edits.mods["arrangement"].selectionClear()                        # the click clears the selection
        return done()
    monkeypatch.setattr("fllink.tap.ask_until", user_clicks)
    r = edits.fl.duplicate_bars((1, 5))
    assert asked and "playlist" in asked[0] and ("hide", 5) not in edits.log
    assert (5, 1, "Drums") in _where(edits) and r["added"] == 2 and r["removed"] == 0 and r["before"].endswith(".before")
    r = edits.fl.delete_bars((5, 9))
    assert r["removed"] == 2 and r["added"] == 0


def test_unsaved_changes_come_first_as_a_warning(song, monkeypatch):
    fl = song.fl
    import os
    from pathlib import Path
    path = Path(os.environ["FLLINK_PROJECT"])
    monkeypatch.setattr(fl, "_project_file", lambda: (path, True))
    a = fl.arrangement()
    assert next(iter(a)) == "warning" and "LAST SAVE" in a["warning"]
    monkeypatch.setattr(fl, "_project_file", lambda: (path, False))
    assert "warning" not in fl.arrangement()
