"""Compare the mix with a finished song: tonal balance, dynamics and stereo image at equal loudness.

A master is louder than a mix, so plain levels say nothing. Every band level here is relative to the loudness (LUFS)
of its own recording: "bass -9" means the bass band lies 9 dB below the loudness, whatever the level of the file. Both
sides go through the same analysis, and every difference is mix minus reference: positive means the mix has more.

A song is not constant either. The reference is therefore also cut into 10 s windows, and reference_range is where 80 %
of them lie: a difference inside that range also happens between two passages of the reference itself.
FLLink only measures; whether the mix should move towards the reference is the model's and the user's decision.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.ndimage import uniform_filter1d
from scipy.signal import freqz

from .. import paths
from ..audio import BANDS, RATE, Clip, difference, measure, to_rate

SIZE, HOP = 8192, 2048                                         # 171 ms windows, one every 43 ms
THIRDS = tuple(1000 * 2 ** (n / 3) for n in range(-13, 13))    # third octaves, 50 Hz to 16 kHz
NOMINAL = (50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000,
           5000, 6300, 8000, 10000, 12500, 16000)
WINDOW = 10.0                                                  # seconds per window of the reference's own range
MAX_MINUTES = 15
FLOOR = -50.0                                                  # a band this far below the loudness hardly plays


@dataclass
class _Frames:
    """Mean squares per frame, left and right added: K-weighted, mid and side per band, third octaves."""
    k: np.ndarray
    mid: np.ndarray
    side: np.ndarray
    thirds: np.ndarray

    def cut(self, a: int, b: int) -> _Frames:
        return _Frames(self.k[a:b], self.mid[a:b], self.side[a:b], self.thirds[a:b])


def _db(power):
    return 10 * np.log10(np.maximum(power, 1e-15))


def _analyse(x: np.ndarray) -> _Frames:
    import pyloudnorm as pyln
    f = np.fft.rfftfreq(SIZE, 1 / RATE)
    weight = np.ones(len(f))
    for stage in pyln.Meter(RATE)._filters.values():           # ITU-R BS.1770's K weighting, as audio.measure uses it
        weight *= np.abs(stage.passband_gain * freqz(stage.b, stage.a, worN=f, fs=RATE)[1]) ** 2
    bands = np.array([(f >= lo) & (f < hi) for lo, hi in BANDS.values()], dtype=float).T
    thirds = np.array([(f >= c * 2 ** (-1 / 6)) & (f < c * 2 ** (1 / 6)) for c in THIRDS], dtype=float).T
    win = np.hanning(SIZE)[:, None]
    scale = 2 / (SIZE * float((win ** 2).sum()))
    parts = []
    starts = np.arange(0, len(x) - SIZE + 1, HOP)
    for i in range(0, len(starts), 256):                       # in pieces: a whole song is large
        block = x[starts[i: i + 256, None] + np.arange(SIZE)] * win
        spec = np.fft.rfft(block, axis=1)
        mid = 2 * scale * np.abs((spec[..., 0] + spec[..., 1]) / 2) ** 2
        side = 2 * scale * np.abs((spec[..., 0] - spec[..., 1]) / 2) ** 2
        parts.append(((mid + side) @ weight, mid @ bands, side @ bands, (mid + side) @ thirds))
    return _Frames(*(np.concatenate(p) for p in zip(*parts)))


def _playing(k: np.ndarray) -> np.ndarray:
    """The frames that count for loudness: BS.1770's gates (-70 LUFS, then 10 LU below the mean) on 400 ms."""
    block = uniform_filter1d(k, max(1, round(0.4 * RATE / HOP)), mode="nearest")
    on = _db(block) - 0.691 > -70
    return on & (block > 0.1 * k[on].mean()) if on.any() else on


