"""Colour, name and sort mixer tracks, playlist tracks and channels by instrument group (fl.style()).

One theme, "system": the dark-appearance system colours of Apple's Human Interface Guidelines
(https://developer.apple.com/design/human-interface-guidelines/color, "System colors", Default (dark)).
Colour is never the only cue (HIG Accessibility, "Convey information with more than color alone"): every styled name
starts with a two-letter group tag, and the mixer is sorted by group.

FL's script API has no call that moves a track. The mixer is sorted with FL's own shortcut Alt/Opt+Left/Right
(moves the selected mixer track), pressed only while FL has the keyboard; plug-ins, sends and channel links move
with the track. Playlist tracks can only be reordered by hand (Shift+mouse wheel), so they are coloured and named only.
"""
from __future__ import annotations

import re
import time

from .. import hotkey

# key, tag, label, HIG system colour (Default dark), keywords. The order is the mixer order after sorting.
GROUPS: list[tuple[str, str, str, int, tuple[str, ...]]] = [
    ("drums", "DR", "Drums", 0xFF4245,       # Red
     ("drum", "drums", "kick", "kik", "bd", "snare", "snr", "sd", "clap", "hat", "hats", "hh", "hihat", "oh", "ch",
      "cymbal", "crash", "ride", "tom", "toms", "perc", "percussion", "shaker", "tamb", "tambourine", "rim", "break",
      "conga", "bongo", "cowbell", "snap", "top", "tops")),
    ("bass", "BA", "Bass", 0xDB34F2,         # Purple
     ("bass", "sub", "808", "reese", "bassline")),
    ("keys", "KY", "Keys", 0x0091FF,         # Blue
     ("piano", "keys", "key", "rhodes", "organ", "epiano", "ep", "wurli", "clav", "chord", "chords", "grand")),
    ("synth", "SY", "Synth/Lead", 0xFFD600,  # Yellow
     ("lead", "synth", "pluck", "arp", "saw", "bell", "bells", "seq", "stab", "sytrus", "serum", "vital", "harmor",
      "massive", "sylenth", "flute", "brass", "horn", "horns", "sax", "trumpet")),
    ("pads", "PD", "Pads", 0x00DAC3,         # Mint
     ("pad", "pads", "string", "strings", "atmo", "atmos", "ambient", "ambience", "drone", "texture", "orchestra",
      "violin", "cello", "viola")),
    ("guitar", "GT", "Guitar", 0xB78A66,     # Brown
     ("guitar", "gtr", "git", "acoustic", "uke", "ukulele")),
    ("vocals", "VX", "Vocals", 0xFF375F,     # Pink
     ("vocal", "vocals", "vox", "voc", "voice", "adlib", "adlibs", "bgv", "backing", "harmony", "harmonies", "rap",
      "singer", "gesang", "stimme", "chant", "hook", "dub", "double", "dbl", "duet", "spoken", "verse", "chorus",
      "choir")),
    ("fx", "FX", "FX", 0x30D158,             # Green
     ("fx", "sfx", "riser", "rise", "sweep", "impact", "uplifter", "downlifter", "noise", "whoosh", "transition",
      "reverse", "rev", "fall", "boom", "foley")),
    ("returns", "RT", "Returns/Bus", 0x8E8E93,  # Gray
     ("reverb", "verb", "delay", "bus", "return", "send", "aux", "group", "parallel", "room", "hall", "plate",
      "echo", "sidechain", "sc")),
]
THEME = "system"
_BY_KEY = {g[0]: g for g in GROUPS}
_BY_TAG = {g[1]: g[0] for g in GROUPS}
_TAG = re.compile(rf"^({'|'.join(_BY_TAG)}) ")


def theme() -> dict:
    """The colour theme: group -> tag, label, colour and keywords, in mixer order."""
    return {"name": THEME, "source": "Apple HIG, Color > System colors, Default (dark)",
            "groups": [{"group": k, "tag": t, "label": lab, "color": f"#{c:06x}", "keywords": list(kw)}
                       for k, t, lab, c, kw in GROUPS]}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+|\d+", text.casefold())


def classify(*names: str) -> str | None:
    """Group for the given names, the first one counting most (track name before channels before plug-ins):
    the keywords, else an existing tag (so a rerun of fl.style() corrects an earlier wrong tag). In "Group | Detail" names the part before "|" decides ("Kick | 808" is
    drums, "Hook | Lead" vocals); the whole name only counts when that part names no instrument ("Bus | Drums").
    On a tie the later word wins, as names end in the instrument ("Lead Vox", "Synth Bass", "Bass Guitar").
    Returns/bus words only decide when no instrument word does ("Vocal Reverb" stays with the vocals)."""
    for name in names:
        base = _base(name)
        head = _keywords(base.split("|", 1)[0]) if "|" in base else None
        if head and head != "returns":
            return head
        if group := _keywords(base):
            return group
    for name in names:                      # a tag only decides when the words do not: a rerun corrects old guesses
        if m := _TAG.match(name or ""):
            return _BY_TAG[m[1]]
    return None


