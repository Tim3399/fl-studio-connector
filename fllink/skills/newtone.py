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


OTHER_WAYS = ('Nothing was saved or changed. Give the audio file itself (fl.tuning("C:/.../take.wav")), or a solo '
              'recording: fl.tuning(fl.listen((17, 25), solo="Vocals", hear=False)).')


def _last_save(fl, ch) -> tuple[Path, score.Song, bool]:
    """(project file, its content, stale) as last saved, without saving. stale: FL has changes that are not in it.
    A channel that the file does not hold under the same number and name is refused: its audio file would be a guess."""
    try:
        file, unsaved = fl._project_file()
        song = score.read_flp(file)
    except (ValueError, OSError) as e:
        raise FLError(f"FLLink finds the audio file of a channel only in the saved project: {e} {OTHER_WAYS}") from None
    if unsaved:
        name, count = fl.bridge.batch([("channels.getChannelName", [ch.index, True]), ("channels.channelCount", [True])])
        known = song.channels.get(ch.index, {}).get("name")
        twice = sum(c["name"] == name for c in song.channels.values()) > 1
        if known != name or (twice and len(song.channels) != count):     # new channels at the end do no harm
            raise FLError(f"The project was changed since it was last saved, and channel {ch.index} ({name!r}) is not the "
                          f"same there ({known!r}, {len(song.channels)} channels instead of {count}), so its audio file "
                          f"is unknown. {OTHER_WAYS}")
    return file, song, unsaved


def _sample(fl, index: int, saved) -> Path:
    file, song = saved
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
    extra: dict = {}
    if isinstance(source, Clip):
        file = Path(source.path)
    elif isinstance(source, Path) or (isinstance(source, str) and Path(source).expanduser().is_file()):
        file = Path(source).expanduser()
    else:
        ch = fl.channel(source)
        project, song, stale = _last_save(fl, ch)
        file = _sample(fl, ch.index, (project, song))
        extra = {"stale": stale}
        if stale:
            extra["note"] = ("The project has unsaved changes; this is the channel's audio file as of the last save. If it "
                             "was replaced since, give the file or a solo recording instead.")
    return {"file": str(file), **extra, **pitchtrack.tuning(*_read(file), key=key)}


def _spans(song: score.Song, channel: int) -> list[dict]:
    """Clips of a channel in ticks: "origin" is where the audio file's first sample would lie, None if that is not
    certain ("why": stretched, tempo changes). "source" is the second of the file at the clip's start, None if only the
    origin is known. "on": the playlist track's switch (None: not readable)."""
    out = []
    for c in song.clips:
        if c["channel"] == channel:
            source = c["source_ms"][0] / 1000 if "source_ms" in c else 0.0 if c["cut"] == 0 else None
            out.append({"start": c["start"], "end": c["start"] + c["length"], "track": c["track"], "source": source,
                        "origin": None if c["cut"] is None else c["start"] - c["cut"], "why": c.get("cut_unknown", ""),
                        "on": song.lanes.get(c["track"])})
    return out


def _uncovered(song: score.Song, spans: list[dict], new: int) -> list[dict]:
    """The spans that no clip of `new` replaces: same audio position (1/16 beat), whole range. A new clip on a
    switched-off playlist track replaces nothing that sounds."""
    slack = song.ppq / 16
    return [o for o in spans if not any(
        None not in (n["origin"], o["origin"]) and abs(n["origin"] - o["origin"]) <= slack
        and n["start"] <= o["start"] + slack and n["end"] >= o["end"] - slack and (n["on"] is not False or o["on"] is False)
        for n in _spans(song, new))]


def _load(fl, track) -> int:
    """The slot of NewTone on this mixer track; loaded into the next free slot if it is not there yet."""
    for s in fl.bridge.call("link.slots", track.index):
        if s["plugin"].lower() == PLUGIN.lower():
            return s["slot"]
    return track.add(PLUGIN).slot


def _work(rows: list[dict], within: float) -> tuple[list[dict], list[dict], bool]:
    """(notes to move by hand, notes that count when the result is measured, CENTER for all?). CENTER is one knob for
    the whole file and also flattens slides and wide vibrato, so it is only used when every note is steady. Otherwise
    each note that is off is moved on its own and slides stay as sung."""
    def off(r):
        return abs(r["midi"] - r["target_midi"]) * 100
    wrong = [r for r in rows if r["target_midi"] != round(r["midi"])]
    if all(r["steady"] for r in rows):
        return wrong, rows, any(off(r) > within for r in rows)
    moves = [r for r in rows if r["steady"] and (off(r) > within or r in wrong)]
    return moves, moves, False