def _loudness_range(k: np.ndarray) -> float | None:
    """Loudness range in LU after EBU Tech 3342 (3 s windows, gates at -70 LUFS and 20 LU, 10th to 95th percentile).
    None below 30 s: too few windows to say anything."""
    n = round(3 * RATE / HOP)
    if len(k) * HOP < 30 * RATE:
        return None
    total = np.concatenate([[0], np.cumsum(k)])
    short = (total[n:] - total[:-n]) / n
    short = short[_db(short) - 0.691 > -70]
    if not len(short):
        return None
    lo, hi = np.percentile(_db(short[short > 0.01 * short.mean()]), (10, 95))
    return float(hi - lo)


def _profile(fr: _Frames) -> dict | None:
    """Balance, density and width of the frames that play; None for silence."""
    on = _playing(fr.k)
    if not on.any():
        return None
    loud = float(_db(fr.k[on].mean())) - 0.691
    mid, side = fr.mid[on], fr.side[on]
    both = mid + side
    return {"loudness": loud,
            "balance": _db(both.mean(axis=0)) - loud,
            "thirds": _db(fr.thirds[on].mean(axis=0)) - loud,
            "peaks": _db(np.percentile(both, 95, axis=0)) - _db(both.mean(axis=0)),
            "side": np.maximum(-60, 10 * np.log10(np.maximum(side.mean(axis=0), 1e-15) / np.maximum(mid.mean(axis=0), 1e-15)))}


