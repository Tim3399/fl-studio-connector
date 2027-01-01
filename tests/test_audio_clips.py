"""Audio clips of the saved playlist: their trims are times of the recording, not ticks, and a switched-off playlist
track is silent. The first numbers are a real take from FL 26.1.6 on Windows (90 BPM, PPQ 96, 4/4)."""
import flp_maker
import pytest
from test_fllink import fake  # noqa: F401 - the fixture
from test_newtone import BAR, fake_key, vox  # noqa: F401 - the fixture
from fllink import score
from fllink.bridge import FLError
from fllink.skills.newtone import _spans, _uncovered
from fllink.skills.vocals import _same_take

REAL = (1871, -2, 3115, 1, (3069.4375, 3069.4375 + 3115 / 144 * 1000))


def _song(tmp_path, clips, **more):
    file = tmp_path / "Take.flp"
    file.write_bytes(flp_maker.flp(clips, samples={1: "D:\\Takes\\lead.wav"}, **{"tempo": 90, "size": 88, **more}))
    return score.read_flp(file), file


def test_a_trim_is_read_in_milliseconds(fake, tmp_path):  # noqa: F811
    song, file = _song(tmp_path, [REAL, (0, -2, 400, 2, (-1, -1))])
    assert song.tempo == 90 and [c["cut"] for c in song.clips] == [442, 0]
    assert [s["origin"] for s in _spans(song, 1)] == [1429, 0]
    full, cut = fake.fl.arrangement(file)["clips"]
    assert cut["cut_bars"] == round(442 / BAR, 4) and cut["source_ms"][0] == 3069.4375 and cut["sample"] == "lead.wav"
    assert "cut_bars" not in full and "source_ms" not in full and "cut_unknown" not in full


def test_slices_of_one_recording_keep_their_place(tmp_path):
    ms = 1000 / 144                                             # per tick
    song, _ = _song(tmp_path, [(0, -2, 100, 1, (0, 100 * ms)), (100, -2, 200, 1, (100 * ms, 300 * ms)),
                               (900, -2, 200, 1, (100 * ms, 300 * ms))])
    spans = _spans(song, 1)
    assert [s["origin"] for s in spans] == [0, 0, 800] and spans[2]["source"] == pytest.approx(.6944, abs=1e-3)


@pytest.mark.parametrize("more, source", [
    ({}, (3000, 3000 + 2 * 3115 / 144 * 1000)),                 # plays twice as much of the file: stretched
    ({"tempo": 100}, REAL[4]),                                  # the tempo at this clip is not the saved one
    ({"tempo": None}, REAL[4]), ({}, (3000, -1)),
    ({"kinds": {1: 5}}, REAL[4]),                               # an automation clip
])
def test_an_uncertain_trim_is_named_and_not_converted(fake, tmp_path, more, source):  # noqa: F811
    song, file = _song(tmp_path, [(*REAL[:4], source)], **more)
    (c,) = song.clips
    assert c["cut"] is None and c["cut_unknown"] and _spans(song, 1)[0]["origin"] is None
    (row,) = fake.fl.arrangement(file)["clips"]
    assert row["cut_unknown"] and "cut_bars" not in row


def test_cuts_of_pattern_clips_stay_ticks(tmp_path):
    song, _ = _song(tmp_path, [(0, 1, BAR, 1, 96), (BAR, 1, BAR, 1, (2.5, 9.0)), (2 * BAR, 1, BAR, 1, (-1, -1))])
    assert [(c["cut"], c["cut_beats"]) for c in song.clips] == [(96, None), (None, 2.5), (None, 0.0)]


def test_takes_on_a_switched_off_track_are_shown_as_such(fake, tmp_path):  # noqa: F811
    notes = {1: ("Hook", [flp_maker.note(0, 0, 96, 60)])}
    clips = [(0, -2, BAR, 4), (0, -2, BAR, 5), (0, 1, BAR, 5), (0, 1, BAR, 6), (0, 1, BAR, 7)]
    _, file = _song(tmp_path, clips, patterns=notes, lanes={4: True, 5: False, 6: None})
    a = fake.fl.arrangement(file)
    assert [(c["track"], c["track_on"]) for c in a["clips"]] == [(4, True), (5, False), (5, False), (6, None), (7, None)]
    assert a["tracks_off"] == [5]
    assert any("track(s) 5 are switched off" in w for w in score.load(file).warnings)


def test_a_replacement_on_a_switched_off_track_replaces_nothing(tmp_path):
    clips = [(0, -1, BAR, 1), (0, -2, BAR, 2)]
    for lanes, missing in (({1: True, 2: False}, 1), ({1: True, 2: True}, 0), ({1: False, 2: False}, 0), (None, 0)):
        song, _ = _song(tmp_path, clips, lanes=lanes)
        assert len(_uncovered(song, _spans(song, 0), 1)) == missing


def test_newtone_replaces_a_trimmed_clip(vox):  # noqa: F811
    """A trim counted as beats put the recording's start far before bar 1, and no new clip ever covered it."""
    vox.pl_clips = [(5 * BAR, -2, BAR, 1, (2000.0, 4000.0))]     # the file's start would lie at bar 5
    vox.project.write_bytes(flp_maker.flp(vox.pl_clips, None, samples=vox.samples))
    assert vox.fl.newtone("Voc", key=fake_key)["original_muted"] and len(vox.cards) == 3


def test_newtone_stops_before_it_touches_a_stretched_clip(vox):  # noqa: F811
    vox.pl_clips = [(5 * BAR, -2, BAR, 1, (2000.0, 9000.0))]
    vox.project.write_bytes(flp_maker.flp(vox.pl_clips, None, samples=vox.samples))
    with pytest.raises(FLError, match=r"bar 6 .*stretched.*Nothing was changed"):
        vox.fl.newtone("Voc", key=fake_key)
    assert vox.cards == [] and vox.saves == 0 and vox.fl.newtone("Voc", key=fake_key, preview=True)["moves"]


def test_one_take_placed_twice_is_no_double():
    a = {"file": "/x/take.wav", "from": 0, "to": 4, "shift": 10}
    assert _same_take([a], [{**a, "shift": 10.02}]) == ["take.wav"]
    assert _same_take([a], [{**a, "shift": 30}]) == [] and _same_take([a], [{**a, "shift": None}]) == []
