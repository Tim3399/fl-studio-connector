# name=FLLink
# supportedDevices=FLLink
"""FLLink - runs inside FL Studio.

FL 2025+ gives controller scripts no sockets and no threads, so the host writes
command.json, sends one MIDI CC as a wake-up, and this script writes response.json.
A command is a list of API calls: [["mixer.setTrackVolume", [3, 0.8]], ...].
No code is executed here, only functions on the allow list.
"""
import json
import time

import arrangement
import channels
import general
import midi
import mixer
import patterns
import playlist
import plugins
import transport
import ui

try:
    import device           # REC event readback (getLinkedValue); FL's controller scripts always have it
except ImportError:
    device = None

try:
    import ilmcp            # FL 2026's own module for its assistant: places and clears effects in a given slot
except ImportError:
    ilmcp = None

VERSION = 9
BASE = r"@@BASE@@"          # filled in by `fllink install`
WAKE_STATUS = 0xBF          # CC on MIDI channel 16
WAKE_CC = 119

_MODULES = {"arrangement": arrangement, "channels": channels, "general": general,
            "mixer": mixer, "patterns": patterns, "playlist": playlist, "plugins": plugins, "transport": transport}
_UI_ALLOWED = ("launchAudioEditor", "setFocused", "getFocused", "setHintMsg", "showWindow", "hideWindow",
               "navigateBrowser", "navigateBrowserTabs", "getFocusedNodeCaption", "getFocusedNodeFileType",
               "toggleBrowserNode", "isBrowserAutoHide", "getFocusedFormCaption", "getFocusedFormID",
               "getFocusedPluginName", "getVisible", "showPicker", "enter",
               "scrollWindow")
# These open a dialog (which blocks FL's scripts) or start recording into the project.
_BLOCKED = ("transport.record", "transport.globalTransport", "general.processRECEvent",
            "general.restoreUndo", "general.restoreUndoLevel", "patterns.clearPattern")
_last_id = None
_pending = None                              # (id, results so far, ops left) to finish in OnIdle
_session = ""


