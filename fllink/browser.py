"""FL's browser and new channels from it.

FL's script API cannot create a channel or load a plug-in, sample or preset file. What works (Astra, live on Windows,
FL 2026, 20 Dec 2026): clone a channel with Alt+C, select the clone, show its editor, find the item in FL's browser
and press Enter there; FL replaces the selected channel with the item. Enter once hit another channel, so every step
is checked: the whole channel list before and after, and FLLink stops at the first channel that changed by mistake.
"""
from __future__ import annotations

import time
from pathlib import Path

from .bridge import FLError
from .platforms import current as platform

BROWSER, RACK = 4, 1                    # ui.showWindow numbers
FOLDER = -100                           # getFocusedNodeFileType: folders and collections are <= -100
CLOUD = (-121, 13)                      # TR: the folder "FL CLOUD" and its samples (they preview when selected)
NEXT, PREV, TAB_RIGHT, TAB_LEFT = 41, 40, 43, 42
# FL 26.1.6 (TR): the tabs are ALL, PROJECT, PLUGINS, PRESETS, SOUNDS, STARRED from left to right, and
# ui.navigateBrowserTabs does NOT wrap: right from SOUNDS stays on STARRED, left from PROJECT stays on ALL. It returns
# the new tab's name. Tim: FLLink never goes into STARRED, and if the browser is there, FLLink gets it out. So FLLink
# only steps LEFT, which reaches ALL from every tab and passes STARRED never (only a start there leaves it).


SEARCH_WAIT = 6.0   # most seconds FL may take to select its first search hit (TR: 2 s in a tiny project); a hit ends it
CLONE_WAIT = 4.0    # most seconds until FL shows the clone after Alt+C; pressing again too early makes two
UNDO_WAIT, UNDO_STEPS = 2.0, 2   # after a failed load: seconds per undo step until FL's list shows it, steps
LOAD_WAIT = 20.0    # most seconds until the channel shows what Enter loaded; big plug-ins take long
ENTER_AGAIN = 5.0   # nothing changed for so long: check everything again and press Enter once more
LIMIT = 30.0     # seconds one find() may take (Tim: walking took far too long)
# Walking the tab ALL passes samples, and FL previews every sample it selects: loud, and slow (Tim, 24 Dec 2026). So
# samples and presets come only from FL's search; a walk through ALL happens only when asked for (walk=True).


def check_keys() -> bool:
    """Whether this job may press keys (the user allowed it in FLLink Tap); no card here."""
    from . import tap
    return not tap.ASK_INPUT or tap._input["ok"]


def _cache_file():
    from .paths import session_dir
    return session_dir() / "browser-cache.json"


