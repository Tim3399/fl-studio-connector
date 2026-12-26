"""A small stand-in for FL Studio: the API modules, with 26.2's delayed read-back, and an audio engine."""
import copy
import math
import sys
import time
import types
from pathlib import Path

import numpy as np

ROOT = Path(__file__).parent.parent
RATE = 48000


def lin(lo, hi, unit="", digits=1):
    return lambda v: f"{lo + (hi - lo) * v:.{digits}f}{unit}"


def exp(lo, hi, unit, digits=0):
    return lambda v: f"{lo * (hi / lo) ** v:.{digits}f}{unit}"


def choice(*names):
    return lambda v: names[min(len(names) - 1, int(v * (len(names) - 1) + .5))]


def none(v):
    return ""


def separation(v):
    return "Off" if v == .5 else f"{abs(v - .5) * 200:.0f}% {'separated' if v < .5 else 'merged'}"


def delay_time(v):
    n = round(v * 767) + 1
    return f"{n // 48}:{n % 48 // 2}"


EQ2 = {f"Band {b} {k}": f for b in range(1, 8) for k, f in {
    "freq": exp(10, 20000, " Hz"), "level": lin(-18, 18, " dB"), "width": lin(0, 100, "%", 0),
    "type": choice("Off", "Low pass", "Band pass", "High pass", "Notch", "Low shelf", "Peaking", "High shelf"),
    "order": choice("0", "1", "2", "4", "8")}.items()}

NOTES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


class Plugin:
    KINDS = {
        "Fruity Limiter": {"Threshold": lin(-60, 0, "dB"), "Attack": lambda v: f"{2000 * v ** 3:.1f} ms" if v < .79 else f"{2 * v ** 3:.2f} s",
                           "Gain": lin(-18, 18, "dB"), "Limiter ceiling": lin(-18, 18, "dB"), "Limiter attack time": lin(0, 100, "ms", 2),
                           "Limiter release time": lin(1, 1000, "ms"), "Comp threshold": lin(-60, 0, "dB"),
                           "Comp ratio": lambda v: f"1:{10 - 18 * v:.1f}" if v < .5 else f"{1 + 38 * (v - .5):.1f}:1",
                           "Ratio": lin(1, 30, ":1")},
        "My VST": {"Freq": lambda v: f"{20 * 1000 ** v:.0f} Hz" if v < .566 else f"{20 * 1000 ** v / 1000:.2f} kHz",
                   "Type": choice("Bell", "Low shelf", "Low pass", "High pass"), "Opaque": none},
        "Fruity Parametric EQ 2": EQ2,
        "Fruity Compressor": {"Threshold": lin(-60, 0, " dB"), "Ratio": lin(1, 30, " : 1"), "Gain": lin(-30, 30, " dB"),
                              "Attack": exp(1, 400, " ms"), "Release": exp(1, 4000, " ms"), "Type": choice("Hard", "Medium", "Vintage", "Soft")},
        "Fruity Reeverb 2": {"Low cut": exp(20, 3000, " Hz"), "High cut": exp(500, 20000, " Hz"), "Predelay": lin(0, 1000, " ms", 0),
                             "Room size": lin(1, 100, "", 0), "Diffusion": lin(0, 100, "%", 0), "Decay time": lin(.1, 20, " sec"),
                             "High damping": exp(500, 20000, " Hz"), "Bass multi": lin(20, 200, "%", 0), "Crossover": exp(20, 1000, " Hz"),
                             "Stereo separation": separation, "Dry level": lin(0, 125, "%", 0), "Early reflection level": lin(0, 125, "%", 0),
                             "Wet level": lin(0, 125, "%", 0)},
        "Fruity Delay 3": {"Tempo sync": choice("Off", "On"), "Time": delay_time, "Feedback level": lin(0, 125, "%", 0),
                           "Input wet": lin(0, 100, "%", 0), "Output wet": lin(0, 100, "%", 0), "Output dry": lin(0, 100, "%", 0)},
        "Fruity Chorus": {"Delay": lin(0, 30, " ms"), "Depth": none, "Stereo": lin(0, 360, "", 0), "LFO 1 Freq": none, "LFO 2 Freq": none,
                          "LFO 3 Freq": none, "Cross type": choice("Process HP", "Process LP"), "Cross cutoff": none, "Wet only": choice("Off", "On")},
        "Fruity Stereo Shaper": {"Right to left volume": none, "Left volume": none, "Right volume": none, "Left to right volume": none,
                                 "Delay": none, "Phase": none},
        "Fruity Stereo Enhancer": {"Pan": none, "Volume": lin(-40, 5.6, "dB"), "Stereo separation": separation, "Phase offset": none,
                                   "Effect position": choice("Pre", "Post"), "Phase inversion": choice("None", "Left", "Right")},
        "Emphasis": {"Input gain": lin(-24, 24, " dB"), "Emphasis mode": choice("Versatile", "Loud", "Transient", "Steady"), "Emphasis amount": lin(0, 100, "%"),
                     "Hardness": lin(0, 9, "", 0), "Linking": lin(0, 100, "%", 0), "Output ceiling": lin(-24, 0, " dB"), "True peak": choice("Off", "On"),
                     "Oversampling": choice("Off", "2x", "4x", "8x", "16x")},
        "Emphasizer": {"Input gain": lin(-24, 24, " dB"), "Emphasis": none, "Output gain": lin(-60, 0, " dB"), "Hard": choice("Soft", "Hard")},
        "Fruity WaveShaper": {"Pre": none, "Mix": none, "Post": none},
        "Distructor": {"Slot 1 drive": none},
        "Fruity Blood Overdrive": {"PreBand": none, "Color": none, "PreAmp": none, "x 100": none, "PostFilter": none, "PostGain": none},
        "Fruity Soft Clipper": {"Threshold": lin(-40, 0, " dB"), "Post gain": lin(0, 160, "%", 0)},
        "Soundgoodizer": {},                     # no parameters, as FL 26.1.6 reports
        # Names and displays from the manual's labels, NOT seen in a running FL (live-test list)
        # FL 26.1 on Windows (fllink learn, API 45); the display ends with a space as in FL
        "Pitcher": {"Correction Speed": lin(0, 100, " ", 0), "Stereo": lin(0, 100, " ", 0),
                    "Gender": lin(-100, 100, " ", 0), "Fine Tune": lin(-100, 100, " ", 0),
                    "Bypass All": lin(0, 100, " ", 0),
                    **{f"Key {n} Bypass": lambda v: "Enabled " if v == 0 else "Bypassed " for n in NOTES},
                    **{f"Voice {k} Pan": lin(-100, 100, " ", 0) for k in range(1, 5)},
                    **{f"MIDI CC {k}": lin(0, 127, "", 0) for k in range(4)}},
        # Names invented (the manual's labels), NOT seen in a running FL
        "Fruity Multiband Compressor": {
            "Limiter": choice("Off", "On"), "Filter type": choice("IIR", "FIR"), "Speed": none,
            "Lowpass upper limit": exp(20, 2000, " Hz"), "Midband lower limit": exp(20, 2000, " Hz"),
            "Midband upper limit": exp(1000, 20000, " Hz"), "Highpass lower cutoff": exp(1000, 20000, " Hz"),
            **{f"{b} band {k}": f for b in ("Low", "Mid", "High") for k, f in {
                "state": choice("Bypass", "Active", "Muted"), "threshold": lin(-60, 0, " dB"), "ratio": lin(1, 30, ":1"),
                "knee": lin(0, 100, "%", 0), "attack": exp(.1, 100, " ms", 1), "release": exp(10, 1000, " ms"),
                "gain": lin(-17, 17, " dB")}.items()}},
        "NewTone": {},
        "FLLink Tap": {"Record": none, "Take": none, "Track": none, "Project": none, "Offline": none},
        "FLLink Stems": {"Record": none, "Take": none, "Track": none, "Project": none, "Offline": none},
    }

    def __init__(self, name):
        self.name, self.fn = name, self.KINDS[name]
        self.values = dict.fromkeys(self.fn, 0.5)
        self.live = dict(self.values)            # what the display already shows within the callback
        self.mix = 1.0

    def set(self, key, v):
        self.values[key] = self.live[key] = v

    def text(self, key):
        lagging = self.name in ("Fruity Delay 3", "My VST")
        if self.name == "Fruity Delay 3" and key == "Time" and self.values["Tempo sync"] < .5:
            return f"{1000 * self.values[key] ** 2:.1f} ms"
        return self.fn[key]((self.values if lagging else self.live)[key])


