"""The arrangement, read only, from the saved project file: placements, the "@ bar" check, why a channel is silent."""
import flp_maker
import pytest
from test_fllink import fake  # noqa: F401 - the fixture

BAR = 4 * 96                                                   # ticks per bar at PPQ 96, 4/4


@pytest.fixture
def song(fake, tmp_path, monkeypatch):  # noqa: F811 - pytest fixture
    kick = [flp_maker.note(0, 0, 96, 60), flp_maker.note(BAR, 0, 96, 60)]
    vocal = [flp_maker.note(0, 1, 96, 64, muted=True)]
    patterns = {1: ("Drums Verse @ 1, 9", kick), 2: ("Hook @ 5", vocal), 3: ("Fill", kick)}
    clips = [(0, 1, 2 * BAR, 1), (16 * BAR, 1, 2 * BAR, 1), (4 * BAR, 2, 4 * BAR, 2), (5 * BAR, 3, BAR, 2)]
    file = tmp_path / "Song.flp"
    file.write_bytes(flp_maker.flp(clips, patterns))
    monkeypatch.setenv("FLLINK_PROJECT", str(file))
    return fake


def test_arrangement_reads_the_saved_file(song):
    before = song.log[:]
    a = song.fl.arrangement()
    assert a["source"]["kind"] == "saved file" and a["source"]["file"].endswith("Song.flp")
    assert [(c["bar"], c["track"], c["name"]) for c in a["clips"]] == [
        (1, 1, "Drums Verse @ 1, 9"), (5, 2, "Hook @ 5"), (6, 2, "Fill"), (17, 1, "Drums Verse @ 1, 9")]
    assert a["clips"][0]["channels"] == ["808"] and a["clips"][0]["bars"] == 2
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