def _match(fl, old, new) -> dict:
    """The new clip's channel takes the original's mixer track, volume, pan and pitch: "Send to playlist" makes a plain
    new channel, which would miss the vocal chain. Read back; stereo and what FLLink cannot see is reported."""
    b = fl.bridge
    get = [("channels.getTargetFxTrack", [True]), ("channels.getChannelVolume", [False, True]),
           ("channels.getChannelPan", [True]), ("channels.getChannelPitch", [1, True])]

    def read(i):
        return b.batch([(n, [i, *a]) for n, a in get])
    want = read(old.index)
    track, volume, pan, pitch = want
    b.batch([("channels.setTargetFxTrack", [new.index, track, True]),
             ("channels.setChannelVolume", [new.index, volume, 0, True]),
             ("channels.setChannelPan", [new.index, pan, 0, True]),
             ("channels.setChannelPitch", [new.index, pitch, 1, 0, True])])
    got = read(new.index)
    names = ("mixer track", "volume", "pan", "pitch")
    wrong = [f"{n} {g!r} instead of {w!r}" for n, w, g in zip(names, want, got) if abs(g - w) > 1e-3]
    if wrong:
        raise FLError(f"FL did not give {new.name!r} the settings of {old.name!r}: {', '.join(wrong)}.")
    return {"mixer_track": track, "volume": volume, "pan": pan, "pitch": pitch}


def _chosen(song: score.Song, channel: int, bars) -> list[dict]:
    """The clips of the channel that reach into `bars`; all without bars."""
    spans = _spans(song, channel)
    if bars is None:
        return spans
    bar = song.beats_per_bar * song.ppq
    lo, hi = (bars[0] - 1) * bar, (bars[1] - 1) * bar
    return [s for s in spans if s["start"] < hi and s["end"] > lo]


def _same_clip(a: dict, b: dict) -> bool:
    return all(a[k] == b[k] for k in ("start", "end", "origin", "source", "track"))