def _keywords(text: str) -> str | None:
    words = _words(text)
    if words:
        hits = {}
        for key, _, _, _, keywords in GROUPS:
            at = [i for i, w in enumerate(words) for k in keywords if w == k or (len(k) >= 4 and w.startswith(k))]
            if at:
                hits[key] = (len(at), max(at))
        instrument = {k: n for k, n in hits.items() if k != "returns"}
        if instrument:
            return max(instrument, key=instrument.get)
        if hits:
            return "returns"
    return None


def _base(name: str) -> str:
    return _TAG.sub("", name or "").strip()


def styled_name(group: str, name: str) -> str:
    return f"{_BY_KEY[group][1]} {_base(name)}".strip()


def _default_mixer_name(name: str, index: int) -> bool:
    return name in (f"Insert {index}", f"Track {index}", "")


def plan(fl, rename: bool = True, sort: bool = True, groups: dict | None = None) -> dict:
    """What fl.style() would change, without changing anything."""
    groups = {k.casefold(): v for k, v in (groups or {}).items()}
    for v in groups.values():
        if v is not None and v not in _BY_KEY:
            raise ValueError(f"Group {v!r}: allowed are {list(_BY_KEY)} or None")
    rows = [r for r in fl.scan() if r["index"] != 0]
    receives = {d for r in fl.scan() for d, _ in r["sends"]}
    mixer, by_index = [], {}
    for r in rows:
        name, chans = r["name"], r.get("channels", [])
        if name.casefold() in groups:
            g = groups[name.casefold()]
        else:
            g = classify(name, *chans, *(s["plugin"] for s in r["fx"]))
            if g is None and not chans and r["index"] in receives:
                g = "returns"                   # fed only by sends: a return or bus
        base = chans[0] if _default_mixer_name(name, r["index"]) and chans else name
        new = styled_name(g, base) if g and rename else name
        row = {"index": r["index"], "name": name, "group": g, "new_name": new,
               "color": f"#{_BY_KEY[g][3]:06x}" if g else None, "channels": chans}
        mixer.append(row)
        by_index[r["index"]] = row
    labels = fl.bridge.call("link.project")
    targets = dict(map(tuple, fl.bridge.call("link.targets")))
    channels = []
    for i, name, _ in labels["channels"]:
        g = groups.get(name.casefold()) if name.casefold() in groups else \
            (by_index.get(targets.get(i), {}).get("group") or classify(name))
        if g:
            channels.append({"index": i, "name": name, "group": g, "color": f"#{_BY_KEY[g][3]:06x}"})
    playlist = []
    for i, name, _ in labels["playlist"]:
        if name == f"Track {i}":
            continue
        g = groups[name.casefold()] if name.casefold() in groups else classify(name)
        if g:
            playlist.append({"index": i, "name": name, "group": g, "new_name": styled_name(g, name) if rename else name,
                             "color": f"#{_BY_KEY[g][3]:06x}"})
    rank = {k: n for n, k in enumerate(_BY_KEY)}
    rank[None] = rank["returns"] - 0.5          # unknown tracks go just before the returns
    order = [r["index"] for r in sorted(mixer, key=lambda r: (rank[r["group"]], r["index"]))]
    notes = ["Playlist tracks keep their order: FL has no script call or shortcut that moves them (Shift+mouse wheel by hand)."]
    unknown = [r["name"] for r in mixer if not r["group"]]
    if unknown:
        notes.append(f"No group for {unknown}: left as they are. Pass groups={{name: group}} to decide.")
    return {"theme": THEME, "mixer": mixer, "channels": channels, "playlist": playlist,
            "order": order if sort else None, "notes": notes}


