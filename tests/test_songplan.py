"""fl.arrange(plan): fewest clicks, the rest copied with FL's keys, checked in the saved file."""
import random
import re
import threading
import time

import flp_maker
import pytest
from test_fllink import fake  # noqa: F401 - the fixture
from test_playlist import BAR, edits  # noqa: F401 - the fixture
from fllink import songplan
from fllink.bridge import FLError
from fllink.songplan import Clip, _key, make_plan

A, B, C, D = (("pattern", n) for n in (1, 2, 3, 4))


def play(state, todo, clicks, copies):
    """Run a plan on a model playlist where a copy takes every clip that reaches into its range."""
    now = [*state, *(Clip(c.bar, c.track, c.item, 2) for c in clicks)]
    for c in copies:
        took = [x for x in now if x.bar < c.last - 1e-3 and x.bar + x.bars > c.first + 1e-3]
        assert took and all(x.bar >= c.first - 1e-3 and x.bar + x.bars <= c.last + 1e-3 for x in took)
        now += [x._replace(bar=x.bar + c.to - c.first) for x in took]
    keys = [_key(x.bar, x.track, x.item) for x in now]
    assert len(keys) == len(set(keys))                           # nothing twice
    helpers = {_key(c.bar, c.track, c.item) for c in clicks if c.helper}
    assert set(keys) - helpers == todo | {_key(x.bar, x.track, x.item) for x in state}


def test_equal_sections_need_one_click_per_pattern_and_no_helper():
    todo = {_key(b, t, i) for b in (1, 9, 17, 25) for t, i in ((1, A), (2, B), (3, C))}
    clicks, copies = make_plan([], todo, dict.fromkeys((A, B, C), 2))
    assert len(clicks) == 3 and not any(c.helper for c in clicks) and len(copies) <= 3
    play([], todo, clicks, copies)


def test_clips_that_never_stand_alone_get_a_helper():
    todo = {_key(1, 1, A), _key(9, 1, A), _key(1, 2, B), _key(17, 2, B)}
    clicks, copies = make_plan([], todo, {A: 2, B: 2})
    assert len(clicks) == 2 and any(c.helper and c.bar > 18 for c in clicks)
    play([], todo, clicks, copies)


def test_existing_sections_are_copied_without_any_click():
    state = [Clip(1, 1, A, 2), Clip(3, 2, B, 2)]
    todo = {_key(9, 1, A), _key(11, 2, B)}
    clicks, copies = make_plan(state, todo, {A: 2, B: 2})
    assert not clicks and len(copies) == 1
    long = [*state, Clip(1, 5, ("channel", 7), 40)]             # a vocal over the whole song: no range is clean
    clicks, copies = make_plan(long, todo, {A: 2, B: 2})
    assert clicks and all(c.bar > 41 for c in clicks if c.helper)
    play(long, todo, clicks, copies)


def test_random_songs_never_need_more_than_one_click_per_pattern_and_track():
    rnd = random.Random(3)                                       # noqa: S311 - test songs, not security
    for _ in range(150):
        pairs = [(rnd.randint(1, 4), rnd.choice((A, B, C, D))) for _ in range(rnd.randint(1, 6))]
        todo = {_key(b, t, i) for t, i in pairs for b in rnd.sample(range(1, 40, 2), rnd.randint(1, 7))}
        state = [Clip(b, 9, D, rnd.choice((2, 30))) for b in rnd.sample(range(1, 40, 2), rnd.randint(0, 2))]
        clicks, copies = make_plan(state, todo, dict.fromkeys((A, B, C, D), 2))
        assert len(clicks) <= len(set(pairs))
        play(state, todo, clicks, copies)


def test_places_inside_a_bar_are_copied_from_the_same_beat():
    todo = {_key(b, 1, A) for b in (1, 4.5, 8.5, 9)}
    clicks, copies = make_plan([], todo, {A: 0.5})
    assert len(clicks) == 2 and all(float(c.to - c.first).is_integer() for c in copies)


# ---- the whole way on the simulated FL ----

@pytest.fixture
def user(edits):  # noqa: F811 - pytest fixture
    """A user who follows FLLink Tap's card: reads track and bar from it and clicks there."""
    f, stop = edits, threading.Event()
    f.fl.ask_timeout, f.fl.click_poll, f.changed = 5, 0.01, 1
    f.clicks, f.miss, f.lazy = [], 0, False

    def watch():
        from fllink import tap
        seen = None
        while not stop.is_set():
            try:
                card = dict(tap._busy or {})
            except RuntimeError:                              # FLLink changed the card while it was copied: look again
                continue
            m = re.search(r"on track (\d+) .*? at bar ([\d.]+)", card.get("reason", "")) if card.get("ask") else None
            if m and card["reason"] != seen and not f.lazy:
                seen, track, bar = card["reason"], int(m[1]), float(m[2])
                time.sleep(0.03)
                if f.miss:
                    f.miss, track = f.miss - 1, track + 1
                f.pl_undo.append(list(f.pl_clips))
                f.pl_clips = [*f.pl_clips, (round((bar - 1) * BAR), f.pattern, 2 * BAR, track)]
                f.clicks.append((f.pattern, track, bar))
            time.sleep(0.01)
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    yield f
    stop.set()
    t.join(2)


