"""De-essing: find the sharp S sounds of a voice (fl.sibilance) and tame them (fl.deess), checked by measurement.

FL has no de-esser of its own. Its makers name Fruity Multiband Compressor and Maximus for the job, because a
compressor on the sibilant range acts only while an S is too loud, where an EQ would dull the whole track
(https://www.image-line.com/fl-studio-news/de-essing-options-in-fl-studio). FLLink takes Fruity Multiband Compressor:
its high band from a frequency upward, or its mid band for a narrow range, the other bands uncompressed.

The threshold cannot be computed exactly: the recording is taken at the master, behind faders and buses, and how the
plug-in detects its level is not documented. So FLLink estimates it, records, measures how much the sibilants dropped
and corrects the threshold until that matches. [Live untested.]
"""
from __future__ import annotations

import time
from pathlib import Path

from .. import sibilance
from ..audio import RATE, Clip
from ..bridge import FLError

RATIO, ATTACK, RELEASE = 4.0, 1.0, 80.0         # fast attack for T, longer release for S (FL manual, Maximus tutorial)
TOLERANCE = 1.0                                 # dB between wanted and measured reduction
DULL = -1.5                                     # voice_highs_db below this: the voice itself loses brightness
LOW_SPLIT = 200.0                               # between two uncompressed bands


def _analyse(source, fl, bars) -> dict:
    if isinstance(source, (Clip, Path)) or (isinstance(source, str) and Path(source).expanduser().is_file()):
        import soundfile as sf
        file = source.path if isinstance(source, Clip) else Path(source).expanduser()
        try:
            x, rate = sf.read(str(file), always_2d=True)
        except Exception as e:
            raise FLError(f"FLLink cannot read the audio file {file}: {e}") from None
        return {"file": str(file), **sibilance.find(x, rate)}
    import soundfile as sf
    clip = fl.listen(bars, solo=source, hear=False, offline=False)
    i = fl.info()
    x, rate = sf.read(str(clip.path), always_2d=True)
    return {"file": str(clip.path), **sibilance.find(x, rate, 1 if bars == "full" else bars[0], _bar(i))}


def _bar(info: dict) -> float:
    return info["ppb"] / info["ppq"] * 60 / info["tempo"]


def _take(fl, t, bars, slot: int, bypass: bool):
    """One solo recording without the effects behind `slot`. bypass: the slot itself is at mix 0 too. Returns the
    sound and what of this track lay behind the slot."""
    from ..dynamics import _mixes, behind
    with fl._section(bars, 1) as (record, _seconds, rows, _i):
        off = behind(rows, t.index, slot)
        own = [(t.index, s, m) for n, s, m in off if n == t.index]
        if bypass:
            mix = float(fl.bridge.call("mixer.getPluginMixLevel", t.index, slot))
            off = [*off, (t.index, slot, mix)]
        with _mixes(fl, off):
            time.sleep(fl.pause)
            x, _, _ = record(t.index)
    fl._check(x)
    return x, own


def _by_hand(fl, fx, wanted: dict[str, str], timeout: float) -> None:
    """The controls FLLink could not set by script: FLLink Tap asks the user for them."""
    from .. import tap
    from ..fx.multiband import EDGES
    steps = []
    for key, text in wanted.items():
        band, control = key.split(" ", 1)
        steps.append(f"{EDGES[control]} {text}" if band == "filter" else f"{band.upper()} {control} {text}")
    fl.bridge.call("mixer.focusEditor", fx.track.index, fx.slot)
    tap.ask_until(fl, f"In Fruity Multiband Compressor on mixer track {fx.track.index} ('{fx.track.name}', slot "
                      f"{fx.slot + 1}), set: {', '.join(steps)}. Then click Done.", lambda: None, timeout, every=0.5,
                  what="setting the de-esser", confirm="Done")
    for key, text in wanted.items():
        fx.problems.pop(key, None)
        fx.report[key] = f"{text} (set by the user, not readable by script)"


def _configure(fx, band: str, lo: float, hi: float, threshold: float) -> dict[str, str]:
    """Set the plug-in up; returns what it did not take, as {control: value for the user}."""
    values = {f"{band} threshold": f"{threshold:g} dB", f"{band} ratio": f"{RATIO:g}:1", f"{band} attack": f"{ATTACK:g} ms",
              f"{band} release": f"{RELEASE:g} ms", f"{band} gain": "0 dB"}
    others = [b for b in ("low", "mid", "high") if b != band]
    fx.neutral(*others)
    for b in others:
        values.update({f"{b} ratio": "1:1", f"{b} gain": "0 dB"})
    split = (LOW_SPLIT, lo) if band == "high" else (lo, hi)
    fx.crossovers(*split)
    values.update(dict(zip(("filter low_to", "filter mid_from", "filter mid_to", "filter high_from"),
                           (f"{split[0]:g} Hz", f"{split[0]:g} Hz", f"{split[1]:g} Hz", f"{split[1]:g} Hz"))))
    fx.band(band, threshold=threshold, ratio=RATIO, attack=ATTACK, release=RELEASE, gain=0)
    return {k: v for k, v in values.items() if k in fx.problems}