class StyleCommands:
    """Mixed into FL."""
    move_mixer_keys = staticmethod(hotkey.move_mixer_track)
    move_wait = 3.0

    def theme(self) -> dict:
        """The colour theme fl.style() uses: groups with tag, colour and keywords."""
        return theme()

    def style(self, apply: bool = False, rename: bool = True, sort: bool = True, groups: dict | None = None) -> dict:
        """Colour, name and sort the project by instrument group (Drums, Bass, Keys, Synth/Lead, Pads, Guitar, Vocals,
        FX, Returns/Bus) in the HIG "system" theme. Mixer tracks get colour, tag and order; channels the colour of their
        mixer track; named playlist tracks colour and tag. apply=False (default) only returns the plan.
        groups={"Lead Synth": "synth", "Weird": None} overrides the guess; None leaves a track alone.
        Sorting presses FL's Alt/Opt+arrow shortcut and needs FL to have the keyboard; returns "moves" for
        fl.unsort_mixer(). After sorting a snapshot is taken: undo with fl.restore(result["snapshot"]) (colours and
        names) first, then fl.unsort_mixer(result["moves"]) (order). Older snapshots no longer fit a sorted mixer."""
        p = plan(self, rename=rename, sort=sort, groups=groups)
        if not apply:
            return p
        if sort:
            p["moves"] = self.sort_mixer(p["order"])
            if p["moves"]:
                p = {**plan(self, rename=rename, sort=sort, groups=groups), "moves": p["moves"]}
        p["snapshot"] = time.strftime("before-style-%Y%m%d-%H%M%S-") + f"{time.time_ns() // 1000 % 1000000:06d}"
        self.snapshot(p["snapshot"])
        ops = []
        for r in p["mixer"]:
            if r["group"]:
                ops += [("mixer.setTrackColor", [r["index"], int(r["color"][1:], 16)])]
                if r["new_name"] != r["name"]:
                    ops.append(("mixer.setTrackName", [r["index"], r["new_name"]]))
        for r in p["channels"]:
            ops.append(("channels.setChannelColor", [r["index"], int(r["color"][1:], 16), True]))
        for r in p["playlist"]:
            ops.append(("playlist.setTrackColor", [r["index"], int(r["color"][1:], 16)]))
            if r["new_name"] != r["name"]:
                ops.append(("playlist.setTrackName", [r["index"], r["new_name"]]))
        for at in range(0, len(ops), 64):
            self.bridge.batch(ops[at: at + 64])
        p["changed"] = len(ops)
        return p

    # ---- moving mixer tracks ----
    def _signature(self, index: int) -> tuple:
        t = self.bridge.call("link.track", index)
        return t["name"], t["color"], tuple(s["plugin"] for s in t["fx"])

    def move_mixer_track(self, src: int, dst: int) -> None:
        """Move mixer track src to position dst with FL's Alt/Opt+arrow shortcut; the tracks between shift by one.
        Checks afterwards that the track arrived. Raises FLError if FL did not have the keyboard."""
        from ..bridge import FLError
        if src == dst:
            return
        if 0 in (src, dst):
            raise ValueError("The master (0) stays where it is")
        want = self._signature(src)
        self.bridge.batch([("ui.showWindow", [0]), ("ui.setFocused", [0]), ("mixer.setTrackNumber", [src, 1])])
        from ..tap import focus_for_keys
        focus_for_keys(self, 0, what="Alt+arrow (moving a mixer track)")   # TR: FLLink Tap kept the keyboard
        at = src
        for _ in range(3):
            if not self.move_mixer_keys(dst - at):
                raise FLError("FL did not have the keyboard: mixer tracks can only be moved with FL's shortcut Alt+arrow. "
                              "Bring FL to the front and try again.")
            end = time.time() + self.move_wait
            while time.time() < end:
                if self._signature(dst) == want:
                    self.changes.record([("mixer.moveTrack (Alt+arrow)", [src, dst])])
                    return
                time.sleep(0.1)
            lo, hi = sorted((src, dst))
            found = [i for i in range(lo, hi + 1) if self._signature(i) == want]
            if not found:
                break
            at = found[0]
            self.bridge.call("mixer.setTrackNumber", at, 1)
        raise FLError(f"Mixer track {want[0]!r} did not arrive at position {dst}")

    def sort_mixer(self, order: list) -> list[list[int]]:
        """Put these mixer tracks (indices or names) at positions 1, 2, 3 ... in this order; other tracks move behind.
        Returns the moves [[from, to], ...]; fl.unsort_mixer(moves) puts everything back."""
        idx = [self.track(t).index if not isinstance(t, int) else t for t in order]
        if 0 in idx or len(set(idx)) != len(idx):
            raise ValueError("order: every track once, without the master")
        with self.busy("Sorting the mixer (Alt+arrow)", seconds=1.5 * len(idx), keys=True):
            return self._sort_mixer(idx)

    def _sort_mixer(self, idx: list[int]) -> list[list[int]]:
        pos = {t: t for t in idx}               # track (by original index) -> where it is now
        moves = []
        for p, t in enumerate(idx, start=1):
            q = pos[t]
            if q != p:
                self.move_mixer_track(q, p)
                moves.append([q, p])
                for other, at in pos.items():       # tracks between p and q shift right by one
                    if p <= at < q:
                        pos[other] = at + 1
                pos[t] = p
        return moves

    def unsort_mixer(self, moves: list) -> None:
        """Undo sort_mixer() or style(): the moves backwards."""
        with self.busy("Restoring the mixer order (Alt+arrow)", seconds=1.5 * len(moves), keys=True):
            for src, dst in reversed(moves):
                self.move_mixer_track(dst, src)
