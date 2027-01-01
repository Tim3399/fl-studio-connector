"""fl.arrange(plan): a whole song on the playlist with as few clicks as possible.

FL's script API cannot place clips, but FL's own keys copy whole time ranges, on the same tracks. So every pattern
needs at most ONE click per playlist track: make_plan() searches the ranges (existing or just built) that can be
copied to fill the plan. A clip that shares its bars with clips that must not come along is clicked once as a helper
copy after the song's end, copied from there to all its places, and the helpers are deleted. FLLink Tap asks for all
clicks on one card, one after the other; FLLink sees each click in the saved file.
[Live untested, like the keys in sections.py. If FL does not take them as expected, FLLink undoes the step and asks
for the remaining clicks instead.]
"""
from __future__ import annotations

import itertools
import json
import math
import time
from collections import Counter, namedtuple
from contextlib import contextmanager

from . import score, sections
from .bridge import FLError
from .units import length_unit

E = 1e-3
AUDIO, AUTOMATION = 4, 5                         # midi.CT_AudioClip, CT_AutoClip

# item: ("pattern" | "channel", number); ok: a whole clip that may be copied for the plan
Clip = namedtuple("Clip", "bar track item bars ok", defaults=(1.0, True))
Click = namedtuple("Click", "bar track item helper")
Copy = namedtuple("Copy", "first last to clips")


def _key(bar: float, track, item) -> tuple:
    return (round(bar, 3), track, item)


# ---- the planner: pure, knows nothing of FL ----

def _reach(state: list[Clip], source: Clip, shift: float, todo: set) -> Copy | None:
    """The longest range from `source` on whose clips are all still missing `shift` bars later. The range cuts no
    clip: FL's time selection also takes clips that only reach into it."""
    first = math.floor(source.bar + E)
    if any(first - E < c.bar < source.bar - E or (c.bar < first - E and c.bar + c.bars > first + E) for c in state):
        first = source.bar
        if any(c.bar < first - E and c.bar + c.bars > first + E for c in state):
            return None
    picked, seen, end, best = 0, set(), first, None
    for c in state:
        if c.bar < first - E:
            continue
        if picked and c.bar >= end - E:
            best = (picked, end)
        k = _key(c.bar + shift, c.track, c.item)
        stop = max(end, c.bar + c.bars)
        if not c.ok or k in seen or k not in todo or stop - first > abs(shift) + E:
            break
        picked, end = picked + 1, stop
        seen.add(k)
    else:
        best = (picked, end) if picked else None
    return best and Copy(first, best[1], first + shift, best[0])


def cover(state: list[Clip], todo: set) -> tuple[list[Copy], list[tuple]]:
    """Copies that fill `todo` from `state`, from the song's start on, each as large as possible, so later sections
    are copied from earlier ones; and what no copy reaches."""
    state, todo, copies, left = sorted(state, key=lambda c: c.bar), set(todo), [], []
    while todo:
        bar, track, item = goal = min(todo, key=lambda k: (k[0], str(k[1]), k[2]))
        best = None
        for s in state:
            if s.ok and (s.track, s.item) == (track, item) and abs((bar - s.bar) - round(bar - s.bar)) < 2 * E:
                got = _reach(state, s, round(bar - s.bar), todo)      # FL pastes at whole bars
                if got and (best is None or got.clips > best.clips):
                    best = got
        if best is None:
            left.append(goal)
            todo.remove(goal)
            continue
        shift = best.to - best.first
        new = [c._replace(bar=c.bar + shift) for c in state if best.first - E <= c.bar < best.last - E]
        todo -= {_key(c.bar, c.track, c.item) for c in new}
        state = sorted(state + new, key=lambda c: c.bar)
        copies.append(best)
    return copies, left


