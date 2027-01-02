"""Writing audio files a person or a model can use: format, size, level, and numbers measured on the written file.

Nothing is clipped in silence. A recording above 0 dBFS (32-bit float inside FLLink) is turned down as a whole until its
true peak is -1 dBTP, by the same amount for every file of one export, so stems still add up to their mix. The
answer names it ("gain_db", "warning"). clipping="clip" keeps the level and cuts the peaks, as a DAW export does.

MP3 without a chosen bitrate is made for a language model: 192 kbit/s, less if the file would pass MAX_MB. The
smallest documented limit we know is 20 MB for a whole request with the audio in base64, which adds a third
(https://ai.google.dev/gemini-api/docs/audio).
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from .. import audio, paths
from . import encode as _encode
from .encode import BITS, FORMATS, MP3_LEVEL, encode, lower_by, scan


_MOVED = {"BLOCK", "LLM_RATES", "MAX_MB", "SAFE_PEAK", "SILENT", "listening_copy", "llm_bitrate"}  # moved to fllink.export.encode; old imports keep working


def __getattr__(name: str):
    if name in _MOVED:
        return getattr(_encode, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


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