def _cache() -> dict:
    import json
    try:
        return json.loads(_cache_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _remember(key: str, steps: int) -> None:
    import json
    data = _cache()
    data[key] = steps
    try:
        _cache_file().write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass                                                      # only a shortcut


def _kind(name: str, midi_file: str | None = None) -> str:
    """"plugin", "sample:<where on disk>", "sample" or "other" (a preset, or not known): which way find() goes.
    A sample never goes to the tab PLUGINS (TR: 440 steps there for "909 Ride.wav")."""
    from . import plugindb
    stem, ext = (name.rsplit(".", 1)[0], "." + name.rsplit(".", 1)[1].lower()) if "." in name else (name, "")
    if ext == ".fst":
        return "plugin"
    if ext and ext not in plugindb.SOUND:
        return "other"
    try:
        known = {_plain(n) for n in [*plugindb.instruments(), *plugindb.effects()]}
    except OSError:
        known = set()
    if not ext and _plain(stem) in known:
        return "plugin"
    try:
        hits = [h for h in plugindb.samples(midi_file, stem, limit=50)
                if _plain(Path(h["file"]).stem) == _plain(stem)]
    except OSError:
        hits = []
    if ext:
        hits = [h for h in hits if Path(h["file"]).suffix.lower() == ext]
    _files[name] = [Path(h["file"]) for h in hits]
    if hits:
        return "sample:" + str(Path(hits[0]["file"]).parent)
    return "sample" if ext else "plugin"                          # no extension, not on disk: try PLUGINS first


_files: dict = {}         # name -> sample files on disk with that name, from the last _kind()


def _plain(text: str) -> str:
    """Lower case without spaces and punctuation: "3x Osc" and "3xOsc" are the same item (TR)."""
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _same(caption: str, name: str) -> bool:
    a, b = caption.strip(), name.strip()
    return _plain(a) == _plain(b) or _plain(a.rsplit(".", 1)[0]) == _plain(b) or _plain(a) == _plain(b.rsplit(".", 1)[0])


def _split(item: str) -> tuple[str | None, str]:
    *folders, name = [p for p in item.replace("\\", "/").split("/") if p]
    return (folders[-1] if folders else None), name


_open: list = []          # a Browser whose search text may still be in FL's field; after_job() clears it


def after_job() -> None:
    """End of every job (connector, MCP): clear FLLink's search in FL's browser and put the user's tab back, also
    after an error (TR: "3x Osc" stayed and filtered every tab). Never raises."""
    while _open:
        b = _open.pop()
        try:
            b.restore_tab()
        except Exception as e:                                    # FL gone: nothing to clear
            print(f"FLLink: could not clear FL's browser search: {e}")


class Browser:
    """fl.browser: read and walk FL's browser."""

    def __init__(self, fl):
        self.fl = fl

    def selected(self) -> tuple[str, int]:
        """(caption, file type) of the item selected in FL's browser; ("", -1) when nothing is."""
        got = self.fl.bridge.batch([("ui.getFocusedNodeCaption", []), ("ui.getFocusedNodeFileType", [])])
        return got[0] or "", got[1]

    def focus(self) -> None:
        self.fl.bridge.batch([("ui.showWindow", [BROWSER]), ("ui.setFocused", [BROWSER])])

    def awake(self, tries: int = 6) -> bool:
        """Does the browser name a selected item? FL answers ('', -1) while another window has the focus (TR: after
        Enter; Tim, 26 Dec 2026: ALL was open and full, but FLLink Tap's window was in front) or while the list has no
        selection. So: focus the browser, read, and only then move one line. Moving opens and closes nothing."""
        for n in range(tries):
            self.focus()
            time.sleep(0.15)
            if self.selected() != ("", -1):
                return True
            self.fl.bridge.call("ui.navigateBrowser", NEXT if n % 2 == 0 else PREV, False)
            if self.selected() != ("", -1):
                return True
        return False

    def to_all_tab(self) -> bool:
        """Go to the browser tab "ALL" by stepping LEFT only (TR: going right ended in STARRED, Tim's bug). Remembers
        how many steps it took, so restore_tab() can go back; False if no tab is called "ALL"."""
        seen: list[str] = []
        for _ in range(10):
            name = self.fl.bridge.call("ui.navigateBrowserTabs", TAB_LEFT) or ""
            seen.append(name)
            if _plain(name) == "all":
                # from ALL itself the first step also says ALL: then (and from PROJECT) FLLink cannot tell, and stays
                if not getattr(self, "_moved", False):           # the first call of a job counts, not later ones
                    self._moved = True
                    self._back = len(seen) if len(seen) > 1 else 0
                    if _plain(seen[0]) == "sounds":              # it started in STARRED (right of SOUNDS): back to
                        self._back -= 1                          # SOUNDS only, never into STARRED again (Tim)
                self._offset = 0
                return True
            if len(seen) > 1 and name == seen[-2]:               # it no longer moves and is not ALL
                return False
        return False

    def restore_tab(self) -> str:
        """Back to the tab the browser showed before to_all_tab(), but never STARRED (Tim); returns the tab FL names.
        Called after every browser step, also after a failure. Clears FLLink's search first: it filters every tab."""
        self.clear_search()
        if not getattr(self, "_moved", False):
            return ""
        b = self.fl.bridge
        name = ""
        steps = getattr(self, "_back", 0) - getattr(self, "_offset", 0)
        for _ in range(abs(steps)):
            nxt = b.call("ui.navigateBrowserTabs", TAB_RIGHT if steps > 0 else TAB_LEFT) or ""
            if _plain(nxt) == "starred":                         # should not happen; never leave it there
                name = b.call("ui.navigateBrowserTabs", TAB_LEFT) or ""
                break
            name = nxt
        self._back = self._offset = 0
        self._moved = False
        return name

    def to_tab(self, tab: str) -> bool:
        """Go to the tab FL names `tab` (e.g. "PLUGINS"): to ALL first, then right step by step, checked by name,
        never into STARRED (Tim). False if FL has no such tab."""
        if not self.to_all_tab():
            return False
        if _plain(tab) == "all":
            return True
        for _ in range(4):
            name = self.fl.bridge.call("ui.navigateBrowserTabs", TAB_RIGHT) or ""
            if _plain(name) == "starred":                        # passed it: out again at once
                self.fl.bridge.call("ui.navigateBrowserTabs", TAB_LEFT)
                return False
            self._offset += 1
            if _plain(name) == _plain(tab):
                return True
        return False

    def in_plugins(self, item: str, max_steps: int = 1500, step: int = 40,
                   deadline: float | None = None) -> tuple[str, int]:
        """Walk the tab PLUGINS, without FL's search (TR, FL 26.1.6: the search in ALL found no "3x Osc", while
        PLUGINS lists '3x Osc.fst' after 153 steps, in folders such as 'Synth classic'). No keys needed."""
        parent, name = _split(item)
        self.clear_search()                                       # a search left in the field filters every tab
        self.focus()
        if not self.to_tab("PLUGINS"):
            raise FLError("FL's browser has no tab PLUGINS.")
        if check_keys():                                          # TR: FL's search in PLUGINS selects '3x Osc.fst'
            got = self._type_and_wait(name, parent, deadline)     # itself after about 2 s, without Enter
            if got:
                return got
            self.clear_search()
            self.to_tab("PLUGINS")
        self.to_top()
        key = f"PLUGINS/{_plain(item)}"
        known = _cache().get(key)
        if isinstance(known, int) and 0 < known <= max_steps:     # the place from last time: one batch, checked
            self.fl.bridge.batch([("ui.navigateBrowser", [NEXT, True])] * known)
            now = self.selected()
            if self._hit(now, name, parent):
                return now
            self.to_top()                                         # the list changed: walk it once more
        got = self._scan(name, parent, max_steps, step, deadline)
        if self.found_at:
            _remember(key, self.found_at)
        return got

    def clear_search(self) -> None:
        """Empty FL's browser search field if FLLink typed into it (TR: "3x Osc" stayed after a failed job and the
        list was empty in every tab, also for the walk). Ctrl+F, the old text removed, Enter."""
        if not getattr(self, "_searched", False):
            return
        from .tap import focus_for_keys
        self.focus()
        focus_for_keys(self.fl, BROWSER, what="clearing FL's browser search", strict=False)
        platform.press_browser_search("")
        self._searched = False
        time.sleep(0.3)

    def _type_and_wait(self, name: str, parent: str | None, deadline: float | None, wait: float = SEARCH_WAIT,
                       text: str | None = None, check_folder: bool = True):
        """Type `name` into FL's search field WITHOUT Enter and wait until FL selects a hit by itself (TR: after 0.3 s
        still the old line, after 2 s '3x Osc.fst'). Returns (caption, type) of the hit, or None. An empty answer
        before `wait` is over is not "no hit"."""
        from .tap import focus_for_keys
        focus_for_keys(self.fl, BROWSER, what="Ctrl+F (FL's browser search)")
        self._searched = True
        if self not in _open:
            _open.append(self)
        typed = text or (name.rsplit(".", 1)[0] if "." in name else name)
        if not platform.press_browser_search(typed, enter=False):
            raise FLError("FL's browser search needs FL in front (keys did not reach it).")
        end = time.monotonic() + wait
        refocus = time.monotonic() + wait / 2
        while time.monotonic() < end and (deadline is None or time.monotonic() < deadline):
            time.sleep(0.25)
            now = self.selected()
            if self._hit(now, name, parent if check_folder else None):
                return now
            if now == ("", -1) and time.monotonic() > refocus:    # another window took the focus: FL names nothing then
                self.focus()
                refocus = end
        return None

    def to_top(self, most: int = 4000, step: int = 40) -> int:
        """Go to the first item of the list, without opening or closing folders (TR: FLLink's own walk had left the
        tree open deep in ZGameEditor Visualizer, and the next walk started there). Returns the steps taken."""
        b = self.fl.bridge
        moved = 0
        while moved < most:
            got = b.batch([op for _ in range(step) for op in (("ui.navigateBrowser", [PREV, False]),
                                                               ("ui.getFocusedNodeCaption", []))])
            caps = got[1::2]
            moved += step
            if len(set(caps[-8:])) == 1 and caps[-1] == caps[-2]:  # nothing moves any more: the top
                break
        return moved

    def listing(self, timeout: float = 120) -> None:
        """Make sure the browser shows the tab ALL and lists items. FLLink does it itself; if that fails FLLink Tap
        asks the user and FLLink waits until the browser lists items again."""
        self.clear_search()                                       # TR: a search left in the field empties the list
        self.focus()
        self.to_all_tab()
        if self.awake():
            return
        from . import tap
        end = time.monotonic() + timeout
        with tap.busy(self.fl, "Click once on any line in FL's browser (left side of FL). FLLink goes on by itself.",
                      timeout, ask=True):
            while time.monotonic() < end:
                time.sleep(0.5)
                if self.selected() != ("", -1):
                    return
                # FLLink Tap's own window came to the front with this card, and FL then names no browser item: without
                # focusing the browser again the card stayed although ALL was open (Tim, 26 Dec 2026)
                if self.awake(tries=2):
                    return
        raise FLError("FL's browser named no selected item, also after FLLink focused it and asked in FLLink Tap. "
                      "Nothing was changed; run the step again to ask once more.")

    def find(self, item: str, max_steps: int = 1500, step: int = 40, hits: int = 60,
             walk: bool = False) -> tuple[str, int]:
        """Select `item` in FL's browser: a name ("FLEX", "22in Kick.wav") or a path whose last folder must match too
        ("Kicks/22in Kick.wav"). A plug-in name (no extension, or .fst) first in the tab PLUGINS without keys (TR),
        from the remembered place if FLLink found it before. Samples and presets only through FL's own search in the
        tab ALL (Ctrl+F, the name, Enter) and its short result list: walking ALL previews every sample it passes
        (Tim: slow and loud), so it happens only with walk=True. At most LIMIT seconds. The search field is empty
        again after the job, also after a failure. Returns (caption, file type); FLError if it is not found."""
        name = _split(item)[1]
        deadline = time.monotonic() + LIMIT
        tried: list[str] = []
        try:
            midi_file = self.fl.info().get("midi_file")
        except Exception:                                         # only for finding samples on disk
            midi_file = None
        kind = _kind(name, midi_file)
        try:
            if kind == "plugin":                                  # the tab PLUGINS, no keys; never for samples (TR)
                try:
                    return self.in_plugins(item, min(max_steps, 800), step, deadline)
                except FLError as e:
                    tried.append(f"Tab PLUGINS: {e}")
            try:
                return self.search(item, hits, deadline, samples=kind.startswith("sample"))
            except FLError as e:
                tried.append(str(e))
            if not walk:
                where = f" The file is {kind[7:]}." if kind.startswith("sample:") else ""
                raise FLError(" ".join(tried) + where + " FLLink does not walk the whole browser: that previews "
                              "every sample it passes. Check the name (as FL's browser shows it), or pass walk=True.")
            try:
                return self.walk(item, max_steps, step, deadline)
            except FLError as e:
                tried.append(f"Walking the browser: {e}")
                raise FLError(" ".join(tried)) from None
        except BaseException:
            self.restore_tab()                                    # also on failure: never stuck in STARRED (Tim)
            raise

    def search(self, item: str, hits: int = 60, deadline: float | None = None,
               samples: bool = False) -> tuple[str, int]:
        """FL's browser search in the tab ALL: Ctrl+F, the name, NO Enter (TR: Enter moves the selection away), then
        up to SEARCH_WAIT seconds until FL selects a hit by itself. If FL selects something else, FLLink walks the
        short result list, opening folders, but never for samples (samples=True): FL previews every sample it
        selects, and in ALL the first results are FL Cloud samples (TR: 'FL CLOUD', type -121). Needs keys."""
        parent, name = _split(item)
        self.clear_search()
        self.focus()
        if not self.to_all_tab():                                 # no card: typing needs the tab, not a selected line
            raise FLError("FL's browser did not go to its tab ALL.")
        from .tap import check_input
        check_input("FL's browser search")
        if samples:
            return self._sample(item, parent, name, deadline)
        before = self.selected()
        got = self._type_and_wait(name, parent, deadline)
        if got:
            return got
        now = self.selected()
        if now == before:
            raise FLError(f"FL's browser search did not take {name!r} (the selection did not move).")
        same_name = parent is not None and _same(now[0], name)   # the name in another folder: the next hits are near
        if now[1] in CLOUD or (samples and not same_name):
            raise FLError(f"FL's browser search did not select {item!r} by itself (it shows {now[0]!r}); FLLink does "
                          "not step through the results, because FL plays every sample it selects.")
        try:
            return self._scan(name, parent, hits, 20, deadline)
        except FLError:
            raise FLError(f"FL's browser search found no {item!r} in its first {hits} results "
                          f"(searched for {name!r}).") from None

    def _sample(self, item: str, parent: str | None, name: str, deadline: float | None) -> tuple[str, int]:
        """A sample through FL's search WITH its extension (TR, FL 26.1.6: "909 Ride.wav" is selected by itself after
        2 s, type 7; without the extension FL selects 'FL CLOUD' and the local hits sit in a folder 'Packs' that
        neither navigateBrowser(41, True) nor the right arrow opens). FLLink takes the selection only if it is the
        file itself and never moves in the list: every sample it selects would play."""
        files = _files.get(name, [])
        if parent is not None:
            files = [f for f in files if _plain(f.parent.name) == _plain(parent)] or files
        full = name if "." in name else (files[0].name if files else "")
        if not full:
            raise FLError(f"{item!r}: FLLink searches samples with their file name and extension (e.g. "
                          "'909 Ride.wav') and found no such file on disk to take it from. Give the extension.")
        same = [f for f in _files.get(name, []) if f.name.lower() == full.lower()]
        if parent is not None and len({f.parent for f in same}) > 1:
            raise FLError(f"Several samples are named {full!r} ({', '.join(sorted({f.parent.name for f in same}))}). "
                          "FL's search selects the first one, and checking its folder would mean stepping through "
                          "the list, which plays samples. Copy the one you want under a unique name.")
        got = self._type_and_wait(full, None, deadline, text=full, check_folder=False)
        if got and got[1] not in CLOUD:
            return got
        now = self.selected()
        raise FLError(f"FL's browser search did not select {full!r} by itself (it shows {now[0]!r}). FLLink does not "
                      "step through the results, because FL plays every sample it selects. Check the file name.")

    def still_on(self, item: str) -> bool:
        """Is the browser still on `item` after other windows had the focus? Reads only."""
        self.focus()
        time.sleep(0.15)
        now = self.selected()
        return _same(now[0], _split(item)[1]) and now[1] > FOLDER and now[1] not in CLOUD

    def _hit(self, now: tuple[str, int], name: str, parent: str | None) -> bool:
        return (_same(now[0], name) and not (now[1] is not None and now[1] <= FOLDER)   # never a folder (TR)
                and (parent is None or _plain(self.folder_of() or "") == _plain(parent)))

    def folder_of(self, most: int = 60) -> str | None:
        """The folder the selected item is in: step up to the nearest folder line, then back down."""
        b = self.fl.bridge
        up, found = 0, None
        while up < most:
            up += 1
            b.call("ui.navigateBrowser", PREV, False)
            cap, kind = self.selected()
            if kind is not None and kind <= FOLDER:
                found = cap
                break
        b.batch([("ui.navigateBrowser", [NEXT, False])] * up)
        return found

    def walk(self, item: str, max_steps: int = 1500, step: int = 40, deadline: float | None = None) -> tuple[str, int]:
        """Walk the browser (opening folders on the way) until `item` is selected. Slow on a big library."""
        parent, name = _split(item)
        self.clear_search()                                       # a search left in the field filters the list
        self.listing()
        self.to_top()                                             # from the first item, wherever the user was
        return self._scan(name, parent, max_steps, step, deadline)

    def _scan(self, name: str, parent: str | None, max_steps: int, step: int,
              deadline: float | None = None) -> tuple[str, int]:
        b = self.fl.bridge
        walked, seen, folder, same = 0, [], None, 0
        self.found_at = None                                      # steps from where the walk began, for the cache
        while walked < max_steps:
            if deadline is not None and time.monotonic() > deadline:
                raise FLError(f"{name!r} not found in FL's browser within {LIMIT:g} s ({walked} items looked at). "
                              "Check the name, or give the folder too, e.g. 'Kicks/22in Kick.wav'.")
            ops = []
            for _ in range(step):
                ops += [("ui.navigateBrowser", [NEXT, True]), ("ui.getFocusedNodeCaption", []),
                        ("ui.getFocusedNodeFileType", [])]
            got = b.batch(ops)
            rows = [(got[3 * k + 1] or "", got[3 * k + 2]) for k in range(step)]
            walked += step
            for k, (cap, kind) in enumerate(rows):
                if kind is not None and kind <= FOLDER:
                    folder = cap
                elif _same(cap, name) and (parent is None or _plain(folder or "") == _plain(parent)):
                    self.found_at = walked - step + k + 1
                    return self._back_to(name, step - 1 - k)
                same = same + 1 if seen and seen[-1] == cap else 0
                seen.append(cap)
            if same >= step:                                      # the end of the list: nothing moves any more
                break
        raise FLError(f"{name!r} not found in FL's browser ({walked} items looked at). Check the name, or give the "
                      "folder too, e.g. 'Kicks/22in Kick.wav'.")

    def _back_to(self, name: str, most: int) -> tuple[str, int]:
        """The batch walked on past the item (or stopped at the end of the list): step back until it is selected."""
        for _ in range(most + 1):
            now = self.selected()
            if _same(now[0], name):
                return now
            self.fl.bridge.call("ui.navigateBrowser", PREV, False)
        raise FLError(f"Found {name!r} in FL's browser but could not get back to it (now {self.selected()[0]!r}).")


def _channels(fl) -> list[tuple[str, int]]:
    b = fl.bridge
    n = b.call("channels.channelCount", True)
    got = b.batch([op for c in range(n) for op in (("channels.getChannelName", [c, True]),
                                                    ("channels.getChannelType", [c, True]))])
    return [(got[2 * c], got[2 * c + 1]) for c in range(n)]


def _not_an_effect(item: str) -> None:
    """Fail at once, before any key, when `item` is an effect: it belongs on a mixer track, not into a channel."""
    from . import plugindb
    name = _plain(_split(item)[1].removesuffix(".fst"))
    try:
        effects = {_plain(n): n for n in plugindb.effects()}
        instruments = {_plain(n) for n in plugindb.instruments()}
    except OSError:
        return
    if name in effects and instruments and name not in instruments:
        raise FLError(f"{effects[name]!r} is an effect, not an instrument. Load it on a mixer track: "
                      f"fl.track(...).add({effects[name]!r}). Nothing was changed.")


def ensure_channel(fl, name: str, item: str, source=None, tries: int = 4, settle: float = 0.45) -> dict:
    """The channel `name`, created if missing: clone a channel (source, default the last one) with Alt+C, load `item`
    from FL's browser into the clone with Enter, check that only the clone changed, and name it. `item` as for
    Browser.find ("3x Osc", "FLEX", "Kicks/22in Kick.wav"). Returns {"index", "name", "created", "loaded"}."""
    b = fl.bridge
    rows = _channels(fl)
    for i, (n, _) in enumerate(rows):
        if n.lower() == name.lower():
            return {"index": i, "name": n, "created": False, "loaded": None}
    _not_an_effect(item)
    browser = Browser(fl)
    with fl.busy(f"Creating channel {name!r} from {item!r} (Alt+C, then Enter in the browser)", keys=True):
        browser.find(item)                                        # fail before anything changes
        src = len(rows) - 1 if source is None else fl.channel(source).index
        new = src + 1                                             # FL puts the clone right after its source

        def count() -> int:
            return b.call("channels.channelCount", True)

        for attempt in range(tries):
            if count() > len(rows):                               # the press before worked, FL only showed it late
                break
            # TR, 26 Dec 2026: three presses did nothing although FL was in front; with the rack already open it worked.
            # So the rack gets time to open, and each further try closes and opens it, which hands it the keyboard.
            if attempt:
                b.call("ui.hideWindow", RACK)
                time.sleep(settle)
            b.batch([("ui.showWindow", [RACK]), ("ui.setFocused", [RACK])])
            time.sleep(settle)
            b.batch([("ui.setFocused", [RACK]), ("channels.selectOneChannel", [src, True])])
            from .tap import focus_for_keys
            focus_for_keys(fl, RACK, what="Alt+C (cloning a channel)")   # TR: FLLink Tap kept the keyboard
            if b.call("channels.selectedChannel", False, 0, True) != src:
                continue                                          # never clone another channel
            if count() > len(rows):
                break
            platform.press_clone_channel()
            deadline = time.monotonic() + CLONE_WAIT
            while time.monotonic() < deadline and count() == len(rows):
                time.sleep(0.1)
        if count() == len(rows):
            raise FLError(f"Alt+C did not clone channel {rows[src][0]!r} ({tries} tries; FL must be in front). "
                          "Nothing was changed.")
        cloned = _channels(fl)
        if cloned[:new] != rows[:new] or cloned[new + 1:] != rows[new:]:
            raise FLError(f"The clone did not land right after {rows[src][0]!r}; check the channel rack "
                          "(Ctrl+Z in FL undoes it).")
        try:
            caption = load_into(fl, new, item, browser, cloned, found=True)
        except FLError as e:
            raise FLError(f"{e} {_drop_clone(fl, rows, cloned, new)}") from None
        except BaseException:                                     # the job was stopped: leave no empty clone behind
            print(f"FLLink: {_drop_clone(fl, rows, cloned, new)}")
            raise
        b.call("channels.setChannelName", new, name, True)
    return {"index": new, "name": b.call("channels.getChannelName", new, True), "created": True, "loaded": caption}


def load_into(fl, index: int, item: str, browser: Browser | None = None, rows: list | None = None,
              must_change: bool = True, settle: float = 0.45, found: bool = False) -> str:
    """Load the browser item into channel `index` with Enter (FL replaces the channel's plug-in or sample, or loads a
    preset into it). Checked: before Enter the channel is selected and the browser is on the item; afterwards no
    other channel changed. must_change=False accepts an unchanged list (a preset keeps name and type).
    found=True: the browser was put on the item just now; FLLink only checks that. Returns the caption that was loaded."""
    browser = browser or Browser(fl)
    rows = rows if rows is not None else _channels(fl)
    if not (found and browser.still_on(item)):                    # one search per channel, not two
        browser.find(item)
    try:
        return _enter(fl, index, item, browser, rows, must_change, settle)
    finally:
        browser.restore_tab()                                     # the user's tab again, never STARRED (Tim)


def _enter(fl, index, item, browser, rows, must_change, settle) -> str:
    b = fl.bridge

    def aim() -> str:
        # Astra: Enter only reached the channel after its editor was shown, then a short pause and a new selection
        for _ in range(4):
            b.batch([("ui.showWindow", [RACK]), ("ui.setFocused", [RACK]), ("channels.selectOneChannel", [index, True]),
                     ("channels.showEditor", [index, 1, True])])
            time.sleep(settle)
            b.call("channels.selectOneChannel", index, True)
            browser.focus()
            target = b.call("channels.selectedChannel", False, 0, True)
            caption = browser.selected()[0]
            if target == index and _same(caption, _split(item)[1]):
                return caption
            time.sleep(settle)                                    # a plug-in window may still be opening
        raise FLError(f"Before Enter: selected channel {target} (wanted {index}), browser on {caption!r}. Stopped "
                      "before Enter; nothing was loaded.")

    caption = aim()
    after = rows
    for wait in ((ENTER_AGAIN, LOAD_WAIT) if must_change else (1.0,)):
        b.call("ui.enter", timeout=60)                            # FL answers only when a big plug-in has loaded
        deadline = time.monotonic() + wait
        while after == rows and time.monotonic() < deadline:
            time.sleep(0.2)
            after = _channels(fl)
        if after != rows or not must_change:
            break
        if wait == ENTER_AGAIN:
            caption = aim()                                       # same channel, same item: a second Enter is harmless
    changed = [i for i in range(max(len(after), len(rows))) if i >= len(after) or i >= len(rows) or after[i] != rows[i]]
    b.call("channels.showEditor", index, 0, True)
    browser.focus()                                               # TR: after Enter the browser answered ('', -1)
    if not changed and must_change:
        raise FLError(f"Enter did not load {caption!r} into channel {index} (the channel list did not change).")
    if changed and changed != [index]:
        what = ", ".join(f"{i} {rows[i][0] if i < len(rows) else '-'!r} -> "
                         f"{after[i][0] if i < len(after) else '-'!r}" for i in changed)
        raise FLError(f"Enter changed {what}, not only channel {index}. Stopped: check the channel rack "
                      "(Ctrl+Z in FL undoes it).")
    return caption


def _drop_clone(fl, rows: list, cloned: list, new: int) -> str:
    """Remove the clone again after a failed load (TR: it was left behind). FL's API cannot delete a channel, so FL's
    undo, checked after every step: the list must become the one before the clone. A big project needs a moment to show
    it (Tim, 26 Dec 2026: two empty "Sampler" clones stayed after 0.3 s of waiting), and showing the editor may be a
    step of its own, so up to UNDO_STEPS. If the clone stays, every step is redone."""
    b = fl.bridge
    if _channels(fl) != cloned:
        return f"The channel list changed after the clone; nothing was undone (the clone is channel {new})."
    done = 0
    for _ in range(UNDO_STEPS):
        b.call("general.undoUp")
        done += 1
        now, end = cloned, time.monotonic() + UNDO_WAIT
        while now == cloned and time.monotonic() < end:
            time.sleep(0.1)
            now = _channels(fl)
        if now == rows:
            return "The clone was removed again (FL's undo); the channel rack is as before."
        if now != cloned:                                         # that step was something else
            break
    for _ in range(done):
        b.call("general.undoDown")
    return (f"FL's undo did not remove the clone, so it was redone; the empty clone {cloned[new][0]!r} (channel {new}) "
            "is left.")