def _try(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


def _slot_count(track):
    n = _try(mixer.getSlotCount, track) if hasattr(mixer, "getSlotCount") else None
    return n if isinstance(n, int) and n >= 0 else 10


def _slots(track):
    out = []
    for s in range(_slot_count(track)):
        if _try(plugins.isValid, track, s, False):
            out.append({"slot": s, "plugin": plugins.getPluginName(track, s, 0, False),
                        "mix": _try(mixer.getPluginMixLevel, track, s)})
    return out


def _display(param, track, slot):
    # The argument count differs between FL versions.
    try:
        return plugins.getParamValueString(param, track, slot, 0, False)
    except TypeError:
        return _try(plugins.getParamValueString, param, track, slot, False)


def info():
    return {"script": VERSION, "session": _session, "api": general.getVersion(), "midi_file": getattr(midi, "__file__", None),
            "tempo": mixer.getCurrentTempo() / 1000.0, "ppb": general.getRecPPB(), "ppq": general.getRecPPQ(),
            "song_seconds": transport.getSongLength(1), "song_ms": _try(transport.getSongLength, 0),
            "song_ticks": _try(transport.getSongLength, 2), "song_bars": transport.getSongLength(3),
            "title": _try(ui.getProgTitle) or "", "unsaved": bool(_try(general.getChangedFlag)),
            "playing": bool(transport.isPlaying()), "recording": bool(transport.isRecording()),
            "loop_mode": transport.getLoopMode(), "pos_ticks": transport.getSongPos(2),
            "can_select": hasattr(arrangement, "selectionSet"),
            "master_fx": bool(_try(mixer.isTrackSlotsEnabled, 0)),
            "slots": _slot_count(0), "place": ilmcp is not None and hasattr(ilmcp, "addEffect")}


def track(t):
    bands = []
    for b in range(3):
        bands.append({"gain": _try(mixer.getEqGain, t, b), "gain_db": _try(mixer.getEqGain, t, b, 1),
                      "freq": _try(mixer.getEqFrequency, t, b), "freq_hz": _try(mixer.getEqFrequency, t, b, 1),
                      "width": _try(mixer.getEqBandwidth, t, b)})
    return {"index": t, "name": mixer.getTrackName(t), "color": mixer.getTrackColor(t) & 0xFFFFFF, "volume": mixer.getTrackVolume(t),
            "volume_db": _try(mixer.getTrackVolume, t, 1), "pan": mixer.getTrackPan(t),
            "muted": bool(mixer.isTrackMuted(t)), "solo": bool(mixer.isTrackSolo(t)),
            "fx": _slots(t), "eq": bands}


def scan(every=False):
    """Every mixer track in use: master, fed by a channel, or holding a plugin. every=True: all tracks (snapshots)."""
    fed = {}
    for c in range(channels.channelCount(True)):
        fed.setdefault(_try(channels.getTargetFxTrack, c, True), []).append(channels.getChannelName(c, True))
    total = mixer.trackCount() - 1          # the last one is "Current"
    used = list(range(total)) if every else [t for t in range(total) if t == 0 or t in fed or _slots(t)]
    for t in list(used):                     # buses that used tracks send to
        for d in range(1, total):
            if d != t and d not in used and _try(mixer.getRouteSendActive, t, d):
                used.append(d)
    out = []
    for t in sorted(used):
        row = track(t)
        row["channels"] = fed.get(t, [])
        row["sends"] = [[d, _try(mixer.getRouteToLevel, t, d)] for d in used
                        if d != t and _try(mixer.getRouteSendActive, t, d)]
        out.append(row)
    return out


def targets():
    """Mixer track each channel feeds."""
    return [[c, channels.getTargetFxTrack(c, True)] for c in range(channels.channelCount(True))]


def project():
    used = [p for p in range(1, patterns.patternMax() + 1)
            if patterns.getPatternName(p) != "Pattern %d" % p or not patterns.isPatternDefault(p)]
    here = patterns.patternNumber()
    return {"channels": [[c, channels.getChannelName(c, True), channels.getChannelColor(c, True)]
                         for c in range(channels.channelCount(True))],
            "patterns": [[p, patterns.getPatternName(p), patterns.getPatternColor(p)] for p in sorted({*used, here})],
            "playlist": [[t, playlist.getTrackName(t), playlist.getTrackColor(t)]
                         for t in range(1, playlist.trackCount() + 1)]}


def peaks(tracks):
    """One sweep of the mixer meters: song position and [left, right] per track, 1.0 = 0 dBFS."""
    return [transport.getSongPos(2), [[mixer.getTrackPeaks(t, 0), mixer.getTrackPeaks(t, 1)] for t in tracks]]


def params(t, slot, start, count):
    """A page of a plugin's parameters, without the 144 MIDI slots FL adds to every VST."""
    total = plugins.getParamCount(t, slot, False)
    out = []
    for i in range(start, min(total, start + count)):
        name = plugins.getParamName(i, t, slot, False)
        if name and not (4096 <= i < 4240):
            out.append([i, name, plugins.getParamValue(i, t, slot, False), _display(i, t, slot)])
    return {"total": total, "params": out}


def param(i, t, slot):
    return [i, plugins.getParamName(i, t, slot, False), plugins.getParamValue(i, t, slot, False),
            _display(i, t, slot)]


def place(name, t, slot):
    """Load an effect from FL's plugin database into this slot. Refuses an occupied slot."""
    if ilmcp is None:
        raise RuntimeError("this FL has no ilmcp module")
    if _try(plugins.isValid, t, slot, False):
        raise ValueError("slot %d of track %d is in use" % (slot + 1, t))
    ilmcp.addEffect(name, t, slot)
    return _try(plugins.getPluginName, t, slot, 0, False) if _try(plugins.isValid, t, slot, False) else None


def clear(t, slot, name):
    """Remove the effect in this slot, only if it is the named one (its settings are lost)."""
    if ilmcp is None:
        raise RuntimeError("this FL has no ilmcp module")
    if not _try(plugins.isValid, t, slot, False) or plugins.getPluginName(t, slot, 0, False) != name:
        raise ValueError("slot %d of track %d does not hold %s" % (slot + 1, t, name))
    ilmcp.addEffect("", t, slot)
    return not _try(plugins.isValid, t, slot, False)


def save(new):
    """FL's own "Save" (new=False) or "Save new version" (new=True). Neither takes a path. The host checks first that
    the project already has a file, because saving an untitled project opens a dialog. The host only sends new=False:
    numbered copies are not allowed (at most the main project and <name>_fllink.flp)."""
    return transport.globalTransport(midi.FPT_SaveNew if new else midi.FPT_Save, 1)


def api():
    """Every public name in FL's script modules, to see what this FL version offers (fllink api)."""
    out = {}
    for name in ("arrangement", "channels", "device", "general", "launchMapPages", "mixer", "patterns", "playlist",
                 "plugins", "screen", "transport", "ui", "ilmcp", "midi"):
        try:
            module = __import__(name)
        except Exception as e:
            out[name] = "unavailable: %s" % e
            continue
        out[name] = sorted(n for n in dir(module) if not n.startswith("_"))
    return out


# general.processRECEvent stays blocked (it can record into the project); these named controls are the only ones
# FLLink sets through it, never while FL records. The value is 0..1 (REC_MIDIController: 0..2^30).
_REC = {"main_swing": "REC_MainShuffle"}


def rec(key, value=None):
    eid = getattr(midi, _REC[key])
    if value is not None:
        if transport.isRecording():
            raise RuntimeError("FL is recording; FLLink sends no control changes then")
        v = max(0.0, min(1.0, float(value)))
        general.processRECEvent(eid, round(v * (1 << 30)),
                                midi.REC_UpdateValue | midi.REC_UpdateControl | midi.REC_MIDIController)
    if device is None:
        return {"value": None, "text": None}
    return {"value": device.getLinkedValue(eid), "text": _try(device.getLinkedValueString, eid)}


_OWN = {"link.info": info, "link.track": track, "link.scan": scan, "link.project": project, "link.targets": targets, "link.peaks": peaks, "link.params": params,
        "link.param": param, "link.slots": _slots, "link.place": place, "link.clear": clear, "link.save": save, "link.api": api,
        "link.rec": rec}


def _resolve(name):
    if name in _OWN:
        return _OWN[name]
    module, _, func = name.partition(".")
    if name in _BLOCKED or func.startswith("_"):
        raise ValueError("not allowed: " + name)
    if module == "ui" and func in _UI_ALLOWED:
        return getattr(ui, func)
    if module in _MODULES:
        return getattr(_MODULES[module], func)
    raise ValueError("not allowed: " + name)


def _run(ops, results=None):
    """Run the calls in order. Returns (results, ops left): FL 2026 refuses some calls (pattern name and length)
    while it handles a MIDI message ("Operation unsafe at current time"); those and the rest go on in OnIdle."""
    results = results if results is not None else []
    for n, (name, args) in enumerate(ops):
        try:
            value = _resolve(name)(*args)
            json.dumps(value)
            results.append({"ok": True, "v": value})
        except Exception as e:
            if "unsafe" in str(e).lower() and not _in_idle:
                return results, ops[n:]
            results.append({"ok": False, "e": "%s: %s: %s" % (name, type(e).__name__, e)})
            break                            # later calls may rely on this one
    return results, []


_in_idle = False


def _answer(cmd_id, results):
    with open(BASE + "/response.json", "w", encoding="utf-8") as f:
        f.write(json.dumps({"id": cmd_id, "results": results}))


def OnIdle():
    global _pending, _in_idle
    if _pending is None:
        return
    cmd_id, results, ops = _pending
    _pending = None
    _in_idle = True
    try:
        results, _ = _run(ops, results)
    finally:
        _in_idle = False
    _answer(cmd_id, results)


def OnInit():
    global _session
    _session = str(time.time())
    print("FLLink %d ready: %s" % (VERSION, BASE))


def OnMidiMsg(event):
    global _last_id, _pending
    if event.status != WAKE_STATUS or event.data1 != WAKE_CC:
        return
    event.handled = True
    if event.data2 == 0:
        return
    try:
        with open(BASE + "/command.json", encoding="utf-8") as f:
            cmd = json.load(f)
    except Exception:
        return                               # half written: the host wakes us again
    if cmd.get("id") == _last_id:
        return                               # repeated wake-up: never run a command twice
    _last_id = cmd.get("id")
    _pending = None                          # the host gave up on it and reported a failure: never run it late
    results, left = _run(cmd.get("ops", []))
    if left:
        _pending = (_last_id, results, left)  # OnIdle answers
        return
    _answer(_last_id, results)
