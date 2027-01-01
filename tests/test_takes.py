"""A recording only counts when FL really played the asked range, and a step that fails puts the project back: only the
same project, only the same effects."""
import json

import numpy as np
import pytest
from fake_fl import Plugin
from test_fllink import fake  # noqa: F401 - the fixture

from fllink import dynamics, putback, tap
from fllink.bridge import FLError

RATE, BLOCK = 48000, 512


def _blocks(seconds, beat, kind):
    """(time, frames, playing, beats) per audio block of a take that starts at `beat`; 120 BPM. kind disturbs it."""
    n, half = int(seconds * RATE / BLOCK), int(seconds * RATE / BLOCK) // 2
    pos, playing, out = round(beat * RATE / 2), True, []
    if kind == "elsewhere":
        pos += 8 * RATE
    for k in range(n):
        if k == half:
            if kind in ("play", "stop"):                   # Play pauses in FL, Stop goes back to the start
                playing = False
                pos = pos if kind == "play" else round(beat * RATE / 2)
            elif kind == "loop":
                pos = round(beat * RATE / 2)
            elif kind == "jump":
                pos += 4 * RATE
            elif kind == "short":                          # no more audio from FL: 16 s of 58 s in 0.6
                break
        if kind == "never":
            playing = False
        out.append((pos, BLOCK, int(playing), pos / RATE * 2))
        pos += BLOCK if playing else 0
    return out


@pytest.fixture
def taps(fake, monkeypatch):  # noqa: F811
    """The simulated FL with the real recorder code: each pass writes a take of the next kind in taps.kinds."""
    last = fake.slots - 1
    fake.fx[0] = {last: Plugin("FLLink Tap")}
    fake.fl.recorder = tap.PluginTap(fake.fl)
    fake.fl.recorder.retry = (0, 0, 0)
    monkeypatch.setattr(putback, "WAITS", (0, 0, 0))
    fake.kinds, fake.done = [], []

    def sleep(seconds):
        if seconds <= 0:
            return
        kind = fake.kinds.pop(0) if fake.kinds else "good"
        fake.done.append(kind)
        now = dict(fake.fx[0][last].values)
        base = tap.folder() / f"take{round(now['Take'] * 9999)}-track0"
        rows = _blocks(seconds, fake.pos / 96, kind)
        base.with_suffix(".f32").write_bytes(np.full((BLOCK * len(rows), 2), .25, "<f4").tobytes())
        np.array([r[:3] for r in rows], dtype=[("t", "<i8"), ("n", "<i4"), ("f", "<i4")]).tofile(base.with_suffix(".idx"))
        np.array([r[3] for r in rows], "<f8").tofile(base.with_suffix(".ppq"))
        base.with_suffix(".json").write_text(json.dumps({"rate": RATE, "done": True, "overflow": False}))
        if fake.after_take:
            fake.after_take()
    fake.after_take = None
    monkeypatch.setattr(tap, "_sleep", sleep)
    return fake


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(tap, "folder", lambda: tmp_path / "tap")


@pytest.mark.parametrize("kind", ["play", "stop", "loop", "jump", "short", "never", "elsewhere"])
def test_a_disturbed_take_is_recorded_again_and_never_a_success(taps, kind):
    taps.sel, taps.solos = (100, 200), {1}
    taps.kinds = [kind]
    clip = taps.fl.listen((3, 5), solo="Vocals", hear=False, offline=False)
    assert taps.done == [kind, "good"] and clip.seconds == pytest.approx(4, abs=.05)
    taps.kinds = [kind] * 3
    with pytest.raises(FLError, match="Recording failed 3 times"):
        taps.fl.listen((3, 5), solo="Vocals", hear=False, offline=False)
    assert taps.sel == (100, 200) and taps.solos == {1} and taps.pos == 77 and taps.loop == 0
    assert taps.fx[0][taps.slots - 1].values["Record"] == 0


def _deaf(f, monkeypatch, when, times):
    """FL does not answer `times` calls whose first operation matches."""
    real, left = f.fl.bridge.batch, [times]

    def batch(ops, *a, **k):
        if left[0] and when(ops):
            left[0] -= 1
            raise FLError("FL does not answer.")
        return real(ops, *a, **k)
    monkeypatch.setattr(f.fl.bridge, "batch", batch)


def _switches_off(ops):
    return any(n == "plugins.setParamValue" and a[:2] == [0.0, tap.RECORD] for n, a in ops)


