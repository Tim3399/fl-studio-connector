"""Writing audio files a person or a model can use: format, size, level, and numbers measured on the written file.

Nothing is clipped in silence. A recording above 0 dBFS (32-bit float inside FLLink) is turned down as a whole until its
true peak is -1 dBTP, by the same amount for every file of one export, so stems still add up to their mix. The
answer names it ("gain_db", "warning"). clipping="clip" keeps the level and cuts the peaks, as a DAW export does.

MP3 without a chosen bitrate is made for a language model: 192 kbit/s, less if the file would pass MAX_MB. The
smallest documented limit we know is 20 MB for a whole request with the audio in base64, which adds a third
(https://ai.google.dev/gemini-api/docs/audio).
"""
from __future__ import annotations

import math
import re
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from .. import audio, paths

FORMATS = {"wav": "WAV", "flac": "FLAC", "aiff": "AIFF", "mp3": "MP3", "ogg": "OGG"}
BITS = {"wav": (16, 24, 32), "aiff": (16, 24, 32), "flac": (16, 24)}
MP3_LEVEL = {320: 0.0, 256: 0.25, 224: 0.3, 192: 0.4, 160: 0.5, 112: 0.7, 96: 0.8}   # kbit/s: libsndfile's 0..1 scale
LLM_RATES = (192, 160, 112, 96)
MAX_MB = 10
SAFE_PEAK = -1.0                     # dBTP a file above 0 dBFS is turned down to
SILENT = 1e-4                        # -80 dBFS: the end of a tail
BLOCK = 1 << 16                      # libsndfile's Vorbis encoder overflows the stack on one huge write


def safe_name(name: str) -> str:
    """A file name on macOS and Windows."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip(" .")
    return name[:80] or "Track"


def format_of(path: Path | None, fmt: str | None, folder: bool = False) -> str:
    """The wanted format: `fmt`, else the file name's, else wav; without a path mp3."""
    got = fmt or ("mp3" if path is None else path.suffix[1:] if path.suffix and not folder else "wav")
    got = {"aif": "aiff"}.get(got.lower(), got.lower())
    if got not in FORMATS:
        raise ValueError(f"There is no format {got!r}: {', '.join(FORMATS)}.")
    return got


def check(fmt: str, bits: int | None, bitrate: int | None, clipping: str) -> None:
    """Refuse options that do not fit together before anything is recorded."""
    if bits is not None and bits not in BITS.get(fmt, ()):
        raise ValueError(f"{fmt} has no {bits} bit: " + (f"choose {BITS[fmt]}." if fmt in BITS else "leave bits out."))
    if bitrate is not None and (fmt != "mp3" or bitrate not in MP3_LEVEL):
        raise ValueError(f"bitrate is for mp3 only, one of {sorted(MP3_LEVEL)} kbit/s.")
    if clipping not in ("lower", "clip"):
        raise ValueError('clipping is "lower" (turn the file down) or "clip" (cut the peaks).')


def default_path(project: str, name: str, fmt: str | None) -> Path:
    """The fixed place: <FLLink folder>/exports/<project>/<time> <name>.<fmt>; a folder if fmt is None."""
    folder = paths.session_dir() / "exports" / safe_name(project)
    base = f"{time.strftime('%Y%m%d-%H%M%S')} {safe_name(name)}"
    end = f".{fmt}" if fmt else ""
    path, n = folder / f"{base}{end}", 2
    while path.exists():
        path, n = folder / f"{base} ({n}){end}", n + 1
    return path


def llm_bitrate(seconds: float) -> int:
    """The best of LLM_RATES whose file stays below MAX_MB, else the lowest."""
    return next((r for r in LLM_RATES if seconds * r / 8000 <= MAX_MB), LLM_RATES[-1])


def scan(path: Path) -> tuple[float, int]:
    """(sample peak, frames up to the last audible sample) of a file, read in blocks."""
    peak, last, at = 0.0, 0, 0
    for x in sf.blocks(str(path), BLOCK, dtype="float32", always_2d=True):
        level = np.abs(x).max(axis=1)
        peak = max(peak, float(level.max(initial=0.0)))
        loud = np.flatnonzero(level > SILENT)
        if len(loud):
            last = at + int(loud[-1]) + 1
        at += len(x)
    return peak, last


