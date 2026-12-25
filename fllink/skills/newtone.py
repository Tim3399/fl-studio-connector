"""Pitch of a recorded voice: measure it (fl.tuning) and correct it in NewTone (fl.newtone), checked by measurement.

NewTone is an editor with its own window. FL's script API can load it, but has no function for its notes, its file
menu or its export. So FLLink measures which notes are off, loads NewTone, and FLLink Tap asks the user for the few
clicks inside it; the corrected audio comes back as a new audio clip ("Send to playlist"), whose file FLLink finds in
the saved project and measures against the targets. The original clip and file stay; the channel is only muted once
the new clip lies where the old one was.
[Live untested: NewTone's name in the plug-in database, the new channel's type and its file in the saved project.]
"""
from __future__ import annotations

from pathlib import Path

from .. import pitchtrack, plugindb, paths, score
from ..audio import Clip
from ..bridge import FLError
from ..sections import inserted

PLUGIN = "NewTone"
AUDIO_CLIP = 4                                  # midi.CT_AudioClip
PER_CARD = 4                                    # notes to move that fit on one card of FLLink Tap


def _read(source) -> tuple:
    import soundfile as sf
    try:
        return sf.read(str(source), always_2d=True)
    except Exception as e:
        raise FLError(f"FLLink cannot read the audio file {source}: {e}") from None


def _resolve(text: str, project: Path, midi_file: str | None) -> Path:
    """The file behind a sample path in a project: absolute, with FL's folder variables, or next to the project."""
    tail = text.replace("\\", "/").rsplit("%", 1)[-1].lstrip("/")
    if text.startswith("%"):
        bases = [paths.user_data() / "FL Studio", paths.user_data(), plugindb.fl_root(midi_file)]
        tries = [b / tail for b in bases if b]
    else:
        tries = [Path(text), project.parent / text]
    tries.append(project.parent / Path(tail).name)
    for p in tries:
        if p.is_file():
            return p
    raise FLError(f"The audio file {text!r} from the saved project was not found on this computer.")


def _saved(fl) -> tuple[Path, score.Song]:
    fl.save()
    file, _ = fl._project_file()
    return file, score.read_flp(file)


def _sample(fl, index: int, saved=None) -> Path:
    file, song = saved or _saved(fl)
    text = song.channels.get(index, {}).get("sample")
    if not text:
        raise FLError(f"Channel {index} has no audio file in the saved project.")
    return _resolve(text, file, fl.info()["midi_file"])


def _audio_channels(fl) -> list[int]:
    n = fl.bridge.call("channels.channelCount", True)
    kinds = fl.bridge.batch([("channels.getChannelType", [i, True]) for i in range(n)])
    return [i for i, k in enumerate(kinds) if k == AUDIO_CLIP]


def tuning(fl, source, key: str | None = None) -> dict:
    """See TuningCommands.tuning."""
    if isinstance(source, Clip):
        file = Path(source.path)
    elif isinstance(source, Path) or (isinstance(source, str) and Path(source).expanduser().is_file()):
        file = Path(source).expanduser()
    else:
        file = _sample(fl, fl.channel(source).index)
    return {"file": str(file), **pitchtrack.tuning(*_read(file), key=key)}


def _spans(song: score.Song, channel: int) -> list[dict]:
    """Clips of a channel in ticks: "origin" is where the audio file's first sample would lie."""
    out = []
    for c in song.clips:
        if c["channel"] == channel:
            cut = c["cut"] if c["cut"] is not None else round((c["cut_beats"] or 0) * song.ppq)
            out.append({"start": c["start"], "end": c["start"] + c["length"], "origin": c["start"] - cut,
                        "track": c["track"]})
    return out


def _uncovered(song: score.Song, old: int, new: int) -> list[dict]:
    """Clips of `old` that no clip of `new` replaces: same audio position (1/16 beat), whole range."""
    slack = song.ppq / 16
    return [o for o in _spans(song, old) if not any(
        abs(n["origin"] - o["origin"]) <= slack and n["start"] <= o["start"] + slack and n["end"] >= o["end"] - slack
        for n in _spans(song, new))]


def _load(fl, track) -> int:
    """The slot of NewTone on this mixer track; loaded into the next free slot if it is not there yet."""
    for s in fl.bridge.call("link.slots", track.index):
        if s["plugin"].lower() == PLUGIN.lower():
            return s["slot"]
    return track.add(PLUGIN).slot


