"""The final check of a song: what the saved arrangement, FL's mutes and one recording of the whole song say,
each finding with its bars. Reads only (the recording plays the song in real time)."""
from __future__ import annotations

import math

import numpy as np


def _gaps(clips: list[dict]) -> list[tuple[int, int]]:
    """Whole bars between the first and the last clip that no clip covers: [(first, last)]."""
    if not clips:
        return []
    end = max(c["bar"] + c["bars"] for c in clips)
    covered = set()
    for c in clips:
        covered.update(range(math.floor(c["bar"]), math.ceil(c["bar"] + c["bars"] - 1e-6)))
    out, run = [], None
    for bar in range(math.floor(min(c["bar"] for c in clips)), math.ceil(end - 1e-6)):
        if bar not in covered:
            run = (run[0], bar) if run else (bar, bar)
        elif run:
            out.append(run)
            run = None
    return out + ([run] if run else [])


def _sections(fl, x: np.ndarray, rate: int, markers: list[dict], every: int) -> list[dict]:
    import pyloudnorm as pyln
    i = fl.info()
    per_bar = i["ppb"] / i["ppq"] * 60 / i["tempo"]
    total = len(x) / rate / per_bar
    starts = sorted({1.0, *(m["bar"] for m in markers if m.get("name"))}) if markers else \
        [1.0 + n * every for n in range(int(total // every) + 1)]
    meter, out = pyln.Meter(rate), []
    for a, b in zip(starts, [*starts[1:], total + 1]):
        y = x[int((a - 1) * per_bar * rate): int((b - 1) * per_bar * rate)]
        if len(y) < 0.4 * rate:
            continue
        loud = meter.integrated_loudness(y)
        name = next((m["name"] for m in markers if abs(m["bar"] - a) < 1e-3), "")
        out.append({"bars": [round(a, 2), round(b, 2)], "name": name,
                    "lufs": round(float(loud), 1) if math.isfinite(loud) else None})
    return out


def check_song(fl, listen: bool = True, every: int = 8, file=None) -> dict:
    """{"ok", "problems": [{"bars", "what"}], "sections", "master", "source"}. listen=False skips the recording."""
    import soundfile as sf

    from .bridge import FLError
    from .playlist import arrangement, check
    a = arrangement(fl, file)
    problems = [{"bars": None, "what": p} for p in check(fl, file)["problems"]]
    for first, last in _gaps(a["clips"]):
        problems.append({"bars": [first, last], "what": f"Bars {first}-{last} are empty: no clip on any track."})
    b = fl.bridge
    try:
        live = b.call("link.project")
        index = {n: i for i, n, _ in live["channels"]}
        names = sorted({n for c in a["clips"] for n in c.get("channels", [])} & set(index))
        muted = b.batch([("channels.isChannelMuted", [index[n], True]) for n in names]) if names else []
        for n, m in zip(names, muted):
            if m:
                bars = sorted({c["bar"] for c in a["clips"] if n in c.get("channels", [])})
                problems.append({"bars": bars[:12], "what": f"Channel {n!r} is muted but has notes in clips."})
        tracks = sorted({c["track"] for c in a["clips"]})
        tmuted = b.batch([("playlist.isTrackMuted", [t]) for t in tracks]) if tracks else []
        for t, m in zip(tracks, tmuted):
            if m:
                bars = sorted({c["bar"] for c in a["clips"] if c["track"] == t})
                problems.append({"bars": bars[:12], "what": f"Playlist track {t} is muted but holds clips."})
    except FLError as e:
        problems.append({"bars": None, "what": f"Mutes not checked: {e}"})
    out = {"source": a["source"], "sections": [], "master": None}
    if listen:
        clip = fl.listen("full", hear=False, label="song check")
        x, rate = sf.read(str(clip.path), always_2d=True)
        s = clip.stats
        tp = s.get("true_peak_db")
        out["master"] = {"lufs": s.get("lufs"), "true_peak_db": tp}
        if tp is not None and tp > 0:
            problems.append({"bars": None, "what": f"The master clips: true peak {tp:+.1f} dBTP."})
        elif tp is not None and tp > -1:
            problems.append({"bars": None, "what": f"True peak {tp:+.1f} dBTP is above -1 dBTP (lossy files clip)."})
        low = (s.get("stereo_below_120hz") or {}).get("correlation")
        if low is not None and low < 0.8:
            problems.append({"bars": None, "what": f"Bass below 120 Hz is not mono (correlation {low})."})
        tail = x[-int(0.3 * rate):]
        if len(tail) and 20 * math.log10(max(float(np.sqrt((tail ** 2).mean())), 1e-9)) > -50:
            problems.append({"bars": [a["clips"][-1]["bar"] if a["clips"] else None],
                             "what": "Sound still runs at the song end: a reverb or delay tail may be cut off."})
        out["sections"] = _sections(fl, x, rate, a.get("markers", []), every)
    out.update(ok=not problems, problems=problems)
    return out
