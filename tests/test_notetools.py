"""Note tools: pure functions, and the Pattern methods that read, change, write and check."""
import pytest
from test_fllink import _arm, _everything, fake  # noqa: F401 - the fixture

from fllink import notetools as nt
from fllink.bridge import FLError


def n(pitch, start, length=1.0, velocity=0.8):
    return {"pitch": pitch, "start": start, "length": length, "velocity": velocity}


def test_grid_and_key_parsing():
    assert nt.grid("1/16") == 0.25 and nt.grid("1/8T") == pytest.approx(1 / 3) and nt.grid("1/4.") == 1.5
    assert nt.key_of("A minor")[0] == 9 and nt.key_of("Eb major")[2] == "D# major" and nt.key_of("f# dorian")[0] == 6
    with pytest.raises(ValueError):
        nt.key_of("H moll")
    with pytest.raises(ValueError):
        nt.grid("1/0x")


def test_pure_tools():
    notes = [n(60, 0.07), n(64, 1.13, 0.4), n(61, 2.0, 0)]
    assert [x["pitch"] for x in nt.transpose(notes, 12)] == [72, 76, 73]
    assert [x["pitch"] for x in nt.transpose(notes, 2, {61})] == [60, 64, 63]
    with pytest.raises(ValueError, match="range"):
        nt.transpose(notes, 100)
    q = nt.quantize(notes, "1/16", ends=True)
    assert [x["start"] for x in q] == [0, 1.25, 2.0] and q[1]["length"] == 0.25 and q[2]["length"] == 0
    half = nt.quantize(notes, "1/4", strength=0.5)
    assert half[0]["start"] == pytest.approx(round(0.035 * 96) / 96)
    h1, h2 = nt.humanize(notes, seed=3), nt.humanize(notes, seed=3)
    assert h1 == h2 and all(abs(a["start"] - b["start"]) <= 0.011 for a, b in zip(h1, notes, strict=True))
    assert [x["pitch"] for x in nt.fit_scale(notes, "C major")] == [60, 64, 60]          # C# -> C (tie goes down)


def test_estimate_key():
    a_minor = [n(p, i) for i, p in enumerate([57, 60, 64, 57, 59, 60, 62, 64, 65, 64, 62, 60, 57, 57])]
    assert nt.estimate_key(a_minor)[0]["key"] == "A minor"
    assert nt.estimate_key([]) == []


def test_pattern_tools_write_check_and_undo(fake):  # noqa: F811
    p = fake.fl.pattern("Intro")
    _arm(fake)
    p.write("808", [("C5", 0.07, 1), ("E5", 1.13, 0.5)])
    r = p.quantize("808", "1/16")
    assert r["changed"] == 2 and [x["start"] for x in r["notes"]] == [0, 1.25]
    assert p.quantize("808", "1/16")["changed"] == 0                         # nothing left to do: nothing written
    t = p.transpose("808", -12)
    assert [x["pitch"] for x in t["notes"]] == [48, 52]
    p.write("808", t["before"])
    assert [x["pitch"] for x in p.read("808")] == [60, 64]
    assert p.fit_scale("808", "C minor")["notes"][1]["pitch"] == 63          # E -> Eb
    assert p.key()[0]["key"].startswith("C")


def test_pattern_tool_writes_back_when_fl_keeps_other_notes(fake, monkeypatch):  # noqa: F811
    p = fake.fl.pattern("Intro")
    _arm(fake)
    p.write("808", [("C5", 0, 1)])
    real = p.write

    def lossy(channel, notes, replace=True):
        out = real(channel, notes, replace)
        if notes and notes[0]["pitch"] != 60:                              # FL drops the transposed note
            out = {**out, "notes": []}
        return out
    monkeypatch.setattr(p, "write", lossy)
    with pytest.raises(FLError, match="wrote the earlier notes back"):
        p.transpose("808", 2)
    assert [x["pitch"] for x in p.read("808")] == [60]