def test_record_is_switched_off_although_fl_was_deaf_for_a_moment(taps, monkeypatch):
    _deaf(taps, monkeypatch, _switches_off, 2)
    assert taps.fl.listen((3, 5), hear=False, offline=False).seconds > 3.9
    assert taps.fx[0][taps.slots - 1].values["Record"] == 0 and taps.fl.recorder.armed is None


def test_a_later_step_switches_record_off_and_solo_comes_back(taps, monkeypatch):
    _deaf(taps, monkeypatch, _switches_off, 3)                # the recorder gives up, the step's end tries again
    taps.solos, taps.mutes = {1}, {3}
    with pytest.raises(RuntimeError, match="did not answer at the end"):
        taps.fl.listen((3, 5), solo="Vocals", hear=False, offline=False)
    assert taps.fx[0][taps.slots - 1].values["Record"] == 0
    assert taps.solos == {1} and taps.mutes == {3}


def test_nothing_is_sent_to_another_project(taps):
    def other():
        taps.ns["_session"] = "another"
        taps.solos, taps.sel, taps.pos, taps.log = {3}, (5, 6), 4242, []
    taps.after_take = other
    with pytest.raises(FLError, match="another project"):
        taps.fl.listen((3, 5), solo="Vocals", hear=False, offline=False)
    assert taps.solos == {3} and taps.sel == (5, 6) and taps.pos == 4242


def test_a_solo_that_fl_dropped_is_set_again(taps, monkeypatch):
    real, calls = taps.mods["mixer"].soloTrack, []

    def solo(t, v, mode):
        calls.append((t, v))
        if calls.count((2, 0)) != 1 or v:                       # FL ignores the first "solo off"
            real(t, v, mode)
    monkeypatch.setattr(taps.mods["mixer"], "soloTrack", solo)
    taps.fl.listen((3, 5), solo="Vocals", hear=False, offline=False)
    assert taps.solos == set()


# ---- effects that change slots ----

@pytest.fixture
def chain(fake):  # noqa: F811
    fake.fx[2] = {0: Plugin("Fruity Parametric EQ 2"), 3: Plugin("Fruity Compressor"), 5: Plugin("Fruity Limiter"),
                  6: Plugin("Fruity Parametric EQ 2")}
    fake.fx[2][6].set("Band 1 level", .9)
    return fake


def _swap(f, a, b):
    f.fx[2][a], f.fx[2][b] = f.fx[2][b], f.fx[2][a]


def test_a_moved_effect_is_not_written_to(chain):
    comp = next(e for e in chain.fl.track(2).fx if e.slot == 3)
    _swap(chain, 3, 5)
    before = dict(chain.fx[2][3].values)
    with pytest.raises(FLError, match=r"no longer in slot 3.*now in slot 5"):
        comp.set("Threshold", .1)
    with pytest.raises(FLError, match="no longer in slot 3"):
        comp.mix(0)
    assert chain.fx[2][3].values == before and chain.fx[2][3].mix == 1
    again = next(e for e in chain.fl.track(2).fx if e.plugin == comp.plugin)
    again.set("Threshold", .1)
    assert chain.fx[2][5].values["Threshold"] == .1


def test_two_eqs_are_told_apart(chain):
    first, second = [e for e in chain.fl.track(2).fx if e.plugin.endswith("EQ 2")]
    first.set("Band 2 level", .2)                               # own writes and the user's knobs are no swap
    chain.fx[2][0].set("Band 3 level", .3)
    first._checked = 0
    first.set("Band 2 level", .25)
    _swap(chain, 0, 6)
    first._checked = second._checked = 0
    with pytest.raises(FLError, match="changed places with the other Fruity Parametric EQ 2, now in slot 6"):
        first.set("Band 2 level", .1)
    with pytest.raises(FLError, match="now in slot 0"):
        second.mix(0)


def test_mixes_come_back_on_the_same_effects(chain):
    chain.fx[2][3].mix, chain.fx[2][5].mix = .4, .7
    with dynamics._mixes(chain.fl, [(2, 3, .4), (2, 5, .7)]):
        assert chain.fx[2][3].mix == chain.fx[2][5].mix == 0
        _swap(chain, 3, 5)
    assert (chain.fx[2][5].mix, chain.fx[2][3].mix) == (.4, .7)


def test_restore_follows_a_moved_effect_and_never_switches_it_off(chain):
    chain.fx[2][3].set("Threshold", .3)
    snap = chain.fl.snapshot("before")
    chain.fx[2][3].set("Threshold", .8)
    chain.fx[2][8] = chain.fx[2].pop(3)
    r = chain.fl.restore(snap)
    assert chain.fx[2][8].values["Threshold"] == .3 and chain.fx[2][8].mix == 1
    assert any("moved from slot 3 to 8" in s for s in r["skipped"])


