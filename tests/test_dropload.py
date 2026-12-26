"""The experiment that drops files onto the channel rack (fl.drop_test); the drag itself runs only on Windows."""
import pytest
from test_fllink import fake  # noqa: F401 - the simulated FL

from fllink import dropload
from fllink.bridge import FLError


@pytest.fixture
def rack(fake, tmp_path, monkeypatch):  # noqa: F811
    fake.file = tmp_path / "Kick.wav"
    fake.file.write_bytes(b"x")
    fake.drops, fake.cover = [], 0
    monkeypatch.setattr(dropload.time, "sleep", lambda s: None)
    monkeypatch.setattr(dropload, "WAIT", 0.1)
    p = dropload.platform
    monkeypatch.setattr(p, "fl_windows", lambda: [{"id": 1, "title": "FL", "kind": "M", "box": (0, 0, 900, 900)},
                                                  {"id": 2, "title": "Channel rack", "kind": "R", "box": (100, 100, 200, 300)}])
    monkeypatch.setattr(p, "window_at", lambda x, y: [9, 1] if fake.cover else [2, 1])

    def drop(path, x, y, let_go):
        if let_go:
            fake.drops.append((x, y))
            fake.undo = (list(fake.chan), list(fake.ctypes), list(fake.targets))
            fake.chan.append("Kick"); fake.ctypes.append(0); fake.targets.append(0)
        return {"accepted": y > 200, "dropped": let_go}
    monkeypatch.setattr(p, "drop_file", drop)
    return fake


def test_hovering_changes_nothing_and_a_drop_is_undone(rack):
    r = rack.fl.drop_test(str(rack.file))
    assert not rack.drops and r["unchanged_by_hovering"] and "result" not in r
    assert {s["accepted"] for s in r["spots"]} == {True, False}
    r = rack.fl.drop_test(str(rack.file), drop=True)
    assert r["result"] == "added a channel" and "removed again" in r["undo"] and rack.chan == ["808", "Voc"]
    assert rack.drops == [(110, 294)]                                            # the lowest place that takes it
    assert rack.fl.drop_test(str(rack.file), drop=True, keep=True)["result"] == "added a channel"
    assert rack.chan == ["808", "Voc", "Kick"]


def test_nothing_is_dropped_onto_another_window(rack):
    rack.cover = 1
    r = rack.fl.drop_test(str(rack.file), drop=True)
    assert not rack.drops and all("covered_by" in s for s in r["spots"])
    with pytest.raises(FLError, match="no such file"):
        rack.fl.drop_test("Nope.wav")