def _helpers(pairs: dict, start: int, lengths: dict) -> list[tuple[Click, float]]:
    """One helper clip per (track, item), pairs that always play together side by side, the others in ranges of
    their own. pairs: {(track, item): (missing bars, alone)}."""
    groups: list[tuple] = []
    for pair, (bars, alone) in sorted(pairs.items(), key=lambda x: (x[1][0][0], str(x[0]))):
        shape = tuple(round(b - bars[0], 2) for b in bars)
        for g_shape, g_first, members in groups:
            off = bars[0] - g_first
            if not alone and g_shape == shape and off <= 16 and abs(off - round(off)) < 2 * E:
                members.append((pair, round(off)))
                break
        else:
            groups.append((None if alone else shape, bars[0], [(pair, 0)]))
    out = []
    for _, first, members in groups:
        begin, end = start + first % 1, start
        for (track, item), off in members:
            out.append((Click(round(begin + off, 4), track, item, True), lengths.get(item, 4)))
            end = max(end, begin + off + lengths.get(item, 4))
        start += 4 * math.ceil((end - start) / 4 - E)
    return out


def make_plan(state: list[Clip], todo: set, lengths: dict) -> tuple[list[Click], list[Copy]]:
    """The clicks (at most one per track and pattern, or per beat position inside the bar) and the copies that fill
    `todo`. lengths: bars per item, for clips that are not there yet."""
    ends = [c.bar + c.bars for c in state] + [b + lengths.get(i, 4) for b, _, i in todo]
    start = 4 * math.ceil((max(ends, default=1) - 1) / 4 - E) + 5         # a free bar group between song and helpers
    modes: dict[tuple, str] = {}
    direct: dict[tuple, float] = {}
    while True:
        helped = {}
        for (track, item, part), mode in modes.items():
            if mode != "direct":
                bars = sorted(b for b, t, i in todo if (t, i) == (track, item) and round(b % 1, 2) == part)
                helped[track, item, part] = (bars, mode == "alone")
        helpers = _helpers({(k[0], k[1:]): v for k, v in helped.items()}, start,
                           {k[1:]: lengths.get(k[1], 4) for k in helped})
        clicks = [Click(b, t, i, False) for (t, i, _), b in direct.items()]
        clicks += [Click(c.bar, c.track, c.item[0], True) for c, _ in helpers]
        now = state + [Clip(c.bar, c.track, c.item, lengths.get(c.item, 4)) for c in clicks]
        copies, left = cover(now, todo - {_key(c.bar, c.track, c.item) for c in clicks})
        if not left:
            return sorted(clicks, key=lambda c: (c.bar, str(c.track))), copies
        firsts: dict[tuple, float] = {}                    # `left` is in song order: click a clip where it first plays
        for bar, track, item in left:
            firsts.setdefault((track, item, round(bar % 1, 2)), bar)
        for pair, bar in firsts.items():
            if pair not in modes:
                modes[pair], direct[pair] = "direct", bar
            elif modes[pair] == "alone":
                raise FLError(f"FLLink found no way to copy {pair[1]} on track {pair[0]} to bar {bar:g}.")
            else:
                modes[pair] = "helper" if modes[pair] == "direct" else "alone"
                direct.pop(pair, None)


# ---- reading the plan and the project ----

def _entries(plan) -> list[tuple]:
    if not isinstance(plan, dict) or not plan:
        raise ValueError('plan={track: {pattern: bars}}, e.g. {"Drums": {"Drums Verse": [1, 9, 17], "Fill": 16}}')
    out = []
    for track, parts in plan.items():
        if not isinstance(parts, dict):
            raise ValueError(f"plan[{track!r}] must be {{pattern: bars}}, e.g. {{'Drums Verse': [1, 9]}}")
        for item, bars in parts.items():
            for bar in [bars] if isinstance(bars, (int, float)) else bars:
                if bar < 1:
                    raise ValueError(f"{item!r} on {track!r}: bars count from 1, not {bar}")
                out.append((track, item, float(bar)))
    return out