def newtone(fl, channel, key: str | None = None, within: float = 15, timeout: float | None = None, bars=None,
            plan: list[dict] | None = None, preview: bool = False) -> dict:
    """See TuningCommands.newtone."""
    from .. import tap
    ch = fl.channel(channel)
    wait = timeout or fl.ask_timeout
    b = fl.bridge
    if ch.index not in _audio_channels(fl):
        raise FLError(f"Channel {ch.name!r} is not an audio clip. NewTone edits recorded audio; correct an "
                      "instrument's notes with fl.pattern(...).fit_scale.")
    project, song, stale = _last_save(fl, ch)
    file = _sample(fl, ch.index, (project, song))
    audio, rate = _read(file)
    before = pitchtrack.tuning(audio, rate, key)
    if not before["notes"]:
        raise FLError(f"FLLink hears no single clear pitch in {file.name}: NewTone needs one voice at a time "
                      "(no chords, drums or full mixes). Nothing was changed.")
    if plan is not None:
        moves = _from_plan(plan, before["notes"], file)
        checked, center = moves, False
    else:
        moves, checked, center = _work(before["notes"], within)
    places = _chosen(song, ch.index, bars)
    if bars is not None and not places:
        raise FLError(f"{ch.name!r} has no clip in bars {bars[0]:g}-{bars[1]:g} of the saved project. Nothing was changed.")
    slides = sum(not r["steady"] for r in before["notes"])
    result = {"channel": ch.name, "file": str(file), "before_cents": before["off_cents"], "moved": len(moves),
              "center_all": center, "left_as_sung": slides, "stale": stale}
    if not moves and not center:
        return {**result, "needed": False, "after_cents": before["off_cents"]}
    if preview:
        return {**result, "needed": True, "after_cents": None, "moves": [_step(r) for r in moves]}
    if lost := [s for s in places if s["origin"] is None]:
        bar = song.beats_per_bar * song.ppq
        raise FLError(f"FLLink cannot tell where the recording starts under the clip of {ch.name!r} at bar "
                      f"{1 + lost[0]['start'] / bar:g} ({lost[0]['why']}), so it could not check the replacement. Nothing was "
                      "changed. preview=True still lists the notes.")

    track = fl.track(b.call("channels.getTargetFxTrack", ch.index, True))
    slot = _load(fl, track)

    def ask(text, done=lambda: None, **kw):
        b.call("mixer.focusEditor", track.index, slot)
        return tap.ask_until(fl, text, done, wait, **kw)

    ask(f"In NewTone (mixer track {track.index}, slot {slot + 1}): load the file '{file.name}' (File > Load sample, "
        f"folder {file.parent})" + (", then turn the CENTER knob up to 100 %." if center else
                                    " and leave the CENTER knob at 0: it would flatten the slides.") + " Then click Done.",
        every=0.5, confirm="Done", what="loading the recording into NewTone")
    for at in range(0, len(moves), PER_CARD):
        rows = ", ".join(_step(r) for r in moves[at: at + PER_CARD])
        ask(f"In NewTone, move these notes up or down ({at // PER_CARD + 1} of {-(-len(moves) // PER_CARD)}): {rows}. "
            "Dragging snaps to semitones; hold Alt and drag the middle of the note for cents. Listen to each before and "
            "after; Ctrl+Z takes a move back, and a note you like as sung may stay. Then click Done.", every=0.5, confirm="Done", what="moving notes in NewTone")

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
    replaced, wanted = False, None                          # is one of the original's clips gone already?
    try:
        new.rename(f"{ch.name} tuned")
        settings = _match(fl, ch, new)
        saved = _saved(fl)                                  # the new clip's file is only named in the saved project
        tuned_file = _sample(fl, index, saved)
        tuned, tuned_rate = _read(tuned_file)
        skipped = _skipped(tuned, tuned_rate, moves, within) if not center else []
        if skipped and len(skipped) == len(moves):
            raise FLError("None of the notes was moved, so there is nothing to replace. The original plays as before.")
        checked = [r for r in checked if r not in skipped]
        after = _measure(audio, rate, tuned, tuned_rate, before["notes"], checked, within)
        result.update(moved=len(moves) - len(skipped), skipped=[_step(r) for r in skipped])
        result.update(needed=True, after_cents=after["off_cents"], tuned_channel=index, tuned_file=str(tuned_file),
                      settings=settings, not_checked=["fades and the volume envelope of the playlist clip"])
        song = saved[1]
        old_spans = _spans(song, ch.index)
        wanted = _chosen(song, ch.index, bars)
        partial = len(wanted) < len(old_spans)
        bar = song.beats_per_bar * song.ppq

        def placed():
            return fl.info().get("unsaved") and not _uncovered(_saved(fl)[1], wanted, index)
        if missing := _uncovered(song, wanted, index):
            where = ", ".join(f"bar {1 + o['origin'] / bar:g} (for the clip on track {o['track']})" for o in missing[:4])
            ask(f"In FL's playlist, place '{new.name}' so that it starts at {where}, in full length, on a free track. "
                + (f"{len(missing)} places in all. " if len(missing) > 4 else "")
                + ("" if partial else f"FLLink then mutes '{ch.name}' by itself."), placed, every=2,
                what=f"placing {new.name!r}")
        if partial:                                         # the channel plays elsewhere too: never mute it as a whole
            keep = [o for o in old_spans if not any(_same_clip(o, w) for w in wanted)]

            def removed():
                if not fl.info().get("unsaved"):
                    return False
                now = _spans(_saved(fl)[1], ch.index)
                return len(now) == len(keep) and all(any(_same_clip(k, n) for n in now) for k in keep)
            where = ", ".join(f"bar {1 + o['start'] / bar:g} on track {o['track']}" for o in wanted)
            ask(f"In FL's playlist, delete the original clip of '{ch.name}' at {where} (right-click it). Leave its other "
                f"{len(keep)} clips alone: '{ch.name}' goes on playing there.", removed, every=2,
                what=f"deleting the replaced clip of {ch.name!r}")
            replaced = True
            if _uncovered(_saved(fl)[1], wanted, index):
                raise FLError(f"{new.name!r} no longer covers the replaced clips. Press Ctrl+Z in FL.")
        elif ch.mute(True):
            replaced = True
        else:
            raise FLError(f"FL did not mute {ch.name!r}.")
    except BaseException:
        if not replaced and _still_there(fl, ch.index, wanted):
            new.mute(True)                                  # else both would play; the original goes on as before
        raise
    fl.save()
    return {**result, "original_muted": not partial, "original_plays_elsewhere": len(old_spans) - len(wanted)}


def _still_there(fl, channel: int, wanted: list[dict] | None) -> bool:
    """Do the original's clips still lie where they were, by the last save? Only then may the new clip be muted."""
    if not wanted:
        return True
    try:
        now = _spans(score.read_flp(fl._project_file()[0]), channel)
    except (ValueError, OSError, FLError):
        return False
    return all(any(_same_clip(w, n) for n in now) for w in wanted)


def _step(r: dict) -> str:
    """One move for the user: "at 12.3 s A4 -41 cents to A4"."""
    cents = round((r["target_midi"] - r["midi"]) * 100)
    return f"at {r['start']:.1f} s {r['note']} to {r['target']} ({cents:+d} cents)"