def _range(freq, found: dict) -> tuple[str, float, float]:
    """(band of the plug-in, from Hz, to Hz)."""
    if freq is None:
        return "high", float(min(max(found["from_hz"], 3500), 9000)), 20000.0
    if isinstance(freq, (int, float)):
        return "high", float(freq), 20000.0
    return "mid", float(freq[0]), float(freq[1])


def _check_freq(freq) -> None:
    ends = [freq] if isinstance(freq, (int, float)) else list(freq or [])
    if len(ends) > 2 or ends != sorted(set(ends)) or any(not 2000 <= f <= 16000 for f in ends) or (
            freq is not None and not ends):
        raise ValueError("freq is one frequency (everything above it) or (from, to), between 2000 and 16000 Hz.")


def deess(fl, track, bars, reduce: float = 5, freq=None, slot: int | None = None, passes: int = 4,
          timeout: float | None = None) -> dict:
    """See DeessCommands.deess."""
    from ..dynamics import MATCH, align
    from ..fx.multiband import MultibandCompressor, is_deesser
    if not 1 <= reduce <= 15:
        raise ValueError("reduce is 1 to 15 dB.")
    if passes < 1:
        raise ValueError("passes is at least 1.")
    _check_freq(freq)
    t = fl.track(track)
    if t.index == 0:
        raise ValueError("De-ess the vocal's own mixer track: on the master, cymbals count as sibilants too.")
    rack = [f for f in t.fx if isinstance(f, MultibandCompressor)]
    if slot is not None:
        rack = [f for f in rack if f.slot == slot]
        if not rack:
            raise ValueError(f"Slot {slot} of {t.name!r} holds no Fruity Multiband Compressor: "
                             f"{[(f.slot, f.plugin) for f in t.fx]}")
    fx = next((f for f in reversed(rack) if slot is not None or is_deesser(f)), None)

    # First without any de-esser: no plug-in is loaded if there is nothing to tame (scripts cannot remove it again)
    last = max((s["slot"] for s in fl.bridge.call("link.slots", t.index)), default=-1)
    dry, own = _take(fl, t, bars, fx.slot if fx else last, bypass=fx is not None)
    per_bar, first = _bar(fl.info()), 1 if bars == "full" else bars[0]
    found = sibilance.find(dry, RATE, first, per_bar)
    result = {"track": t.name, "bars": bars if bars == "full" else list(bars), "before": _short(found)}
    if not found["found"]:
        return {**result, "needed": False}
    band, lo, hi = _range(freq, found)

    was = [(i, p["value"]) for i, p in enumerate(fx.params())] if fx else None
    old_mix = float(fl.bridge.call("mixer.getPluginMixLevel", t.index, fx.slot)) if fx else 0.0
    if fx is None:
        fx = t.add(MultibandCompressor.plugin)
        fx.added = True
    try:
        fx.mix(1.0)
        if was is None and any(f.slot > fx.slot for f in t.fx):    # FL filled a gap: later effects were in the first take
            dry, own = _take(fl, t, bars, fx.slot, bypass=True)
        result.update(slot=fx.slot, order=[f.plugin for f in t.fx], range_hz=[lo, hi], band=band)
        # the plug-in sits before the faders, the recording behind them
        top = sibilance.level(dry, RATE, lo, hi)
        if top is None:
            raise FLError("The sibilants were not there in the second recording: the song plays differently each time.")
        top -= t.volume() + fl.track("Master").volume()
        slope = 1 - 1 / RATIO
        threshold = round(min(0.0, max(-60.0, top - reduce / slope)), 1)
        wait, best, tried = timeout or fl.ask_timeout, None, []
        missing = _configure(fx, band, lo, hi, threshold)
        if missing:
            _by_hand(fl, fx, missing, wait)
        for n in range(passes):
            wet, _ = _take(fl, t, bars, fx.slot, bypass=False)
            a, b, match = align(dry, wet, RATE)
            if match < MATCH:
                raise FLError(f"The recordings with and without the de-esser are not alike (correlation {match:.2f}): the "
                              "track plays differently each time, so FLLink cannot measure the de-esser.")
            got = sibilance.compare(a, b, RATE, lo, hi)
            if got["reduction_db"] is None:
                raise FLError("FLLink lost the sibilants when comparing the recordings.")
            tried.append({"threshold_db": threshold, "reduction_db": got["reduction_db"]})
            if best is None or abs(got["reduction_db"] - reduce) < abs(best[1]["reduction_db"] - reduce):
                best = (threshold, got, sibilance.find(b, RATE, first, per_bar))
            after = round(min(0.0, max(-60.0, threshold + _step(tried, reduce, 1 / slope))), 1)
            if abs(got["reduction_db"] - reduce) <= TOLERANCE or n == passes - 1 or after == threshold:
                break
            threshold = after
            _move(fl, fx, band, threshold, wait)
        if best[1]["reduction_db"] < reduce / 2:
            raise FLError(f"The sibilants of {t.name!r} dropped by only {best[1]['reduction_db']} dB (wanted {reduce:g}); "
                          f"tried {tried}. Is the {band.upper()} band of the plug-in switched to B (bypass) or M (mute) "
                          "instead of A (active)?")
        if best[0] != threshold:
            _move(fl, fx, band, best[0], wait)
    except BaseException:
        if was is None:
            fx.bypass()                                            # scripts cannot remove it
        else:
            for i, v in was:
                fx._write(i, v)
            fx.mix(old_mix)
        raise
    result.update(needed=True, threshold_db=best[0], **best[1], after=_short(best[2]), tried=tried,
                  ok=abs(best[1]["reduction_db"] - reduce) <= TOLERANCE, settings=dict(fx.report))
    warnings = []
    if not result["ok"]:
        warnings.append(f"wanted {reduce:g} dB, reached {best[1]['reduction_db']} dB")
    if best[1]["voice_highs_db"] < DULL:
        warnings.append("the voice itself lost brightness between the sibilants: use a smaller reduce or a higher freq")
    if own:
        warnings.append("effects behind the de-esser on this track (a compressor, a high shelf) can bring sibilants back; "
                        "they were off during the measurement")
    if warnings:
        result["warnings"] = warnings
    return result