def newtone(fl, channel, key: str | None = None, within: float = 15, timeout: float | None = None) -> dict:
    """See TuningCommands.newtone."""
    from .. import tap
    ch = fl.channel(channel)
    wait = timeout or fl.ask_timeout
    b = fl.bridge
    if ch.index not in _audio_channels(fl):
        raise FLError(f"Channel {ch.name!r} is not an audio clip. NewTone edits recorded audio; correct an "
                      "instrument's notes with fl.pattern(...).fit_scale.")
    file = _sample(fl, ch.index)
    audio, rate = _read(file)
    before = pitchtrack.tuning(audio, rate, key)
    if not before["notes"]:
        raise FLError(f"FLLink hears no single clear pitch in {file.name}: NewTone needs one voice at a time "
                      "(no chords, drums or full mixes). Nothing was changed.")
    moves = [r for r in before["notes"] if r["target_midi"] != round(r["midi"])]
    result = {"channel": ch.name, "file": str(file), "before_cents": before["off_cents"], "moved": len(moves)}
    if not moves and before["off_cents"] <= within:
        return {**result, "needed": False, "after_cents": before["off_cents"]}

    track = fl.track(b.call("channels.getTargetFxTrack", ch.index, True))
    slot = _load(fl, track)

    def ask(text, done=lambda: None, **kw):
        b.call("mixer.focusEditor", track.index, slot)
        return tap.ask_until(fl, text, done, wait, **kw)

    ask(f"In NewTone (mixer track {track.index}, slot {slot + 1}): load the file '{file.name}' (File > Load sample, "
        f"folder {file.parent}), then turn the CENTER knob up to 100 %. Then click Done.", every=0.5, confirm="Done",
        what="loading the recording into NewTone")
    for at in range(0, len(moves), PER_CARD):
        rows = ", ".join(f"at {r['start']:.1f} s {r['note']} to {r['target']}" for r in moves[at: at + PER_CARD])
        ask(f"In NewTone, drag these notes up or down ({at // PER_CARD + 1} of {-(-len(moves) // PER_CARD)}): {rows}. "
            "Then click Done.", every=0.5, confirm="Done", what="moving notes in NewTone")

    def channels():
        n = b.call("channels.channelCount", True)
        rows = b.batch([op for i in range(n) for op in (("channels.getChannelName", [i, True]),
                                                         ("channels.getChannelType", [i, True]))])
        return list(zip(rows[::2], rows[1::2]))
    known = channels()

    def fresh():
        now = channels()
        at = inserted(known, now)                           # FL may put it between the others
        return at + 1 if at is not None and now[at][1] == AUDIO_CLIP else None      # +1: channel 0 is an answer
    index = ask("In NewTone, select nothing and click 'Send to playlist' (Edit menu: Send to playlist as audio clip). "
                "FLLink sees the new audio clip by itself.", fresh, every=1,
                what="sending the corrected audio to the playlist") - 1
    if index <= ch.index:
        ch = fl.channel(ch.index + 1)                       # it moved up
    new = fl.channel(index)
    new.rename(f"{ch.name} tuned")
    saved = _saved(fl)
    tuned_file = _sample(fl, index, saved)
    tuned, tuned_rate = _read(tuned_file)
    problem = None
    if abs(len(tuned) / tuned_rate - len(audio) / rate) > 0.25:
        problem = (f"the new clip is {len(tuned) / tuned_rate:.1f} s long, the recording {len(audio) / rate:.1f} s "
                   "(was only a selection sent?)")
        after = {"off_cents": None, "missed": []}
    else:
        after = pitchtrack.against(tuned, tuned_rate, before["notes"])
        if after["off_cents"] is None or after["off_cents"] > within or after["missed"]:
            problem = (f"it is {after['off_cents']} cents off (want at most {within:g}) and misses "
                       f"{len(after['missed'])} notes: {after['missed'][:6]}")
    if problem:
        new.mute(True)
        raise FLError(f"The corrected audio '{new.name}' is not right: {problem}. FLLink muted it; {ch.name!r} plays as "
                      "before. fl.newtone again asks the user once more.")
    result.update(needed=True, after_cents=after["off_cents"], tuned_channel=index, tuned_file=str(tuned_file))

    song = saved[1]
    left = _uncovered(song, ch.index, index)
    if left:
        bar = song.beats_per_bar * song.ppq
        where = ", ".join(f"bar {1 + o['origin'] / bar:g} (for the clip on track {o['track']})" for o in left[:4])

        def placed():
            return fl.info().get("unsaved") and not _uncovered(_saved(fl)[1], ch.index, index)
        ask(f"In FL's playlist, place '{new.name}' so that it starts at {where}, in full length, on a free track. "
            + (f"{len(left)} places in all. " if len(left) > 4 else "") + f"FLLink then mutes '{ch.name}' by itself.",
            placed, every=2, what=f"placing {new.name!r}")
    if not ch.mute(True):
        raise FLError(f"FL did not mute {ch.name!r}: it and {new.name!r} now play together. Mute one of them.")
    fl.save()
    return {**result, "original_muted": True}


class TuningCommands:
    def tuning(self, source, key: str | None = None) -> dict:
        """Which notes a single voice sings and how far off they are, measured by FLLink. source: an audio clip
        channel ("Lead Vox"; saves the project to find its file), a recording (fl.listen(bars, solo="Vocals",
        hear=False)) or a file path. key="A minor" measures against that scale, else against the nearest semitone.
        {"file", "notes": [{"start" (s), "length", "note", "cents", "target", "spread", ...}], "off_cents" (median),
        "worst" (5 notes), "voiced" (0..1), "keys"}. Not for chords or full mixes. Changes nothing in FL."""
        return tuning(self, source, key)

    def newtone(self, channel, key: str | None = None, within: float = 15, timeout: float | None = None) -> dict:
        """Correct the pitch of an audio clip channel in NewTone. FLLink measures it, loads NewTone on its mixer
        track, FLLink Tap asks the user for the clicks inside NewTone (load, Center, notes to move into `key`, Send to
        playlist), then FLLink measures the new audio clip and mutes the original once the new one lies in its place.
        {"needed", "before_cents", "after_cents", "moved", "tuned_channel", ...}; needed=False when the recording is
        already within `within` cents. FLError (original untouched) if the result misses the targets. Saves the
        project. A clip that is time-stretched or pitched in FL is corrected without that stretch."""
        return newtone(self, channel, key, within, timeout)
