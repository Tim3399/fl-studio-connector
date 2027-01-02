"""Encoding audio files: level, dither, MP3 for a model. No import of fllink.audio, which uses listening_copy for
Clip.mp3 (CodeQL: cyclic import). fllink.export.files builds whole exports on it.

MP3 without a chosen bitrate is made for a language model: 192 kbit/s, less if the file would pass MAX_MB. The
smallest documented limit we know is 20 MB for a whole request with the audio in base64, which adds a third
(https://ai.google.dev/gemini-api/docs/audio).
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import soundfile as sf

FORMATS = {"wav": "WAV", "flac": "FLAC", "aiff": "AIFF", "mp3": "MP3", "ogg": "OGG"}
BITS = {"wav": (16, 24, 32), "aiff": (16, 24, 32), "flac": (16, 24)}
MP3_LEVEL = {320: 0.0, 256: 0.25, 224: 0.3, 192: 0.4, 160: 0.5, 112: 0.7, 96: 0.8}   # kbit/s: libsndfile's 0..1 scale
LLM_RATES = (192, 160, 112, 96)
MAX_MB = 10
SAFE_PEAK = -1.0                     # dBTP a file above 0 dBFS is turned down to
SILENT = 1e-4                        # -80 dBFS: the end of a tail
BLOCK = 1 << 16                      # libsndfile's Vorbis encoder overflows the stack on one huge write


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


def lower_by(clips: list, bits: int | None, clipping: str) -> float:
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


def listening_copy(clip) -> tuple[Path, float]:
    """The MP3 next to a recording's WAV, made for a model: (path, gain in dB). Written once."""
    target = clip.path.with_suffix(".mp3")
    gain = lower_by([clip], None, "lower")
    if not target.exists():
        encode(clip.path, target, "mp3", None, llm_bitrate(clip.seconds), gain, title=clip.label)
    return target, gain