def test_follow():
    f = putback.follow
    assert f({0: "EQ", 3: "Comp", 5: "Sound"}, {0: "EQ", 3: "Sound", 5: "Comp"}) == {0: 0, 3: 5, 5: 3}
    assert f({0: "EQ", 1: "EQ"}, {2: "EQ", 3: "EQ"}) == {0: None, 1: None}
    assert f({0: "EQ", 1: "EQ"}, {0: "EQ", 4: "EQ"}) == {0: 0, 1: 4} and f({0: "EQ"}, {}) == {0: None}


# ---- the block index ----

def _files(base, index, frames=4800, ppq=None):
    """A finished take with an index per suffix: {".idx": [(time, frames, flags)]} or raw bytes."""
    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix(".f32").write_bytes(np.full((frames, 2), .25, "<f4").tobytes())
    for ext, rows in index.items():
        base.with_suffix(ext).write_bytes(rows if isinstance(rows, bytes) else np.array(rows, dtype=tap.INDEX).tobytes())
    if ppq is not None:
        np.array(ppq, "<f8").tofile(base.with_suffix(".ppq"))
    base.with_suffix(".json").write_text(json.dumps({"rate": RATE, "done": True, "overflow": False}))


WHOLE = [(0, 4800, 1)]


@pytest.mark.parametrize("index", [{".idx": WHOLE}, {".indexFile": WHOLE}, {".idx": WHOLE, ".indexFile": WHOLE},
                                   {".idx": [(0, 512, 1)], ".indexFile": WHOLE},          # one is of another take
                                   {".idx": WHOLE, ".indexFile": b"half a record"}])
def test_both_names_of_the_index_are_read(tmp_path, index):
    """Taps built from 4045a5e on wrote ".indexFile": every live recording failed (Windows, 1 Jan 2027)."""
    base = tmp_path / "take1-track0"
    _files(base, index, ppq=[0.0])
    assert tap.PluginTap._read(base, .1).shape == (4800, 2)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("index, ppq, why", [
    ({}, None, "no index file"),
    ({".idx": [(0, 4700, 1)]}, None, "counts 4700 frames, the audio has 4800"),
    ({".idx": WHOLE}, [0.0, 1.0], "has 1 blocks, .ppq has 2"),
    ({".indexFile": b"x" * 15}, None, "damaged"),
    ({".idx": WHOLE, ".indexFile": [(96000, 4800, 1)]}, None, "two different"),
])
def test_an_index_that_does_not_fit_is_refused_and_cleaned_up(tmp_path, index, ppq, why):
    base = tmp_path / "take1-track0"
    _files(base, index, ppq=ppq)
    with pytest.raises(RuntimeError, match=why):
        tap.PluginTap._read(base, .1)
    assert list(tmp_path.iterdir()) == []


def _blocks_at(*starts, frames=96):
    return np.array([(t, frames, 1) for t in starts], dtype=tap.INDEX)


def test_a_small_clock_step_is_named_in_samples():
    """Windows, 1 Jan 2027: reported as "jumped by -0.0 s". Still refused: the index cannot prove the audio is whole."""
    with pytest.raises(tap.Interrupted, match=r"jumped by -160 samples \(-3\.33 ms\).*disagree") as e:
        tap.PluginTap._check_playback(_blocks_at(3111360, 3111296), RATE, 192)
    assert "Play pressed" not in str(e.value)
    with pytest.raises(tap.Interrupted, match=r"\+96000 samples \(\+2000\.00 ms\).*the position was moved"):
        tap.PluginTap._check_playback(_blocks_at(0, 96 + 96000), RATE, 192)
    tap.PluginTap._check_playback(_blocks_at(0, 96 + 48, 192), RATE, 288)                  # within 1 ms
    pause = _blocks_at(0, 96, 96)
    pause["flags"][1] = 0
    with pytest.raises(tap.Interrupted, match="paused or stopped"):
        tap.PluginTap._check_playback(pause, RATE, 288)
    with pytest.raises(tap.Interrupted, match=r"-192 samples"):                            # back to bar 1 in the range
        tap.PluginTap._check_playback(_blocks_at(0, 96, 0), RATE, 288)
    assert tap.PluginTap._until_jump(_blocks_at(0, 96, 0), RATE, 96) == 192                # after the song: end of tail