def where(f):
    return sorted(((c[0] / BAR + 1), c[3], c[1]) for c in f.pl_clips)


PLAN = {"Drums": {"Drums": [1, 9, 17], "Fill": 7}, "Low": {"Bass": [1, 17]}}


def test_arrange_builds_the_song_and_removes_its_helpers(user):
    user.pl_clips = []
    dry = user.fl.arrange(PLAN, dry=True)
    assert dry["dry"] and dry["clips"] == 6 and not user.pl_clips and "Low" not in user.pl.values()
    r = user.fl.arrange(PLAN)
    drums, low = (next(i for i, n in user.pl.items() if n == name) for name in ("Drums", "Low"))
    assert where(user) == sorted([(1, drums, 1), (9, drums, 1), (17, drums, 1), (7, drums, 3), (1, low, 2),
                                  (17, low, 2)])
    assert r["ok"] and r["clicks"] == len(user.clicks) == len(dry["clicks"]) == 3 and not r["not_in_plan"]
    assert not (user.fl.bridge.folder / "arrange_helpers.json").exists()
    again = user.fl.arrange(PLAN)
    assert again["already"] == 6 and again["clicks"] == again["copies"] == 0


def test_a_click_on_the_wrong_track_is_taken_back(user):
    user.pl_clips, user.miss = [], 1
    r = user.fl.arrange({3: {"Bass": [5, 13]}})
    assert r["clicks"] == 1 and len(user.clicks) == 2 and where(user) == [(5, 3, 2), (13, 3, 2)]


def test_a_paste_that_lands_bars_off_is_corrected_once(user):
    user.view_off = 1                                             # FL counts the left edge from 0
    user.pl_clips = [(0, 1, 2 * BAR, 1), (4 * BAR, 2, 2 * BAR, 2)]
    user.fl.copy_bars((1, 3), to=17)
    assert (17, 1, 1) in where(user) and len(user.pl_clips) == 3 and user.fl._paste_shift == -1
    pastes = len([e for e in user.log if e[:2] == ("edit", "paste")])
    user.fl.copy_bars((1, 3), to=33)
    assert len([e for e in user.log if e[:2] == ("edit", "paste")]) == pastes + 1


def test_without_working_keys_the_user_is_asked_for_the_rest(user, monkeypatch):
    def dead(action):
        user.pl_undo.append(list(user.pl_clips))                  # FL takes the key and nothing changes
        return True
    monkeypatch.setattr("fllink.sections.platform.press_edit", dead)
    user.pl_clips = []
    r = user.fl.arrange({3: {"Bass": [5, 13, 21]}})
    assert r["clicks"] == 3 and r["copies"] == 0 and where(user) == [(5, 3, 2), (13, 3, 2), (21, 3, 2)]


def test_an_interrupted_run_goes_on_and_cleans_up(user):
    user.pl_clips, user.lazy, user.fl.ask_timeout = [], True, 0.2
    plan = {1: {"Drums": [1, 9]}, 2: {"Bass": [1, 17]}}
    with pytest.raises(FLError, match=r"click 1 of 2.*run the same fl.arrange again"):
        user.fl.arrange(plan)
    helper = songplan.json.loads((user.fl.bridge.folder / "arrange_helpers.json").read_text())["clips"][0]
    user.pl_clips = [(round((helper[0] - 1) * BAR), helper[2][1], 2 * BAR, helper[1])]
    user.lazy, user.fl.ask_timeout = False, 5
    assert user.fl.arrange(plan)["clicks"] == 1
    assert where(user) == [(1, 1, 1), (1, 2, 2), (9, 1, 1), (17, 2, 2)]


def test_patterns_with_the_same_content_are_placed_as_one(user):
    notes = [flp_maker.note(0, 0, 96, 60)]
    user.flp_patterns = {1: ("Drums", notes), 2: ("Bass", list(notes)), 3: ("Fill", [])}
    user.pl_clips = []
    r = user.fl.arrange({3: {"Drums": 1, "Bass": 9}})
    assert r["reused"] == {"Bass": "Drums"} and where(user) == [(1, 3, 1), (9, 3, 1)] and r["clicks"] == 1


def test_a_wrong_plan_changes_nothing(user):
    before = list(user.pl_clips)
    for plan in ({}, {"New": {"Nope": 1}}, {"New": {"Drums": 0}}, {"New": [1]}, {999: {"Drums": 1}}):
        with pytest.raises(ValueError):
            user.fl.arrange(plan)
    assert user.pl_clips == before and "New" not in user.pl.values()


def test_no_click_is_asked_for_before_the_pattern_is_selected(user, monkeypatch):
    """A slow FL: the card came first, so a quick click placed the old pattern and FLLink waited for nothing. That was
    the 5 s timeout of three tests here on Windows."""
    for name in ("call", "batch"):
        real = getattr(user.fl.bridge, name)
        monkeypatch.setattr(user.fl.bridge, name, lambda *a, _real=real, **k: (time.sleep(.02), _real(*a, **k))[1])
    user.pl_clips, user.pattern = [], 1
    assert user.fl.arrange({3: {"Bass": [5]}})["clicks"] == 1 and user.clicks == [(2, 3, 5)]
