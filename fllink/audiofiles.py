"""Audio files the model makes or brings: edit them with numpy (always into a new file) and hand them to FL's
browser so fl.ensure_channel can load them like any sample."""
from __future__ import annotations

import filecmp
import shutil
from pathlib import Path

import numpy as np
import soundfile as sf

from . import paths


def import_folder() -> Path:
    """Where imported files go: FL's "Rendered" audio folder in the user data folder, which FL's browser lists
    under "Rendered" [live untested], in a subfolder FLLink. The config setting "import_folder" overrides it."""
    custom = paths.config().get("import_folder")
    if custom:
        return Path(custom).expanduser()
    return paths.user_data() / "FL Studio" / "Audio" / "Rendered" / "FLLink"


def copy_in(file, name: str | None = None) -> dict:
    """Copy a sound file into the import folder. The same file again is not copied twice; another file of that name
    gets a number, nothing is overwritten. {"file", "item"}."""
    src = Path(file).expanduser()
    if not src.is_file():
        raise ValueError(f"{src} does not exist")
    with sf.SoundFile(str(src)):                              # a readable sound file, nothing else
        pass
    folder = import_folder()
    folder.mkdir(parents=True, exist_ok=True)
    stem, suffix = Path(name).stem if name else src.stem, src.suffix
    target, n = folder / f"{stem}{suffix}", 2
    while target.exists():
        if filecmp.cmp(src, target, shallow=False):
            return {"file": str(target), "item": f"{folder.name}/{target.name}"}
        target, n = folder / f"{stem} {n}{suffix}", n + 1
    shutil.copy2(src, target)
    return {"file": str(target), "item": f"{folder.name}/{target.name}"}


def process(file, out=None, trim: tuple[float, float] | None = None, fade_in: float = 0, fade_out: float = 0,
            reverse: bool = False, gain_db: float = 0, normalize_db: float | None = None) -> dict:
    """A new file: trim=(start s, end s), fades in seconds (equal-power), reverse, gain, then peak-normalize to
    normalize_db dBFS. The source stays. {"file", "seconds", "peak_db"}."""
    file = Path(file).expanduser()
    if out is not None and (out := Path(out).expanduser()).exists():
        raise FileExistsError(f"{out} exists. FLLink never writes over a sound file; choose another name.")
    x, rate = sf.read(str(file), always_2d=True)
    if trim:
        a, b = trim
        if not 0 <= a < b:
            raise ValueError("trim=(start, end) in seconds, start < end")
        x = x[int(a * rate): int(b * rate)]
    if not len(x):
        raise ValueError("Nothing left after trimming")
    if reverse:
        x = x[::-1]
    for seconds, at_start in ((fade_in, True), (fade_out, False)):
        n = min(len(x), int(seconds * rate))
        if n > 0:
            ramp = np.sin(np.linspace(0, np.pi / 2, n)) ** 2
            if at_start:
                x[:n] *= ramp[:, None]
            else:
                x[-n:] *= ramp[::-1, None]
    x = x * 10 ** (gain_db / 20)
    peak = float(np.abs(x).max())
    if normalize_db is not None and peak > 0:
        x = x * 10 ** (normalize_db / 20) / peak
        peak = float(np.abs(x).max())
    src = Path(file)
    target = Path(out) if out else paths.session_dir() / f"{src.stem}_edit.wav"
    n = 2
    while out is None and target.exists():
        target, n = paths.session_dir() / f"{src.stem}_edit{n}.wav", n + 1
    sf.write(str(target), x, rate, subtype="FLOAT")
    return {"file": str(target), "seconds": round(len(x) / rate, 3),
            "peak_db": round(20 * np.log10(max(peak, 1e-9)), 2)}