class Fake:
    def __init__(self, tmp: Path, modern=True):
        self.tmp, self.later, self.log = tmp, [], []
        self.playing, self.loop, self.pos, self.sel = False, 0, 77, (0, 0)
        self.names = {0: "Master", 1: "Kick", 2: "Vocals", 3: "Reverb Bus"}
        self.vol, self.pan = {}, {}
        self.mutes, self.solos, self.eq, self.routes = set(), set(), {}, {(2, 3): 0.5, (1, 0): .8, (2, 0): .8, (3, 0): .8}
        self.fx = {0: {}, 2: {0: Plugin("Fruity Limiter")}}
        self.strict_idle = self.in_idle = False
        self.gens = {}
        # Pattern lengths in FL's unit. The manual says beats, FLLink 0.6 took 16th steps: nobody proved either in a
        # running FL, so tests run with both. FL caps at 512 of them, as seen live.
        self.plen, self.per_beat = {}, 1
        self.clone_shifts = False    # the manual: Clone puts the copy right behind the pattern (the others move up)
        self.add_fails_at = None     # the piano roll's nth addNote raises
        self.needs_focus = False     # True: FL names no browser item while another window (FLLink Tap) has the focus
        self.focus_stuck = None      # FL window that keeps the focus whatever a script asks for
        self.slots, self.modern, self.play_time = 25, modern, 0
        self.fx_off, self.passes, self.title, self.changed = set(), [], 'FL Studio 2026', 0
        self.loaded, self.colors, self.chan, self.pats, self.pl, self.steps = [], {}, ["808", "Voc"], {1: "Intro"}, {}, {}
        self.pattern, self.selected, self.scores, self.last_script, self.hotkeys = 1, None, {}, None, 0
        self.targets, self.mixer_sel, self.keyboard = [1, 2], None, True
        # FL's browser: one tab of (caption, file type), folders <= -100; the cursor; what ui.enter hits
        self.browser, self.cursor, self.enter_hits = [("", -1)], 0, None
        # FL 26.1.6 (TR): left to right, no wrap; only ALL lists the browser here
        self.tabs, self.tab = ["ALL", "PROJECT", "PLUGINS", "PRESETS", "SOUNDS", "STARRED"], 0
        self.ctypes, self.clone_fails = [0, 0], 0
        self.stepp = {}              # step parameters (pattern, channel, step, param): 0 pitch, 7 shift in ticks
        self.visible = set()         # open FL windows (ui.showWindow numbers: 1 channel rack, 3 piano roll)
        self.roll = None             # channel the piano roll shows: the one selected when it was last opened (TR)
        self.cvol, self.cpan, self.cpitch, self.ch_muted, self.ch_solo, self.tempo = {}, {}, {}, set(), set(), 120000
        self.pl_clips = None         # playlist clips (start, pattern, length, track) in ticks, saved into the .flp
        self.flp_patterns, self.pl_undo, self.pl_redo, self.clipboard, self.saves = None, [], None, [], 0
        self.view, self.view_off = 1, 0    # bar at the playlist's left edge, where Ctrl+V lands; off: FL counts differently
        self.markers = []            # (tick, name, None) saved into the .flp
        self.sep, self.polarity = {}, set()
        self.samples = {}            # channel -> path of its audio file, saved into the .flp
        self.tempo_map = {}          # song position tick -> tempo * 1000 (tempo automation)
        self.ppb = 384               # pulses per bar: 4/4 at PPQ 96
        self.rec = {}                # REC event id -> value 0..1 (processRECEvent with REC_MIDIController)
        self.roll_stuck = None       # channel the piano roll keeps showing even after a reopen (FL misbehaving)
        system = tmp / "FL" / "Data" / "System"
        system.mkdir(parents=True)
        self.system = system
        base = tmp / "user" / "FL Studio" / "Settings" / "Hardware" / "FLLink"
        self.base = base
        self.mods = self._modules()
        self.ns = None

    def _set(self, fn):
        self.later.append(fn)               # writes become visible after the callback

    def _modules(self):
        f, M = self, {}

        def mod(name, **kw):
            M[name] = types.ModuleType(name)
            M[name].__dict__.update(kw)

        def eqv(t, b): return f.eq.setdefault((t, b), [0.5, 0.5, 0.5])
        def eq_set(k): return lambda t, b, v: f._set(lambda: eqv(t, b).__setitem__(k, v))
        def vol(t, mode=0):
            v = f.vol.get(t, 0.8)
            return v if not mode else 20 * math.log10((math.exp(2.9974 * v) - 1) / (math.exp(.8 * 2.9974) - 1)) if v else -100.0
        def chk(t, s):
            if s >= f.slots: raise RuntimeError("Index out of range")
            return f.fx.get(t, {}).get(s)
        def pkeys(t, s): return list(chk(t, s).fn)
        def solo(t, v, mode): (f.solos.add if v else f.solos.discard)(t)
        def mute(t, v): (f.mutes.add if v else f.mutes.discard)(t)
        def route(s, d, on, upd=False):
            f.routes.setdefault((s, d), 0.8) if on else f.routes.pop((s, d), None)
        def launch(reuse, filename, track, preset, name):
            p = (f.system / preset).resolve()
            if p.is_file():
                rack = f.fx.setdefault(track, {})
                rack[next(i for i in range(f.slots) if i not in rack)] = Plugin(p.stem if p.stem in Plugin.KINDS else p.parent.name)
                f.loaded.append(p.name)
        def pvs(i, t, s, *rest):
            if f.modern and len(rest) > 1: raise TypeError("takes at most 4 arguments")
            p = chk(t, s); return p.text(list(p.fn)[i])
        def setp(v, i, t, s, pickup, g):
            if s == -1:                                  # a channel's generator: display in percent
                params = gen(t)["params"]
                params[list(params)[i]] = (v, f"{round(v * 100)}%")
                return
            p, k = chk(t, s), pkeys(t, s)[i]
            p.live[k] = v
            f._set(lambda: p.set(k, v))
        colors = lambda kind: {"get": lambda i, *g: f.colors.get((kind, i), -8882056), "set": lambda i, c, *g: f.colors.__setitem__((kind, i), c)}
        cm, cc, cp, cl = map(colors, ("mixer", "channel", "pattern", "playlist"))
        def steps(i): return f.steps.setdefault((f.pattern, i), set())

        mod("midi", __file__=str(f.tmp / "FL" / "Shared" / "Python" / "Lib" / "midi.py"), FPT_Save=92, FPT_SaveNew=93,
            REC_MainShuffle=4, REC_UpdateValue=1 << 0, REC_UpdateControl=1 << 4, REC_MIDIController=1 << 13)
        mod("device", getLinkedValue=lambda e: f.rec.get(e, 0.0), getLinkedValueString=lambda e: f"{round(f.rec.get(e, 0) * 100)}%")
        mod("general", processRECEvent=lambda e, v, flags: f.rec.__setitem__(e, v / (1 << 30)), getProjectTitle=lambda: "Mein: Song", getChangedFlag=lambda: f.changed, getVersion=lambda: 45, getRecPPB=lambda: f.ppb, getRecPPQ=lambda: 96,
            undoUp=lambda: f.undo_up(), undoDown=lambda: f.redo())
        def target(c, t, g): f.targets[c] = t; f.log.append(("link", c, t))
        mod("channels", channelCount=lambda g: len(f.chan), getTargetFxTrack=lambda c, g: f.targets[c], getChannelName=lambda c, g: f.chan[c],
            setChannelName=lambda c, n, g: f.chan.__setitem__(c, n), getChannelColor=cc["get"], setChannelColor=cc["set"],
            setTargetFxTrack=target, selectOneChannel=lambda c, g: (setattr(f, "selected", c), f.visible.add(1)),   # FL shows the rack
            setGridBit=lambda i, n, v, g: (steps(i).add if v else steps(i).discard)(n), getGridBit=lambda i, n, g: n in steps(i), getChannelType=lambda c, g: f.ctypes[c],
            selectedChannel=lambda none=False, off=0, g=False: f.selected if f.selected is not None else -1,
            isChannelSelected=lambda c, g=False: c == f.selected,
            getChannelVolume=lambda c, db=False, g=False: (20 * math.log10(max(f.cvol.get(c, .78125), 1e-9) / .78125) * 1.2
                                                         if db else f.cvol.get(c, .78125)),
            setChannelVolume=lambda c, v, pick=0, g=False: f.cvol.__setitem__(c, v),
            getChannelPan=lambda c, g=False: f.cpan.get(c, 0.0), setChannelPan=lambda c, v, pick=0, g=False: f.cpan.__setitem__(c, v),
            getChannelPitch=lambda c, mode=0, g=False: f.cpitch.get(c, 0), setChannelPitch=lambda c, v, mode=0, pick=0, g=False: f.cpitch.__setitem__(c, max(-1200, min(1200, v))),
            muteChannel=lambda c, v=-1, g=False: (f.ch_muted.add if v else f.ch_muted.discard)(c),
            isChannelSolo=lambda c, g=False: c in f.ch_solo, soloChannel=lambda c, g=False: f.ch_solo.symmetric_difference_update({c}), isChannelMuted=lambda c, g=False: c in getattr(f, "ch_muted", ()),
            showEditor=lambda c, v=-1, g=False: f.log.append(("editor", c, v)),
            setStepParameterByIndex=lambda i, pat, n, k, v, g: f.stepp.__setitem__((pat, i, n, k), v))
        def idle_only():                                 # FL 2026 on Windows: refused while it handles MIDI
            if f.strict_idle and not f.in_idle:
                raise RuntimeError("Operation unsafe at current time")

        def pat_name(i, n):
            idle_only()
            f.pats.__setitem__(i, n) if n else f.pats.pop(i, None)

        def clone_pattern(i=None):
            new = i + 1 if f.clone_shifts else max([*f.pats, f.pattern, 2]) + 1    # 2 is never default in this fake

            def up(n): return n + 1 if f.clone_shifts and n >= new else n
            f.pats = {up(n): v for n, v in f.pats.items()}
            f.plen = {up(n): v for n, v in f.plen.items()}
            f.colors = {(k, up(n) if k == "pattern" else n): v for (k, n), v in f.colors.items()}
            f.scores = {(up(p), c): v for (p, c), v in f.scores.items()}
            f.steps = {(up(p), c): v for (p, c), v in f.steps.items()}
            f.pats[new] = f"{f.pats.get(i, f'Pattern {i}')} #2"
            for (p, c), notes in list(f.scores.items()):
                if p == i: f.scores[new, c] = [copy.copy(n) for n in notes]
            for (p, c), on in list(f.steps.items()):
                if p == i: f.steps[new, c] = set(on)
            f.pattern = new
        def pat_len(i, n):
            idle_only()
            f.log.append(("length", i, n))
            f.plen[i] = min(n, 512)
        mod("patterns", patternMax=lambda: 999, patternNumber=lambda: f.pattern, getPatternName=lambda i: f.pats.get(i, f"Pattern {i}"),
            setPatternName=pat_name, isPatternDefault=lambda i: i != 2, getPatternColor=cp["get"], setPatternColor=cp["set"],
            jumpToPattern=lambda i: setattr(f, "pattern", i), setPatternLength=pat_len,
            getPatternLength=lambda i: f.plen.get(i, 4 * f.per_beat), clearPattern=lambda i: f.log.append("DIALOG"),
            clonePattern=clone_pattern)
        mod("playlist", trackCount=lambda: 500, getTrackName=lambda i: f.pl.get(i, f"Track {i}"), setTrackName=lambda i, n: f.pl.__setitem__(i, n),
            getTrackColor=cl["get"], setTrackColor=cl["set"], muteTrack=lambda i, v: f.log.append(("plmute", i, v)), isTrackMuted=lambda i: i in getattr(f, "pl_muted", ()), soloTrack=lambda i, v: f.log.append(("plsolo", i, v)))
        mod("arrangement", selectionStart=lambda: f.sel[0], selectionEnd=lambda: f.sel[1],
            selectionClear=lambda: setattr(f, "sel", (0, 0)), selectionSet=lambda a, b, *r: setattr(f, "sel", (a, b)),
            addAutoTimeMarker=lambda t, n: (f.log.append(("marker", t, n)), f.markers.append((t, n, None))))
        def tabs(direction):                             # FL: 43 right, 42 left, stops at the ends; returns the name
            f.tab = max(0, min(len(f.tabs) - 1, f.tab + (1 if direction == 43 else -1)))
            f.cursor = 0
            f.log.append(("tab", f.tabs[f.tab]))
            return f.tabs[f.tab]

        def browse(direction, shift):
            rows = f.listed()
            f.cursor = max(0, min(len(rows) - 1, f.cursor + (1 if direction == 41 else -1)))
            f.moves = getattr(f, "moves", 0) + 1
            cap, kind = f.node()
            if kind in (7, 8, 9) and direction == 41:          # FL previews a sample it selects (Tim: loud)
                f.previews = getattr(f, "previews", 0) + 1
            return cap

        def enter():                                     # FL: the selected channel becomes the browser item
            cap, kind = f.node()
            if not cap:
                return
            if f.enter_hits == "nothing":
                return
            c = f.selected if f.enter_hits is None else f.enter_hits
            f.chan[c] = cap.rsplit(".", 1)[0]
            f.ctypes[c] = 0 if kind == 7 else 2
        mod("ui", getProgTitle=lambda: f.title, launchAudioEditor=launch, setFocused=lambda w: (f.log.append(("focus", w)), setattr(f, "focused", w if f.focus_stuck is None else f.focus_stuck)),
            getFocused=lambda w: getattr(f, "focused", None) == w,
            getFocusedFormCaption=lambda: f.caption(),
            showWindow=lambda w: (f.log.append(("show", w)), w == 3 and w not in f.visible and setattr(f, "roll", f.selected),
                                  f.visible.add(w)),
            hideWindow=lambda w: (f.log.append(("hide", w)), f.visible.discard(w),
                                  w == 5 and f.focus_stuck == "tap" and setattr(f, "focus_stuck", None)), getVisible=lambda w: w in f.visible,
            scrollWindow=lambda w, v, d=0: (f.log.append(("scroll", w, v, d)), w == 2 and d and setattr(f, "view", v)),
            navigateBrowser=browse, navigateBrowserTabs=tabs,
            getFocusedNodeCaption=lambda: f.node()[0], getFocusedNodeFileType=lambda: f.node()[1],
            enter=enter)
        def save(cmd, value):                   # FL saves after the callback, next to the open project
            def write():
                p = f.project
                if cmd == 93:
                    n = 2
                    while (p.parent / f"{p.stem}_{n}.flp").exists(): n += 1
                    p = p.parent / f"{p.stem}_{n}.flp"
                if f.pl_clips is None:
                    p.write_bytes(b"FLhd saved")
                else:                           # the playlist FLLink reads back from the saved file
                    import flp_maker
                    p.write_bytes(flp_maker.flp(sorted(f.pl_clips), f.flp_patterns, dict(enumerate(f.chan)), markers=f.markers,
                                                    samples=f.samples))
                    f.saves += 1
            f.later.append(write)
            return 1
        mod("transport", getSongLength=lambda m: {0: 24387, 1: 24, 2: 48 * 96, 3: 12}[m], globalTransport=save, isPlaying=lambda: int(f.playing), isRecording=lambda: 0,
            getLoopMode=lambda: f.loop, setLoopMode=lambda: setattr(f, "loop", 1 - f.loop), getSongPos=lambda m: f.pos,
            setSongPos=lambda p, m: setattr(f, "pos", p), start=lambda: setattr(f, "playing", not f.playing),
            stop=lambda: setattr(f, "playing", False), record=lambda: f.log.append("RECORD"))
        mx = {"getCurrentTempo": lambda: next((v for k, v in sorted(f.tempo_map.items(), reverse=True) if k <= f.pos), f.tempo), "setCurrentTempo": lambda v, as_int=False: setattr(f, "tempo", int(v) if as_int else f.tempo), "trackCount": lambda: 8, "getTrackName": lambda t: f.names.get(t, f"Insert {t}"),
                  "setTrackName": lambda t, n: f.names.__setitem__(t, n), "getTrackColor": cm["get"], "setTrackColor": cm["set"],
                  "getTrackVolume": vol, "setTrackVolume": lambda t, v: f._set(lambda: f.vol.__setitem__(t, v)),
                  "getTrackPan": lambda t: f.pan.get(t, 0.0), "setTrackPan": lambda t, v: f.pan.__setitem__(t, v),
                  "getTrackPeaks": lambda t, m: f.meter(t, m),
                  "isTrackSlotsEnabled": lambda t: t not in f.fx_off, "enableTrackSlots": lambda t, v: (f.fx_off.discard if v else f.fx_off.add)(t),
                  "isTrackMuted": lambda t: t in f.mutes, "isTrackSolo": lambda t: t in f.solos, "soloTrack": solo, "muteTrack": mute,
                  "getEqGain": lambda t, b, m=0: eqv(t, b)[0] * 36 - 18 if m else eqv(t, b)[0],
                  "getEqFrequency": lambda t, b, m=0: 10 + 159.9 * (101 ** eqv(t, b)[1] - 1) if m else eqv(t, b)[1],
                  "getEqBandwidth": lambda t, b: eqv(t, b)[2], "setEqGain": eq_set(0), "setEqFrequency": eq_set(1), "setEqBandwidth": eq_set(2),
                  "getRouteSendActive": lambda a, b: (a, b) in f.routes, "getRouteToLevel": lambda a, b: f.routes[a, b],
                  "setRouteTo": route, "setRouteToLevel": lambda a, b, v: f.routes.__setitem__((a, b), v), "afterRoutingChanged": lambda: None,
                  "setTrackNumber": lambda t, flags=0: setattr(f, "mixer_sel", t),
                  "focusEditor": lambda t, s: (f.log.append(("editor", t, s)), f.needs_focus and setattr(f, "focused", "tap")),
                  "getPluginMixLevel": lambda t, s: chk(t, s).mix, "setPluginMixLevel": lambda t, s, v: setattr(chk(t, s), "mix", v)}
        mx.update(getTrackStereoSep=lambda t: f.sep.get(t, 0.0), setTrackStereoSep=lambda t, v, pick=0: f.sep.__setitem__(t, v),
                  isTrackRevPolarity=lambda t: t in f.polarity,
                  revTrackPolarity=lambda t, v=False: (f.polarity.add if v else f.polarity.discard)(t))
        if f.modern: mx["getSlotCount"] = lambda t: f.slots
        mod("mixer", **mx)
        if not f.modern: f.slots = 10
        def add_effect(name, t, s):             # FL 2026's ilmcp.addEffect: "" clears the slot
            rack = f.fx.setdefault(t, {})
            if name: rack[s] = Plugin(name)
            else: rack.pop(s, None)
            f.log.append(("ilmcp", name, t, s))
        if f.modern: mod("ilmcp", addEffect=add_effect)
        gen = lambda c: f.gens.setdefault(c, {"presets": [], "cur": 0, "params": {}})   # generators on channels
        def pcount(t, s=-1, g=False):
            return len(gen(t)["params"]) if s == -1 else len(pkeys(t, s))
        def pname(i, t, s=-1, g=False):
            return list(gen(t)["params"])[i] if s == -1 else pkeys(t, s)[i]
        def pval(i, t, s=-1, g=False):
            return list(gen(t)["params"].values())[i][0] if s == -1 else chk(t, s).values[pkeys(t, s)[i]]
        def pstr(i, t, s=-1, g=False):
            return list(gen(t)["params"].values())[i][1] if s == -1 else pvs(i, t, s, g)
        def next_preset(t, s=-1, g=False):
            x = gen(t)
            x["cur"] = (x["cur"] + 1) % max(1, len(x["presets"]))
        def get_name(t, s=-1, flag=0, pi=0, g=False):
            x = gen(t)
            if flag == 6:
                return x["presets"][pi]
            if flag == 3:
                return x["presets"][x["cur"]] if x["presets"] else ""
            return ""
        mod("plugins", isValid=lambda t, s, g: bool(gen(t)["params"]) if s == -1 else chk(t, s) is not None, getPluginName=lambda t, s, u, g: gen(t).get("name", "Synth") if s == -1 else chk(t, s).name,
            getParamCount=pcount, getParamName=pname, getParamValue=pval, setParamValue=setp, getParamValueString=pstr,
            getPresetCount=lambda t, s=-1, g=False: len(gen(t)["presets"]), nextPreset=next_preset, getName=get_name)
        return M

    def load(self):
        src = (self.base / "device_FLLink.py").read_text(encoding="utf-8")
        old = {k: sys.modules.get(k) for k in self.mods}
        sys.modules.update(self.mods)
        try:
            self.ns = {"__name__": "device", "__file__": None}
            exec(compile(src, "<string>", "exec"), self.ns)
            self.ns["OnInit"]()
        finally:
            for k, v in old.items():
                sys.modules.pop(k) if v is None else sys.modules.__setitem__(k, v)

    def wake(self):
        self.ns["OnMidiMsg"](types.SimpleNamespace(status=0xBF, data1=119, data2=127, handled=False))
        self.in_idle = True                              # FL calls OnIdle right after
        try:
            self.ns["OnIdle"]()
        finally:
            self.in_idle = False
        todo, self.later = self.later, []
        for fn in todo:
            fn()

    # ---- piano roll: runs the real script against a small score ----
    def run_notes_script(self):
        ch = self.roll_stuck if self.roll_stuck is not None else self.roll if self.roll is not None else self.selected
        _f, rows = self, self.scores.setdefault((self.pattern, ch), [])
        class Note:
            def __init__(self): self.number, self.time, self.length, self.velocity, self.pan, self.color, self.slide, self.porta, self.muted, self.release, self.fcut, self.fres, self.pitchofs, self.group, self.repeats = 60, 0, 96, .8, .5, 0, False, False, False, .5, .5, .5, 0, 0, 0
        grid = self.steps.setdefault((self.pattern, ch), set())
        marks = []                                        # the note objects themselves: id() of a deleted one
        for step in sorted(grid):                         # step-sequencer steps are notes in the piano roll too
            n = Note()
            n.time, n.length = step * 24 + self.stepp.get((self.pattern, ch, step, 7), 0), 24
            n.number = self.stepp.get((self.pattern, ch, step, 0), 60)
            marks.append((n, step)); rows.append(n)
        added = []

        def add(n):
            added.append(n)
            if len(added) == self.add_fails_at:
                raise MemoryError("FL has enough")
            rows.append(n)

        class Score:
            PPQ = 96
            noteCount = property(lambda s: len(rows))
            getNote, addNote, deleteNote = staticmethod(lambda i: rows[i]), staticmethod(lambda n: add(n)), staticmethod(rows.pop)
        m = types.ModuleType("flpianoroll"); m.score, m.Note = Score(), Note
        src = (self.tmp / "user/FL Studio/Settings/Piano roll scripts/FLLinkNotes.pyscript").read_text(encoding="utf-8")
        sys.modules["flpianoroll"] = m
        try:
            own = (self.tmp / "user/FL Studio/Settings/Piano roll scripts").resolve()

            def sandboxed_open(path, *args, **kw):          # FL 26.1: a script may open files in its own folder only
                if Path(path).resolve().parent != own:
                    raise PermissionError(13, "Permission denied", str(path))
                return open(path, *args, **kw)
            ns = {"open": sandboxed_open, "print": lambda *a: self.log.append(("pr", " ".join(map(str, a))))}
            exec(compile(src, "<string>", "exec"), ns); ns["apply"]()
        finally:
            del sys.modules["flpianoroll"]
            for mark, step in marks:                      # a deleted marker note clears its step
                if not any(n is mark for n in rows):
                    grid.discard(step)
            rows[:] = [n for n in rows if not any(n is m for m, _ in marks)]
        self.last_script = "FLLinkNotes"

    def search(self, text, enter=True):
        """FL's browser search, as measured on TR (FL 26.1.6): FL selects the first hit by itself (after about 2 s;
        here at once), without Enter. Enter then moves the selection away to a folder ("Fruity"). The text stays in
        the field and filters every tab. In ALL, with `search_works` False, nothing is found."""
        rows = self.listed()
        self.hits = [i for i, (cap, kind) in enumerate(rows) if kind > -100 and text and _loose(text) in _loose(cap)]
        self.log.append(("search", text))
        self.filter = text
        if not getattr(self, "search_works", True) and text and self.tabs[self.tab] != "PLUGINS":
            self.hits = []
            self.filter = "\x00" + text                 # nothing in the list matches: it looks empty
            return True
        if self.hits:
            self.cursor = self.hits[0]
            if enter:                                    # TR: Enter moved the selection to the folder "Fruity"
                folders = [i for i, (_, kind) in enumerate(rows) if kind <= -100]
                if folders:
                    self.cursor = folders[-1]
        return True

    def next_hit(self):
        later = [i for i in getattr(self, "hits", []) if i > self.cursor]
        if later:
            self.cursor = later[0]
        return True

    def press_edit(self, action):
        """FL's playlist keys on the time selection of every track (the model FLLink expects; live untested)."""
        if self.focused != 2:                            # FL's keys go to the focused window: these are notes
            for rows in self.scores.values(): rows.clear()
            return True
        s, e = self.sel
        inside = [c for c in self.pl_clips if s <= c[0] < e]
        self.log.append(("edit", action, s, e))
        if action == "copy":
            self.clipboard = [(c[0] - s, *c[1:]) for c in inside]
            return True
        self.pl_undo.append(list(self.pl_clips))
        if action == "duplicate":
            self.pl_clips += [(c[0] + e - s, *c[1:]) for c in inside]
        elif action == "paste":
            self.pl_clips += [(c[0] + (self.view + self.view_off - 1) * 384, *c[1:]) for c in self.clipboard]
        elif action == "delete":
            self.pl_clips = [c for c in self.pl_clips if c not in inside]
        return True

    def redo(self):
        self.log.append("redo")
        if self.pl_redo is not None:
            self.pl_clips, self.pl_redo = self.pl_redo, None

    def undo_up(self):
        self.log.append("undo")
        if self.pl_undo:
            self.pl_redo = self.pl_clips
            self.pl_clips = self.pl_undo.pop()
            return 0
        if getattr(self, "undo", None):
            self.chan[:], self.ctypes[:], self.targets[:] = self.undo
            self.undo = None
        return 0

    def caption(self):
        """FL's title of the focused window. The piano roll's has no channel name (TR, FL 26.1.6: API, Win32 and UI
        Automation all give "Piano roll -"; FL only draws the name)."""
        if getattr(self, "focused", None) == "tap":
            return "FLLink Tap\ue5a0 (Master)\ue5ff"                  # as FL 26.1 shows it (TR)
        return "Piano roll -" if getattr(self, "focused", None) == 3 else "Mixer - Master"

    def listed(self) -> list:
        """The list of the browser tab FL shows. TR (FL 26.1.6): PLUGINS lists folders (-100) and plug-ins as
        "<name>.fst" (4), '3x Osc.fst' after 153 steps behind ('Synth classic', -100); STARRED is empty here."""
        tab = self.tabs[self.tab]
        if tab == "ALL":
            return self.browser
        if tab == "PLUGINS":
            if getattr(self, "plugins_tab", None) is not None:
                return self.plugins_tab
            return [("Effects", -100), ("Generators", -100)] + [r for r in self.browser if r[0].endswith(".fst")]
        return [("", -1)]

    def node(self):
        rows = self.listed()
        if self.needs_focus and getattr(self, "focused", None) != 4:
            return ("", -1)
        cap, kind = rows[min(self.cursor, len(rows) - 1)]
        if getattr(self, "filter", "") and _loose(self.filter) not in _loose(cap) and kind > -100:
            return ("", -1)                      # a search left in the field: other items are hidden, folders shown
        return cap, kind

    def clone(self):
        """Alt+C in the channel rack: a copy of the selected channel right after it."""
        if self.clone_fails:
            self.clone_fails -= 1
            return True
        c = self.selected
        self.undo = (list(self.chan), list(self.ctypes), list(self.targets))
        self.chan.insert(c + 1, self.chan[c] + " #2")
        self.ctypes.insert(c + 1, self.ctypes[c])
        self.targets.insert(c + 1, self.targets[c])
        return True

    def hotkey(self):
        self.hotkeys += 1
        assert self.last_script == "FLLinkNotes", "the shortcut would run somebody else's script"
        self.run_notes_script()
        return True

    def move_keys(self, steps):
        """FL's Alt+Left/Right: the selected mixer track swaps with its neighbour, everything that belongs to it moves."""
        if not self.keyboard:
            return False
        for _ in range(abs(steps)):
            a = self.mixer_sel; b = a + (1 if steps > 0 else -1)
            if b < 1 or b >= 7: break
            def sw(i, a=a, b=b): return b if i == a else a if i == b else i
            for d in (self.names, self.vol, self.pan, self.fx):
                va, vb = d.pop(a, None), d.pop(b, None)
                if va is not None: d[b] = va
                if vb is not None: d[a] = vb
            self.colors = {(k, sw(i) if k == "mixer" else i): v for (k, i), v in self.colors.items()}
            self.routes = {(sw(x), sw(y)): v for (x, y), v in self.routes.items()}
            self.mutes, self.solos = {sw(i) for i in self.mutes}, {sw(i) for i in self.solos}
            self.targets = [sw(t) for t in self.targets]
            self.mixer_sel = b
        return True

    def meter(self, t, channel):
        if not self.playing or (self.solos and t not in self.solos): return 0.0
        return {1: (.5, .5), 2: (.2, .1), 0: (.6, .6)}.get(t, (0, 0))[channel]

    # ---- audio: kick 60 Hz on both sides, vocal 1 kHz, 0.12 s latency ----
    def record(self, seconds, start):
        self.state_before = (self.playing, self.loop, self.sel, self.pos, set(self.solos))
        start()
        time.sleep(self.play_time)
        self.state = (self.playing, self.loop, self.sel, self.pos, set(self.solos))
        self.passes.append((set(self.solos), 0 in self.fx_off, self.pos))
        n = int(seconds * RATE); t = np.arange(n) / RATE
        out = np.zeros((n, 2))
        for tr, hz in ((1, 60), (2, 1000)):
            if tr in self.mutes or (self.solos and tr not in self.solos): continue
            g = 10 ** (self.mods["mixer"].getTrackVolume(tr, 1) / 20)
            for p in self.fx.get(tr, {}).values():
                if p.name == "Fruity Limiter" and p.mix: g *= 10 ** ((-18 + 36 * p.values.get("Gain", .5)) / 20)
            out += 0.1 * g * np.sin(2 * np.pi * hz * t)[:, None]
        lat = int(.12 * RATE)
        return np.vstack([np.zeros((lat, 2)), out[: n - lat]]) if self.playing else out * 0


def _loose(text: str) -> str:
    """This fake's search ignores case and spaces ("3x Osc" finds "3xOsc.fst"); FL's own rule is not measured."""
    return text.lower().replace(" ", "")