def _step(tried: list[dict], reduce: float, per_db: float) -> float:
    """How far to move the threshold. per_db: threshold dB per dB of reduction in theory; from the second pass on what
    the last two passes showed, at most three times that (a soft knee or overlapping filters need more)."""
    if len(tried) > 1:
        moved = tried[-2]["threshold_db"] - tried[-1]["threshold_db"]
        gained = tried[-1]["reduction_db"] - tried[-2]["reduction_db"]
        if moved * gained > 0:
            per_db = min(3 * per_db, max(per_db / 2, moved / gained))
    return (tried[-1]["reduction_db"] - reduce) * per_db


def _move(fl, fx, band: str, threshold: float, wait: float) -> None:
    fx.band(band, threshold=threshold)
    if f"{band} threshold" in fx.problems:
        _by_hand(fl, fx, {f"{band} threshold": f"{threshold:g} dB"}, wait)


def _short(found: dict) -> dict:
    """The numbers and the five loudest sibilants."""
    top = sorted(found["sibilants"], key=lambda r: -r["level_db"])[:5]
    return {**{k: v for k, v in found.items() if k != "sibilants"}, "loudest": top}


class DeessCommands:
    def sibilance(self, source, bars: tuple[float, float] | str = "full") -> dict:
        """Sharp S, SH and T sounds of a single voice, measured by FLLink. source: a mixer track ("Vocals", recorded
        solo in `bars`), a recording from fl.listen or a file path (bars then does not count).
        {"found", "voice_db", "loudest_vs_voice_db", "peak_hz", "from_hz", "sibilants": [{"time" (s), "bar", "length",
        "level_db", "vs_voice_db", "peak_hz"}]}. vs_voice_db: level of its 4-12 kHz against the voice's median level;
        near or above 0 the S is as loud as the singing. Not for drums or full mixes. Changes nothing."""
        return _analyse(source, self, bars)

    def deess(self, track, bars: tuple[float, float] | str, reduce: float = 5, freq=None, slot: int | None = None,
              passes: int = 4, timeout: float | None = None) -> dict:
        """Tame the sharp S sounds of a vocal track by about `reduce` dB with Fruity Multiband Compressor. FLLink finds
        them in `bars`, compresses only their range, records again (real time, up to `passes` times) and corrects the
        threshold until the measured reduction fits within 1 dB.
        freq: None takes the range from the measurement, 6000 everything above, (5000, 9000) only that range.
        Reuses the track's de-esser, never a multiband compressor used for other work; slot= names one to take over.
        {"needed" (False: no sibilants, nothing loaded), "ok", "reduction_db", "voice_highs_db" (below -1.5 the voice
        gets dull), "threshold_db", "range_hz", "before", "after", "warnings"}. Set back with FLError if the
        sibilants drop by less than half of `reduce`. FLLink Tap asks the user for controls FL does not give scripts."""
        return deess(self, track, bars, reduce, freq, slot, passes, timeout)