class _Job:
    def __init__(self, fl, plan, dry: bool, timeout: float | None):
        self.fl, self.timeout = fl, timeout or fl.ask_timeout
        entries = _entries(plan)
        raw = fl.bridge.call("link.project")
        self.names = {("pattern", i): n for i, n, _ in raw["patterns"]}
        self.names |= {("channel", i): n for i, n, _ in raw["channels"]}
        items = {ref: self._item(ref) for ref in dict.fromkeys(e[1] for e in entries)}
        tracks = {ref: self._find_track(ref, raw["playlist"]) for ref in dict.fromkeys(e[0] for e in entries)}
        if dry:
            from .playlist import arrangement
            clips = arrangement(fl)["clips"]
        else:                                              # everything in the plan is valid: now FL may change
            clips = sections._clips(fl)
            tracks = {ref: sections.ensure_track(fl, ref).index if t is None else t for ref, t in tracks.items()}
        self.tracks = {ref: ref if t is None else t for ref, t in tracks.items()}
        self.track_names = {t: n for t, n, _ in raw["playlist"]} | {t: r for r, t in self.tracks.items()
                                                                 if isinstance(r, str)}
        from .playlist import _source
        self.file = _source(fl, None)[0]
        self.song = score.read_flp(self.file)
        self.lengths, self.whole = {}, {}
        for item in items.values():
            self._measure(item, clips)
        self.reused = self._same_content(items)
        self.want = {}                                     # place -> places that count as filled
        for track, ref, bar in entries:
            t, item = self.tracks[track], items[ref]
            twin = self.reused.get(item, item)
            there = {_key(c.bar, c.track, c.item) for c in self.state(clips)}
            use = item if _key(bar, t, item) in there else twin
            self.want[_key(bar, t, use)] = (track, ref, bar)
        self.clips = clips

    def _item(self, ref) -> tuple:
        if isinstance(ref, int):
            return ("pattern", self.fl.pattern(ref).index)
        try:
            return ("pattern", self.fl.pattern(ref).index)
        except ValueError as unknown:                      # an audio or automation clip lies on the playlist by its channel
            hits = [k for k, n in self.names.items() if k[0] == "channel" and n.lower() == ref.lower()
                    and self.fl.bridge.call("channels.getChannelType", k[1], True) in (AUDIO, AUTOMATION)]
            if len(hits) != 1:
                raise unknown from None
            return hits[0]

    @staticmethod
    def _find_track(ref, rows) -> int | None:
        hits = [r[0] for r in rows if (r[0] == ref if isinstance(ref, int) else r[1].lower() == ref.lower())]
        if len(hits) > 1:
            raise FLError(f"{len(hits)} playlist tracks are named {ref!r}: {hits}. Rename one first.")
        if not hits and isinstance(ref, int):
            raise ValueError(f"FL's playlist has no track {ref}")
        return hits[0] if hits else None

    def _notes_end(self, item) -> tuple[float, float]:
        """(start of the last note, end of the last note) in bars from the pattern's start."""
        notes = self.song.patterns.get(item[1], {"notes": []})["notes"] if item[0] == "pattern" else []
        bar = self.song.beats_per_bar * self.song.ppq
        return (max((n[0] for n in notes), default=0) / bar, max((n[0] + n[2] for n in notes), default=0) / bar)

    def _measure(self, item, clips) -> None:
        """How long a new clip of `item` gets, and which existing length is the whole clip."""
        last, end = self._notes_end(item)
        have = Counter(c["bars"] for c in clips if (c.get(item[0]) == item[1]) and not c.get("cut_bars")
                       and not c.get("cut_unknown") and c["bars"] > last)
        self.whole[item] = max(have, key=lambda n: (have[n], n)) if have else None
        size = [self.whole[item] or 0, math.ceil(end - E)]
        if item[0] == "pattern":
            i = self.fl.info()
            size.append(self.fl.bridge.call("patterns.getPatternLength", item[1])
                        / (i["ppb"] / i["ppq"] * length_unit(self.fl)[0]))
        elif not have:
            size.append(64)                                # an audio clip of unknown length: leave plenty of room
        self.lengths[item] = max(*size, 0.25)

    def _same_content(self, items: dict) -> dict:
        """Patterns of the plan that hold exactly the notes and events of an earlier one: that one is placed instead
        (one idea, one pattern). Names that promise bars ("@ 17") keep their own pattern."""
        from .playlist import promised_bars
        first, out = {}, {}
        for item in items.values():
            p = self.song.patterns.get(item[1], {}) if item[0] == "pattern" else {}
            if not p.get("raw") or promised_bars(self.names.get(item, "")):
                continue
            length = self.fl.bridge.call("patterns.getPatternLength", item[1])
            twin = first.setdefault((p["raw"], p.get("events"), length), item)
            if twin != item:
                out[item] = twin
        return out

    def state(self, clips) -> list[Clip]:
        out = []
        for c in clips:
            item = ("pattern", c["pattern"]) if "pattern" in c else ("channel", c["channel"])
            whole = self.whole.get(item)
            ok = not c.get("cut_bars") and not c.get("cut_unknown") and (whole is None or abs(c["bars"] - whole) < E)
            out.append(Clip(c["bar"], c["track"], item, max(c["bars"], 0.01), ok))
        return out

    def missing(self, clips) -> set:
        return set(self.want) - {_key(c.bar, c.track, c.item) for c in self.state(clips)}

    def label(self, item) -> str:
        return self.names.get(item) or f"{item[0].title()} {item[1]}"

    def show(self, clicks, copies) -> dict:
        return {"clicks": [{"pattern": self.label(c.item), "track": self.track_names.get(c.track, f"Track {c.track}"),
                            "bar": c.bar, **({"helper": True} if c.helper else {})} for c in clicks],
                "copies": [{"bars": [c.first, c.last], "to": c.to, "clips": c.clips} for c in copies]}

    # ---- helpers after the song's end, remembered so that an interrupted run is cleaned up by the next one ----
    @property
    def _memo(self):
        return self.fl.bridge.folder / "arrange_helpers.json"

    def helpers(self, clips) -> list[dict]:
        try:
            memo = json.loads(self._memo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if memo.get("file") != str(self.file):
            return []
        keys = {(b, t, tuple(i)) for b, t, i in memo["clips"]} - set(self.want)
        return [c for c, s in zip(clips, self.state(clips)) if _key(s.bar, s.track, s.item) in keys]

    def remember(self, clicks, clips) -> None:
        keys = [_key(c.bar, c.track, c.item) for c in clicks if c.helper]
        keys += [_key(s.bar, s.track, s.item) for s in self.state(self.helpers(clips))]
        if keys:
            self._memo.write_text(json.dumps({"file": str(self.file), "clips": keys}), encoding="utf-8")

    def remove_helpers(self) -> None:
        clips = sections._clips(self.fl)
        mine = self.helpers(clips)
        if mine:
            first, last = min(c["bar"] for c in mine), max(c["bar"] + c["bars"] for c in mine)
            others = [c for c in clips if c not in mine and c["bar"] < last - E and c["bar"] + c["bars"] > math.floor(first) + E]
            try:
                if others:
                    raise sections.NotAsExpected("other clips lie between the helpers", True)
                sections.delete(self.fl, (math.floor(first), math.ceil(last - E)))
            except sections.NotAsExpected as e:
                if not e.undone:
                    raise
                where = ", ".join(f"'{c['name']}' on track {c['track']} at bar {c['bar']:g}" for c in mine)
                from . import tap
                sections.scroll_to(self.fl, first)
                tap.ask_until(self.fl, f"Delete FLLink's helper clips after the song's end (right-click each): {where}. "
                                       "FLLink sees it by itself.",
                              lambda: self.fl.info().get("unsaved") and not self.helpers(sections._clips(self.fl)),
                              self.timeout, every=2, what="deleting the helper clips")
        self._memo.unlink(missing_ok=True)

    # ---- the clicks, all on one card ----
    def ask(self, clicks, uses: Counter) -> None:
        from . import tap
        fl, b = self.fl, self.fl.bridge
        before = sections._clips(fl)

        def text(n, c, note=""):
            what = (f"pattern '{self.label(c.item)}' (FL has selected it)" if c.item[0] == "pattern" else
                    f"clip '{self.label(c.item)}' (drag it from the picker panel)")
            why = (f" This is a helper after the song's end; FLLink copies it to its {uses[c.track, c.item]} place(s) "
                   "and removes it." if c.helper else "")
            return (f"{note}Click {n} of {len(clicks)}: put {what} on track {c.track} ('{self.track_names.get(c.track)}') "
                    f"at bar {c.bar:g}, the marked bar, with one pencil click.{why}")
        # No click is asked for before aim() has selected the pattern: a click that comes first places the pattern that
        # was selected before, and FLLink then waits for one that never comes (the 5 s timeouts of slow Windows tests).
        with tap.busy(fl, "One moment: FLLink selects the pattern and marks the bar.", self.timeout, ask=True) as update:
            for n, c in enumerate(clicks, 1):
                goal = _key(c.bar, c.track, c.item)

                def aim(c=c):
                    ops = [("patterns.jumpToPattern", [c.item[1]])] if c.item[0] == "pattern" else []
                    b.batch([*ops, ("ui.showWindow", [sections.PLAYLIST]), ("ui.setFocused", [sections.PLAYLIST]),
                             ("transport.setSongPos", [fl._ticks(c.bar), 2]), ("arrangement.selectionClear", []),
                             ("arrangement.selectionSet", [fl._ticks(c.bar), fl._ticks(c.bar + 1), False, True, False])])
                    sections.scroll_to(fl, max(1, c.bar - 1), c.track)
                if goal in {_key(s.bar, s.track, s.item) for s in self.state(before)}:
                    continue                               # clicked ahead
                aim()
                update(text(n, c), self.timeout)
                end = time.monotonic() + self.timeout
                while True:
                    if fl.info().get("unsaved"):
                        now = sections._clips(fl)
                        if goal in {_key(s.bar, s.track, s.item) for s in self.state(now)}:
                            before = now
                            break
                        note = self._take_back(before, now, c)
                        if note:
                            aim()
                            update(text(n, c, note), self.timeout)
                            end = time.monotonic() + self.timeout
                        else:
                            before = now
                    if time.monotonic() >= end:
                        raise FLError(f"FLLink Tap asked for {self.timeout:g} s for click {n} of {len(clicks)} "
                                      f"({self.label(c.item)!r}, track {c.track}, bar {c.bar:g}) and it did not come. "
                                      f"{n - 1} click(s) are done and stay; run the same fl.arrange again and it goes "
                                      "on from there.")
                    time.sleep(fl.click_poll)
        b.call("arrangement.selectionClear")

    def _take_back(self, before, now, click) -> str:
        """Undo a click that put the asked item in the wrong place; "" if anything else happened."""
        old, new = Counter(map(sections._key, before)), Counter(map(sections._key, now))
        extra = list((new - old).elements())
        if old - new or len(extra) != 1:
            return ""
        track, bar, _, pattern, channel = extra[0]
        if (pattern if click.item[0] == "pattern" else channel) != click.item[1]:
            return ""
        self.fl.bridge.call("general.undoUp")
        time.sleep(self.fl.edit_wait)
        if Counter(map(sections._key, sections._clips(self.fl))) != old:
            raise FLError(f"{self.label(click.item)!r} was put on track {track} at bar {bar:g} instead of track "
                          f"{click.track}, bar {click.bar:g}, and FL's undo did not take it back. Check the playlist.")
        return f"That was track {track}, bar {bar:g}; FLLink took it back. "


def _copy(fl, c: Copy, clips: list[dict], broken: set) -> bool:
    """One copy with FL's keys; Ctrl+B if it goes right behind its source, else Ctrl+C / Ctrl+V. False: FL did not do
    what it should with either and everything is undone."""
    ways = [("paste", lambda: sections.copy(fl, (c.first, c.last), c.to))]
    gap = [x for x in clips if c.last - E <= x["bar"] < c.to - E]
    if c.to >= c.last - E and not gap:
        ways.insert(0, ("duplicate", lambda: sections.duplicate(fl, (c.first, c.to))))
    for name, way in ways:
        if name in broken:
            continue
        try:
            way()
            return True
        except sections.NotAsExpected as e:
            if not e.undone:
                raise
            broken.add(name)
    return False


@contextmanager
def _one_backup(fl):
    """The backup holds the project from before the first step, not from between two copies."""
    fl._backup = sections.backup(fl)
    try:
        yield
    finally:
        fl._backup = None
        fl.bridge.call("arrangement.selectionClear")       # the marked bar of a click that never came


def arrange(fl, plan: dict, dry: bool = False, timeout: float | None = None) -> dict:
    job = _Job(fl, plan, dry, timeout)
    todo = job.missing(job.clips)
    reused = {job.label(a): job.label(b) for a, b in job.reused.items()}
    if dry:
        shown = job.show(*make_plan(job.state(job.clips), todo, job.lengths))
        return {"dry": True, "clips": len(job.want), "already": len(job.want) - len(todo), **shown, "reused": reused}
    asked, copied, broken, start = [], [], set(), len(todo)
    clips = job.clips
    with _one_backup(fl), fl.busy(f"Arranging {start} clips on the playlist", keys=True):
        for _ in range(6):                                 # clicks, copies; again if FL did something else
            todo = job.missing(clips)
            if not todo:
                break
            if "paste" in broken:
                clicks, copies = sorted(Click(b, t, i, False) for b, t, i in todo), []
            else:
                clicks, copies = make_plan(job.state(clips), todo, job.lengths)
            if clicks:
                job.remember(clicks, clips)
                job.ask(clicks, Counter((t, i) for _, t, i in todo))
                asked += clicks
            else:
                for c in copies:
                    if not _copy(fl, c, clips, broken):
                        break
                    copied.append(c)
                    clips = sections._clips(fl)
            clips = sections._clips(fl)
            for item in job.lengths:
                job._measure(item, clips)                  # the real lengths of the clips just placed
        job.remove_helpers()
    clips = sections._clips(fl)
    todo = job.missing(clips)
    if todo:
        raise FLError(f"{len(todo)} of {len(job.want)} clips are not on the playlist: "
                      f"{[(job.label(i), t, b) for b, t, i in sorted(todo)][:10]} (name, track, bar). "
                      "Run the same fl.arrange again; it goes on with what is missing.")
    log = getattr(fl, "changes", None)
    if log and start:
        log.record([("playlist.arrange", [start, len(asked), len(copied)])])
    state = job.state(clips)
    planned = {k[1] for k in job.want}
    extra = [{"name": c["name"], "track": c["track"], "bar": c["bar"]} for c, s in zip(clips, state)
             if s.track in planned and _key(s.bar, s.track, s.item) not in job.want]
    problems = []
    for t in sorted(planned):
        row = sorted((c for c in clips if c["track"] == t), key=lambda c: c["bar"])
        problems += [f"Track {t}: {x['name']!r} at bar {x['bar']:g} overlaps {y['name']!r} at bar {y['bar']:g}."
                     for x, y in itertools.pairwise(row) if y["bar"] < x["bar"] + x["bars"] - E]
    return {"ok": not problems, "clips": len(job.want), "already": len(job.want) - start, "clicks": len(asked),
            "copies": len(copied), "reused": reused, "not_in_plan": extra, "problems": problems}