def lower_by(clips: list[audio.Clip], bits: int | None, clipping: str) -> float:
    """The gain in dB (0 or negative) all files of one export get, so that none clips."""
    if clipping == "clip" or bits == 32:                     # 32-bit float keeps levels above 0 dBFS
        return 0.0
    hot = [max(c.stats.get("true_peak_db") or 0.0, 20 * math.log10(p)) for c in clips if (p := scan(c.path)[0]) > 1.0]
    return min(0.0, round(SAFE_PEAK - max(hot) - 0.05, 2)) if hot else 0.0


def encode(source: Path, target: Path, fmt: str, bits: int | None = None, bitrate: int | None = None,
           gain_db: float = 0.0, frames: int = -1, title: str = "", comment: str = "") -> int:
    """Write `source` as `fmt`; returns how many samples were clipped. PCM 16 bit gets TPDF dither."""
    bits = bits or (24 if fmt in BITS else None)
    kind = {"mp3": "MPEG_LAYER_III", "ogg": "VORBIS"}.get(fmt) or ("FLOAT" if bits == 32 else f"PCM_{bits}")
    more = {"compression_level": MP3_LEVEL[bitrate or 320], "bitrate_mode": "CONSTANT"} if fmt == "mp3" else {}
    gain, over, noise = 10 ** (gain_db / 20), 0, np.random.default_rng(0)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")           # nobody reads a half-written file
    try:
        with sf.SoundFile(str(source)) as src, \
                sf.SoundFile(str(part), "w", src.samplerate, src.channels, kind, format=FORMATS[fmt], **more) as out:
            if fmt in ("mp3", "ogg", "flac"):
                for key, text in (("title", title), ("comment", comment)):
                    if fmt == "mp3":                         # libsndfile writes ID3 text as Latin-1 whatever it is
                        text = text.encode("ascii", "replace").decode()
                    if text:                                 # libsndfile refuses an empty text
                        setattr(out, key, text)
            for x in src.blocks(BLOCK, dtype="float32", always_2d=True, frames=frames):
                x = x * np.float32(gain)
                if bits != 32:
                    over += int((np.abs(x) > 1.0).sum())
                    if bits == 16:
                        x = x + ((noise.random(x.shape) - noise.random(x.shape)) / 32768).astype("f4")
                    x = x.clip(-1.0, 1.0)
                out.write(x)
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)
    return over


def write_all(items: list[tuple[str, audio.Clip, Path]], fmt: str, overwrite: bool = False, bits: int | None = None,
              bitrate: int | None = None, clipping: str = "lower", song_seconds: float | None = None,
              comment: str = "") -> dict:
    """Write the clips of one export: {label: what is in the file}. One gain and one length for all of them.
    song_seconds: the clips hold a tail after the song's end; its silence is cut off."""
    check(fmt, bits, bitrate, clipping)
    for _, _, target in items:
        if target.exists() and not overwrite:
            raise FileExistsError(f"{target} exists. Choose another name, or pass overwrite=True.")
    gain, frames = lower_by([c for _, c, _ in items], bits, clipping), -1
    if song_seconds is not None:
        heard = max(scan(c.path)[1] for _, c, _ in items)
        frames = max(round(song_seconds * audio.RATE), heard + audio.RATE // 4)
    out = {}
    for label, clip, target in items:
        over = encode(clip.path, target, fmt, bits, bitrate, gain, frames, clip.label, comment)
        s = audio.measure(target)
        row = {"file": str(target), "mb": round(target.stat().st_size / 1e6, 2), "seconds": s["seconds"],
               **{k: s.get(k) for k in ("lufs", "lufs_short_max", "true_peak_db")},
               "source_true_peak_db": clip.stats.get("true_peak_db"),
               **{k: s[k] for k in ("bands_db", "stereo") if k in s}}
        if fmt == "mp3":
            row["kbps"] = bitrate or 320
        if gain:
            row["gain_db"] = gain
            row["warning"] = (f"The recording goes above 0 dBFS, so this export is {-gain:g} dB quieter than FL's master "
                              "to avoid clipping. Add gain_db back when you judge loudness, and lower the master.")
        elif over:
            row["clipped_samples"] = over
            row["warning"] = f"{over} samples were above 0 dBFS and are clipped in this file."
        out[label] = row
    return out


def listening_copy(clip: audio.Clip) -> tuple[Path, float]:
    """The MP3 next to a recording's WAV, made for a model: (path, gain in dB). Written once."""
    target = clip.path.with_suffix(".mp3")
    gain = lower_by([clip], None, "lower")
    if not target.exists():
        encode(clip.path, target, "mp3", None, llm_bitrate(clip.seconds), gain, title=clip.label)
    return target, gain