def _range(fr: _Frames) -> dict | None:
    """10th to 90th percentile of the 10 s windows, leaving out those 10 dB quieter than the song (intro, breaks)."""
    n = round(WINDOW * RATE / HOP)
    whole = _profile(fr)
    found = [_profile(fr.cut(i, i + n)) for i in range(0, len(fr.k) - n + 1, n // 2)]
    found = [p for p in found if p and p["loudness"] > whole["loudness"] - 10]
    if len(found) < 4:
        return None
    return {key: np.percentile([p[key] for p in found], (10, 90), axis=0) for key in ("balance", "peaks", "side")}


def _cutoff(x: np.ndarray) -> float | None:
    """The frequency above which the file holds nothing (lossy files, low sample rates), None if it reaches 19 kHz."""
    size = 4096
    pieces = x[: len(x) // size * size].reshape(-1, size, 2)[:: max(1, len(x) // size // 500)]
    power = (np.abs(np.fft.rfft(pieces * np.hanning(size)[:, None], axis=1)) ** 2).sum(axis=(0, 2))
    f = np.fft.rfftfreq(size, 1 / RATE)
    edges = np.arange(4000, 22001, 500)
    level = _db(np.array([power[(f >= lo) & (f < lo + 500)].mean() for lo in edges]) / max(power.max(), 1e-12))
    for i in range(len(edges) - 3):
        if level[i] > -90 and (level[i + 3:] < level[i] - 30).all():      # a wall, not a slope: 30 dB within 1.5 kHz
            top = float(edges[np.flatnonzero(level >= level[i] - 30)[-1]] + 500)
            return top if top < 19000 else None
    return None


def load(file: str | Path) -> np.ndarray:
    """An audio file as stereo at 48 kHz. ValueError if it is missing, unreadable, too short or too long."""
    path = Path(file).expanduser()
    if not path.is_file():
        raise ValueError(f"No audio file at {path.absolute()}")
    try:
        info = sf.info(str(path))
        if info.duration > MAX_MINUTES * 60:
            raise ValueError(f"{path.name} is {info.duration / 60:.0f} minutes long, at most {MAX_MINUTES} work. "
                             "Take a single song.")
        if info.channels > 2:
            raise ValueError(f"{path.name} has {info.channels} channels. Use a stereo file.")
        x, rate = sf.read(str(path), always_2d=True)
    except sf.LibsndfileError as e:
        raise ValueError(f"{path.name} cannot be read ({e}). WAV, FLAC, AIFF, OGG and MP3 work; convert others, "
                         "such as M4A, first.") from e
    if len(x) < rate:
        raise ValueError(f"{path.name} is shorter than one second.")
    if np.abs(x).max() < 1e-4:
        raise ValueError(f"{path.name} is silent.")
    return to_rate(x, rate)


def _seconds(at) -> tuple[float, float] | None:
    """Check at= as far as possible without knowing the song."""
    if at is None or at == "full":
        return None
    try:
        a, b = (float(v) for v in at)
    except (TypeError, ValueError):
        raise ValueError('at is (start, end) in seconds of the reference, "full", or None') from None
    if not (a >= 0 and b - a >= 1):
        raise ValueError("at=(start, end) needs 0 <= start and at least one second")
    return a, b


def _passage(fr: _Frames, length: int, mix_length: int, at) -> tuple[int, int, str]:
    """The samples of the reference to compare with, and how they were chosen."""
    if (given := _seconds(at)) is not None:
        a, b = given
        if b * RATE > length + RATE / 2:
            raise ValueError(f"The reference is {length / RATE:.1f} s long; at={at} lies outside.")
        return round(a * RATE), min(length, round(b * RATE)), "as passed"
    if at == "full" or mix_length >= length / 2:
        return 0, length, "whole song"
    n = max(1, (mix_length - SIZE) // HOP + 1)
    total = np.concatenate([[0], np.cumsum(fr.k)])
    start = int(np.argmax(total[n:] - total[:-n])) * HOP
    return start, min(length, start + mix_length), "loudest passage as long as the mix"


def _r(v) -> float:
    return round(float(v), 1) + 0.0


def compare(mix: np.ndarray, reference: np.ndarray, at=None) -> dict:
    """Both as stereo at 48 kHz (see load). The answer is described at ReferenceCommands.compare_reference."""
    if len(mix) < RATE:
        raise ValueError("The mix is shorter than one second.")
    frames = _analyse(reference)
    a, b, chosen = _passage(frames, len(reference), len(mix), at)
    part = reference[a:b]
    ours, other = _analyse(mix), frames if len(part) == len(reference) else _analyse(part)
    mine, theirs = _profile(ours), _profile(other)
    if mine is None or theirs is None:
        raise ValueError(f"The {'mix' if mine is None else 'chosen passage of the reference'} is silent.")
    own = _range(frames)
    stats, wanted = measure(mix), measure(part)
    for s, fr in ((stats, ours), (wanted, other)):
        lra = _loudness_range(fr.k)
        s["loudness_range"] = _r(lra) if lra is not None else None
    notes = []
    top = _cutoff(part)
    if top:
        notes.append(f"The reference holds nothing above about {top / 1000:g} kHz (lossy file or low sample rate). Bands "
                     "that reach above it are marked unreliable and left out of deviations.")
    mono = bool((theirs["side"] <= -60).all())
    if mono:
        notes.append("The reference is mono: its stereo image is no target.")
    if own is None:
        notes.append("The reference is too short to know its own range, so reference_range is missing.")

    bands, deviations = {}, []
    for i, (name, (_, hi)) in enumerate(BANDS.items()):
        weak = bool(top and hi > top)
        bands[name] = row = {}
        for key, label, least in (("balance", "level", 1.0), ("peaks", "peaks_over_mean", 1.0), ("side", "side_vs_mid", 2.0)):
            m, t = float(mine[key][i]), float(theirs[key][i])
            entry = {"mix_db": _r(m), "reference_db": _r(t), "difference_db": _r(m - t)}
            beyond = abs(m - t)
            if own is not None:
                lo, up = (float(v) for v in own[key][:, i])
                entry["reference_range_db"] = [_r(lo), _r(up)]
                beyond = min(beyond, max(lo - m, m - up, 0.0))
            row[label] = entry
            heard = max(mine["balance"][i], theirs["balance"][i]) if key == "balance" else \
                min(mine["balance"][i], theirs["balance"][i])
            if not weak and heard > FLOOR and abs(m - t) >= least and beyond >= 0.5 and not (mono and key == "side"):
                deviations.append({"what": label, "band": name, "difference_db": _r(m - t), "beyond_range_db": _r(beyond)})
        if weak:
            row["unreliable"] = True
    deviations.sort(key=lambda d: -d["beyond_range_db"])
    limit = top or math.inf
    thirds = {str(hz): _r(m - t) for hz, c, m, t in zip(NOMINAL, THIRDS, mine["thirds"], theirs["thirds"])
              if c * 2 ** (1 / 6) <= limit and max(m, t) > FLOOR}
    gone = ("seconds", "bands_db")                             # bands_db is relative to the whole signal, not to loudness
    diff = {k: v for k, v in difference(wanted, stats).items() if k not in gone}
    return {"deviations": deviations, "bands": bands, "third_octaves_difference_db": thirds,
            "overall": {"mix": {k: v for k, v in stats.items() if k not in gone},
                        "reference": {k: v for k, v in wanted.items() if k not in gone}, "difference": diff},
            "passage": {"seconds": [round(a / RATE, 1), round(b / RATE, 1)], "chosen": chosen},
            "notes": notes}


def _matched(mix: np.ndarray, part: np.ndarray, result: dict, name: str) -> list[Clip]:
    """Both at equal loudness as new files in FLLink's folder. Nothing is written next to the user's files."""
    levels = [result["overall"][k]["lufs"] for k in ("mix", "reference")]
    if None in levels:
        return []
    target, out = min(-20.0, *levels), []
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.monotonic_ns() % 1000000:06d}"
    for x, lufs, kind, label in ((mix, levels[0], "mix", "Mix"), (part, levels[1], "song", f"Reference {name}")):
        path = paths.session_dir() / f"{stamp}-reference-{kind}.wav"
        y = x * 10 ** ((target - lufs) / 20)
        sf.write(path, y, RATE, subtype="FLOAT")
        out.append(Clip(path, f"{label} [level-matched at {target:.1f} LUFS]", len(y) / RATE, measure(y)))
    return out


def compare_files(mix: str | Path | Clip, file: str | Path, at=None) -> dict:
    """The comparison of two files, without FL."""
    path = Path(mix.path if isinstance(mix, Clip) else mix)
    return {"file": str(Path(file).expanduser()), **compare(load(path), load(file), at)}


class ReferenceCommands:
    def compare_reference(self, file: str | Path, bars: tuple[float, float] | str = "full", at=None,
                          mix: str | Path | Clip | None = None, hear: bool = True, preroll: float = 0) -> dict:
        """Compare the master with a finished song (WAV, FLAC, AIFF, OGG, MP3) at equal loudness.

        Records `bars` once, or takes mix= (a clip of fl.listen or a file) and records nothing. at=(60, 75) is the
        passage of the reference in seconds, "full" the whole song; by default the whole song if the mix is at least
        half as long, else its loudest passage of the mix's length, so compare the loudest bars or pass at=.

        Every difference is mix minus reference. "deviations": what lies outside the reference's own range, largest
        first (level, peaks_over_mean = how far the band's peaks stick out, side_vs_mid = width). "bands": the same
        for all seven bands, levels relative to each one's loudness; "third_octaves_difference_db" shows where in
        the band. "overall": LUFS, true peak, peak_to_loudness, loudness_range, stereo. "passage", "notes".
        hear=True reports both at equal loudness. Changes nothing in the project."""
        _seconds(at)                                           # wrong calls must not cost a recording
        song = load(file)
        if at not in (None, "full") and at[1] * RATE > len(song) + RATE / 2:
            raise ValueError(f"The reference is {len(song) / RATE:.1f} s long; at={at} lies outside.")
        if mix is None:
            mix = self.listen(bars, label="Mix for the reference", hear=False, preroll=preroll)
        mine = load(mix.path if isinstance(mix, Clip) else mix)
        result = compare(mine, song, at)
        if hear:
            a, b = (round(s * RATE) for s in result["passage"]["seconds"])
            self.outbox += _matched(mine, song[a:b], result, Path(file).name)
        return {"file": str(Path(file).expanduser()), **result}
