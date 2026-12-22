"""Bring the master to a loudness target: listen, set the master limiter's gain and ceiling, listen again.

Every pass is measured from a real recording at the master (integrated LUFS and true peak). If the target is not
reached, the master limiter is set back to what it was (a limiter FLLink added goes to mix 0). Everything else stays as
it is: the user may have moved a fader meanwhile.
"""
from __future__ import annotations

from .bridge import FLError
from .fx.base import parse_value


def _db(fx, name: str, default: float) -> float:
    got = parse_value(fx.get(name)["display"])
    return got[0] if got else default


def master_to(fl, lufs: float = -14.0, true_peak: float = -1.0, bars: tuple[float, float] | str = "full",
              tolerance: float = 0.5, passes: int = 4, max_gain: float = 12.0, hear: bool = True) -> dict:
    """Integrated loudness to `lufs` and true peak at or below `true_peak` dBTP, with Fruity Limiter on the master
    (added if missing, as the last effect before FLLink Tap). Returns the measurement of each pass."""
    if not -30 <= lufs <= -5 or not -6 <= true_peak <= 0:
        raise ValueError("lufs is -30..-5, true_peak is -6..0 dBTP")
    snap = fl.snapshot("before master_to")
    master = fl.track(0)
    was = {f.slot: f._state() for f in master.fx if f.plugin == "Fruity Limiter"}
    log = []
    try:
        lim = master.limiter()
        gain, ceiling = _db(lim, "Gain", 0.0), min(_db(lim, "Limiter ceiling", 0.0), true_peak - 0.3)
        lim.setup(ceiling=ceiling)
        for n in range(passes):
            clip = fl.listen(bars, hear=False, label=f"master pass {n + 1}", offline=False)
            got, peak = clip.stats.get("lufs"), clip.stats.get("true_peak_db")
            if got is None:
                raise FLError("The master is silent in these bars. Nothing to measure.")
            log.append({"pass": n + 1, "gain_db": round(gain, 2), "ceiling_db": round(ceiling, 2),
                        "lufs": got, "true_peak_db": peak})
            if abs(got - lufs) <= tolerance and peak <= true_peak:
                if hear:
                    fl.outbox.append(clip)
                return {"lufs": got, "true_peak_db": peak, "gain_db": round(gain, 2), "ceiling_db": round(ceiling, 2),
                        "passes": log, "snapshot": snap["name"]}
            if peak > true_peak:                               # inter-sample peaks above the limiter's sample ceiling
                ceiling -= peak - true_peak + 0.1
            gain += lufs - got
            if gain > max_gain:
                raise FLError(f"The mix needs more than {max_gain:g} dB limiter gain for {lufs:g} LUFS. "
                              "Raise the tracks or compress before the master.")
            lim.setup(gain=gain, ceiling=ceiling)
        raise FLError(f"{lufs:g} LUFS / {true_peak:g} dBTP not reached in {passes} passes: {log}")
    except BaseException:                                          # Ctrl+C too
        for f in master.fx:
            if f.plugin == "Fruity Limiter":
                if f.slot in was:
                    f._put_back(was[f.slot])
                else:
                    f.bypass()                                     # scripts cannot remove it
        raise
