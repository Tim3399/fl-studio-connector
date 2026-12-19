"""Record what FL plays, measure it, and prepare clips for the model."""
from __future__ import annotations

import io
import math
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly, sosfiltfilt, butter

RATE = 48000
BANDS = {"sub 20-60": (20, 60), "bass 60-120": (60, 120), "low_mid 120-400": (120, 400),
         "mid 400-2k": (400, 2000), "high_mid 2k-6k": (2000, 6000), "high 6k-12k": (6000, 12000),
         "air 12k-20k": (12000, 20000)}


@dataclass
class Clip:
    path: Path
    label: str
    seconds: float
    stats: dict = field(repr=False, default_factory=dict)

    def __str__(self):
        return f"{self.label} ({self.seconds:.1f} s): {self.stats}"


class LoopbackRecorder:
    """Windows: loopback of the output device. Mac: a Core Audio process tap on FL alone
    (macOS 14.4+, see mac/fltap.swift). FLLINK_AUDIO_DEVICE picks an input device instead,
    e.g. BlackHole on a Mac."""

    def record(self, seconds: float, start) -> np.ndarray:
        wanted = os.environ.get("FLLINK_AUDIO_DEVICE")
        if sys.platform == "darwin" and not wanted:
            return MacTap().record(seconds, start)
        import soundcard as sc
        if sys.platform == "win32":
            mic = sc.get_microphone(wanted or str(sc.default_speaker().id), include_loopback=True)
        else:
            try:
                mic = sc.get_microphone(wanted or "BlackHole")
            except Exception as e:
                raise RuntimeError(f"Kein Aufnahmegerät '{wanted or 'BlackHole'}'. FLLINK_AUDIO_DEVICE prüfen.") from e
        with mic.recorder(samplerate=RATE, channels=2, blocksize=2048) as rec:
            rec.record(numframes=RATE // 10)             # let the stream settle
            start()
            blocks, left = [], int(seconds * RATE)
            while left > 0:
                n = min(left, RATE // 2)
                blocks.append(rec.record(numframes=n))
                left -= n
        return np.concatenate(blocks)


def mac_tap_binary() -> Path:
    """Build the process-tap helper once with the system's swiftc, rebuild when the source changes."""
    import shutil
    import subprocess
    from . import paths
    source = Path(__file__).parent / "mac" / "fltap.swift"
    binary = paths.session_dir() / "bin" / "fltap"
    if binary.is_file() and binary.stat().st_mtime >= source.stat().st_mtime:
        return binary
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise RuntimeError("swiftc fehlt. Einmal `xcode-select --install` ausführen "
                           "oder FLLINK_AUDIO_DEVICE auf ein Eingangsgerät wie BlackHole setzen.")
    binary.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run([swiftc, "-O", "-o", str(binary), str(source)], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"fltap ließ sich nicht bauen:\n{done.stderr[-2000:]}")
    return binary


class MacTap:
    """Reads the helper's float32 stream on a thread, so Core Audio never waits for us."""

    def record(self, seconds: float, start) -> np.ndarray:
        import subprocess
        import threading
        import time
        proc = subprocess.Popen([str(mac_tap_binary()), os.environ.get("FLLINK_TAP_BUNDLE", "com.image-line")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        head = proc.stderr.readline().decode(errors="replace").strip()
        if not head.startswith("rate="):
            proc.kill()
            raise RuntimeError(f"Aufnahme über Core Audio fehlgeschlagen: {head or proc.stderr.read().decode(errors='replace')}")
        rate = int(head.split()[0].split("=")[1])
        chunks: list[bytes] = []
        got = [0]

        def pump():
            while chunk := proc.stdout.read1(65536):
                chunks.append(chunk)
                got[0] += len(chunk)

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        try:
            deadline = time.monotonic() + 3
            while got[0] < rate // 10 * 8:                 # let the stream settle
                if time.monotonic() > deadline or proc.poll() is not None:
                    raise RuntimeError("Der Core-Audio-Tap liefert keine Daten.")
                time.sleep(0.005)
            start()
            mark = got[0] - got[0] % 8
            need = int(seconds * rate) * 8
            deadline = time.monotonic() + seconds + 5
            while got[0] < mark + need:
                if time.monotonic() > deadline or proc.poll() is not None:
                    raise RuntimeError("Der Core-Audio-Tap hat vorzeitig aufgehört.")
                time.sleep(0.02)
        finally:
            proc.stdin.close()
            try:
                proc.wait(2)
            except subprocess.TimeoutExpired:
                proc.kill()
        data = b"".join(chunks)[mark: mark + need]
        x = np.frombuffer(data, dtype="<f4").reshape(-1, 2).astype(np.float64)
        if rate != RATE:
            g = math.gcd(RATE, rate)
            x = resample_poly(x, RATE // g, rate // g, axis=0)
        return x


def latency(x: np.ndarray, max_seconds: float) -> int:
    """Samples between pressing play and the first sound, 0 if it stays silent that long."""
    loud = np.flatnonzero(np.abs(x[: int(max_seconds * RATE)]).max(axis=1) > 1e-4)
    return int(loud[0]) if len(loud) else 0


def _db(power: float) -> float:
    return round(10 * math.log10(max(power, 1e-12)), 1)


def measure(audio: "np.ndarray | str | Path | Clip", rate: int = RATE) -> dict:
    """Loudness, true peak, spectrum and stereo image. Bands are dB relative to the whole signal."""
    import pyloudnorm as pyln
    if isinstance(audio, Clip):
        audio = audio.path
    if isinstance(audio, (str, Path)):
        audio, rate = sf.read(str(audio), always_2d=True)
    x = np.asarray(audio, dtype=np.float64)
    if x.ndim == 1 or x.shape[1] == 1:
        x = np.column_stack([x.reshape(-1)] * 2)
    out: dict = {"seconds": round(len(x) / rate, 2)}
    meter = pyln.Meter(rate)
    loud = meter.integrated_loudness(x) if len(x) >= 0.4 * rate else -math.inf
    out["lufs"] = round(float(loud), 1) if math.isfinite(loud) else None
    if len(x) >= 3 * rate:                                # ungated 3 s windows, once a second
        k = x.copy()
        for f in meter._filters.values():
            k = np.column_stack([f.apply_filter(k[:, c]) for c in (0, 1)])
        power = np.concatenate([[0], np.cumsum((k ** 2).sum(axis=1))])
        starts = np.arange(0, len(x) - 3 * rate + 1, rate)
        short = (power[starts + 3 * rate] - power[starts]) / (3 * rate)
        out["lufs_short_max"] = round(-0.691 + 10 * math.log10(max(short.max(), 1e-12)), 1)
    peak, step, pad = 0.0, rate * 10, 64
    for i in range(0, len(x), step):                      # in pieces: a whole song x4 is large
        lead = min(i, pad)
        y = resample_poly(x[i - lead: i + step + pad], 4, 1, axis=0)
        peak = max(peak, float(np.abs(y[lead * 4: (lead + step) * 4]).max()))     # without the cut edges
    out["true_peak_db"] = round(20 * math.log10(max(peak, 1e-6)), 1)
    if out["lufs"] is not None:
        out["peak_to_loudness"] = round(float(out["true_peak_db"] - out["lufs"]), 1)
    n = 8192
    if len(x) >= n:
        win = np.hanning(n)[:, None]
        spec = np.zeros(n // 2 + 1)
        starts = range(0, len(x) - n + 1, n // 2)
        for i in starts:
            spec += (np.abs(np.fft.rfft(x[i: i + n] * win, axis=0)) ** 2).sum(axis=1)
        f = np.fft.rfftfreq(n, 1 / rate)
        total = spec[(f >= 20) & (f < 20000)].sum() or 1e-12
        out["bands_db"] = {k: _db(spec[(f >= lo) & (f < hi)].sum() / total) for k, (lo, hi) in BANDS.items()}

    def image(y):
        mid, side = (y[:, 0] + y[:, 1]) / 2, (y[:, 0] - y[:, 1]) / 2
        lr = math.sqrt((y[:, 0] ** 2).mean() * (y[:, 1] ** 2).mean())
        return {"correlation": round(float((y[:, 0] * y[:, 1]).mean() / lr), 2) if lr > 1e-12 else None,
                "side_vs_mid_db": max(-60.0, _db(float((side ** 2).mean() / max((mid ** 2).mean(), 1e-12))))}

    out["stereo"] = image(x)
    if len(x) > 1000:
        out["stereo_below_120hz"] = image(sosfiltfilt(butter(4, 120, "low", fs=rate, output="sos"), x, axis=0))
    return out


OCTAVES = (31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)


def overlaps(stems: dict[str, np.ndarray], window: float = 0.25) -> list[dict]:
    """Where two tracks compete: both hold at least a quarter of the energy in an octave at the same moment.
    share is the part of that octave's energy in the section for which this is so. Overlap is a hint, not a fault."""
    n = int(window * RATE)
    f = np.fft.rfftfreq(n, 1 / RATE)
    masks = [(f >= c / 2 ** .5) & (f < c * 2 ** .5) for c in OCTAVES]
    win = np.hanning(n)[:, None]
    names = list(stems)
    frames = min(len(x) for x in stems.values()) // n if stems else 0
    if frames == 0 or len(names) < 2:
        return []
    power = np.zeros((len(names), frames, len(OCTAVES)))
    for i, x in enumerate(stems.values()):
        for k in range(frames):
            spec = (np.abs(np.fft.rfft(x[k * n: (k + 1) * n] * win, axis=0)) ** 2).sum(axis=1)
            power[i, k] = [spec[m].sum() for m in masks]
    total = power.sum(axis=0) + 1e-12
    part = power / total
    own = power.sum(axis=1) / (power.sum(axis=(1, 2))[:, None] + 1e-12)      # how much an octave matters to a track
    out = []
    for a in range(len(names)):
        for b in range(a + 1, len(names)):
            for o, hz in enumerate(OCTAVES):
                both = (part[a, :, o] >= .25) & (part[b, :, o] >= .25)
                share = float(total[both, o].sum() / total[:, o].sum())
                if share >= .3 and min(own[a, o], own[b, o]) >= .05:
                    out.append({"tracks": [names[a], names[b]], "octave_hz": hz, "share": round(share, 2),
                                "first_minus_second_db": round(_db(power[a, both, o].sum()) - _db(power[b, both, o].sum()), 1)})
    return sorted(out, key=lambda r: -r["share"])


def difference(before: dict, after: dict) -> dict:
    """after - before for every number both measurements have."""
    out = {}
    for k, b in before.items():
        a = after.get(k)
        if isinstance(b, dict) and isinstance(a, dict):
            out[k] = difference(b, a)
        elif isinstance(a, (int, float)) and isinstance(b, (int, float)):
            out[k] = round(a - b, 2)
    return out


def level_matched(clips: list[Clip], target: float = -20.0) -> list[Clip]:
    """Copies at equal loudness, so that "louder" cannot pass for "better"."""
    out = []
    quietest = min([c.stats["lufs"] for c in clips if c.stats.get("lufs") is not None] + [target])
    for c in clips:
        x, rate = sf.read(str(c.path), always_2d=True)
        lufs = c.stats.get("lufs")
        x *= 10 ** ((quietest - lufs) / 20) if lufs is not None else 1
        path = c.path.with_name(c.path.stem + "_matched.wav")
        sf.write(path, x, rate, subtype="FLOAT")        # float: a level above 0 dBFS survives the round trip
        out.append(Clip(path, f"{c.label} [pegelgleich bei {quietest:.1f} LUFS]", c.seconds, measure(path)))
    return out


def to_rate(x: np.ndarray, rate: int, target: int = RATE) -> np.ndarray:
    g = math.gcd(target, rate)
    x = x if rate == target else resample_poly(x, target // g, rate // g, axis=0)
    return np.column_stack([x[:, 0]] * 2) if x.shape[1] == 1 else x[:, :2]


def for_api(path: Path, max_mb: float = 40) -> tuple[bytes, float]:
    """16-bit WAV for the API and its decoded size in MiB. Full quality if it fits, else a lower rate."""
    x, rate = sf.read(str(path), always_2d=True)
    for target, channels in ((rate, 2), (32000, 2), (24000, 2), (24000, 1), (16000, 1)):
        mb = len(x) / rate * target * channels * 2 / 2 ** 20
        if target <= rate and mb <= max_mb:
            break
    if target != rate:
        g = math.gcd(target, rate)
        x = resample_poly(x, target // g, rate // g, axis=0)
    if channels == 1:
        x = x.mean(axis=1, keepdims=True)
    buf = io.BytesIO()
    sf.write(buf, np.clip(x, -1, 1), target, format="WAV", subtype="PCM_16")
    return buf.getvalue(), mb