def _from_plan(plan: list[dict], notes: list[dict], file: Path) -> list[dict]:
    """The notes of this file that a plan of fl.compare_voices names, with the plan's targets."""
    out = []
    for p in plan:
        at = p.get("source_time")
        if at is None:
            raise FLError(f"The plan's place at bar {p.get('bar')} has no time in the audio file, because FLLink could not "
                          "match the playlist clip with the recording. Move that note by ear. Nothing was changed.")
        if p.get("file") and Path(p["file"]).name != file.name:
            raise FLError(f"The plan is for {Path(p['file']).name}, this channel plays {file.name}. Nothing was changed.")
        end = at + p["length"]
        hits = [n for n in notes if min(end, n["start"] + n["length"]) - max(at, n["start"]) > 0.4 * min(p["length"], n["length"])]
        if not hits:
            raise FLError(f"FLLink hears no steady note at {at:.2f} s in {file.name}. Nothing was changed.")
        note = min(hits, key=lambda n: abs(n["start"] - at))
        out.append({**note, "target_midi": p["target_midi"], "target": pitchtrack.name(p["target_midi"])})
    return out


def _skipped(tuned, rate, moves: list[dict], within: float) -> list[dict]:
    """The moves the user left out: these notes still have the pitch they were sung at."""
    return [r for r in moves if abs(r["midi"] - r["target_midi"]) * 100 > within
            and not pitchtrack.against(tuned, rate, [{**r, "target_midi": r["midi"]}])["missed"]
            and pitchtrack.against(tuned, rate, [r])["off_cents"] > 0.6 * abs(r["midi"] - r["target_midi"]) * 100]


def _measure(audio, rate, tuned, tuned_rate, notes: list[dict], checked: list[dict], within: float) -> dict:
    """The corrected file against the targets; what was not to be moved must be as before. FLError if not."""
    if abs(len(tuned) / tuned_rate - len(audio) / rate) > 0.25:
        raise FLError(f"The corrected audio is not right: the new clip is {len(tuned) / tuned_rate:.1f} s long, the "
                      f"recording {len(audio) / rate:.1f} s (was only a selection sent?). The original plays as before.")
    problem, after = "", pitchtrack.against(tuned, tuned_rate, checked)
    if after["off_cents"] is None or after["off_cents"] > within or after["missed"]:
        problem = (f"it is {after['off_cents']} cents off (want at most {within:g}) and misses {len(after['missed'])} "
                   f"notes: {after['missed'][:6]}")
    others = [{**r, "target_midi": r["midi"]} for r in notes if r["steady"] and not any(r["start"] == c["start"] for c in checked)]
    if not problem and others:
        moved = pitchtrack.against(tuned, tuned_rate, others)["missed"]
        if moved:
            problem = f"notes that were to stay as sung changed: {moved[:6]}"
    if problem:
        raise FLError(f"The corrected audio is not right: {problem}. The original plays as before; fl.newtone again asks "
                      "the user once more.")
    return after


class TuningCommands:
    def tuning(self, source, key: str | None = None) -> dict:
        """Which notes a single voice sings and how far off they are, measured by FLLink. source: an audio clip
        channel ("Lead Vox"; its file as of the last save, "stale": True if FL has unsaved changes), a recording (fl.listen(bars, solo="Vocals",
        hear=False)) or a file path. key="A minor" measures against that scale, else against the nearest semitone.
        {"file", "notes": [{"start" (s), "length", "note", "cents", "target", "spread", "steady" (False: a slide or wide
        vibrato), ...}], "off_cents" (median), "worst" (5 notes), "voiced" (0..1), "keys"}. Not for chords or full mixes.
        Never saves the project and changes nothing in FL."""
        return tuning(self, source, key)

    def newtone(self, channel, key: str | None = None, within: float = 15, timeout: float | None = None,
                bars: tuple[float, float] | None = None, plan: list[dict] | None = None, preview: bool = False) -> dict:
        """Correct the pitch of an audio clip channel in NewTone. FLLink measures it, loads NewTone on its mixer
        track, FLLink Tap asks the user for the clicks inside NewTone (load, notes to move, Send to playlist), then
        FLLink measures the new audio clip, gives it the original's mixer track, volume, pan and pitch, and mutes the
        original once the new one lies in its place. CENTER is only used for all if no note slides.
        preview=True only lists the moves. plan=r["plan"]["double"] of fl.compare_voices moves only those notes.
        bars=(41, 49) replaces only the clips there: the channel is not muted and goes on playing elsewhere.
        {"needed", "before_cents", "after_cents", "moved", "tuned_channel", ...}; needed=False when nothing is more than
        `within` cents off. FLError if the result misses the targets; the original then plays on. Measuring saves
        nothing; the project is saved from the moment the new clip has arrived. A clip that is time-stretched or
        pitched in FL is corrected without that stretch."""
        return newtone(self, channel, key, within, timeout, bars, plan, preview)
