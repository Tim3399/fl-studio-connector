"""Press FL shortcuts, and only when FL really has the keyboard: "run last script again" and moving mixer tracks.
How a key is pressed differs per system and lives in fllink.platforms."""
from __future__ import annotations

from .platforms import current as platform


def run_last_script() -> bool:
    """Ctrl+Alt+Y (Windows) or Cmd+Opt+Y (macOS)."""
    from .tap import check_input
    check_input("running the last script again")
    return platform.press_run_last_script()


def move_mixer_track(steps: int) -> bool:
    """Alt/Opt+Left (steps < 0) or Right (steps > 0), |steps| times: FL moves the selected mixer track/s by one each
    time (FL manual, Basics > Shortcuts > Mixer). The caller selects the track and focuses the mixer first."""
    if not steps:
        return True
    from .tap import check_input
    check_input("moving a mixer track")
    return platform.press_move_mixer_track(steps < 0, abs(steps))
