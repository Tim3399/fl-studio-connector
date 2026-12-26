"""Effects FL knows: one .fst file each in the Plugin database."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from . import paths
from .platforms import current as platform


def _builtin_db() -> list[Path]:
    """FL's own copy of the database for its native effects, inside the install folder (readable on macOS
    even when the user's Documents are not)."""
    roots = []
    if os.environ.get("FLLINK_FL_DIR"):
        roots.append(Path(os.environ["FLLINK_FL_DIR"]))
    roots += platform.fl_install_dirs()
    return [r / "Data" / "Patches" / "Plugin database" for r in roots]


def effects(root: Path | None = None, kind: str = "Effects") -> dict[str, Path]:
    found: dict[str, Path] = {}
    for db in ([root] if root else [paths.plugin_db(), *_builtin_db()]):
        for base in (db / kind, db / "Installed" / kind):
            try:
                files = sorted(base.rglob("*.fst")) if base.is_dir() else ()
            except OSError:                                  # macOS may refuse to list Documents
                files = ()
            for f in files:
                found.setdefault(f.stem, f)
    return found


def instruments(root: Path | None = None) -> dict[str, Path]:
    """Instruments (generators) in FL's plug-in database: FL's own and the scanned VST/AU/CLAP ones."""
    return effects(root, "Generators")


SOUND = (".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg")


def sample_roots(midi_file: str | None) -> list[Path]:
    """FL's Packs folder, the folder of fl.import_audio, then the "sample_roots" setting of FLLink's config."""
    from .audiofiles import import_folder
    root = fl_root(midi_file)
    roots = [root / "Data" / "Patches" / "Packs"] if root else []
    roots.append(import_folder())
    return roots + [Path(p) for p in paths.config().get("sample_roots", [])]


def samples(midi_file: str | None, search: str = "", limit: int = 100) -> list[dict]:
    """Sound files whose folder or name contains every word of `search`: {"item": "Kicks/22in Kick.wav", "file"}.
    "item" is what fl.ensure_channel and channel.load take."""
    words = search.lower().split()
    out = []
    for base in sample_roots(midi_file):
        try:
            files = sorted(base.rglob("*")) if base.is_dir() else ()
        except OSError:
            files = ()
        for f in files:
            if f.suffix.lower() not in SOUND:
                continue
            item = f"{f.parent.name}/{f.name}"
            if all(w in str(f.relative_to(base)).lower() for w in words):
                out.append({"item": item, "file": str(f)})
                if len(out) >= limit:
                    return out
    return out


def find(name: str, root: Path | None = None) -> Path:
    if name.lower().endswith(".fst"):
        p = Path(name)
        if not p.is_file():
            raise ValueError(f"Preset file not found: {name}")
        return p.resolve()
    db = effects(root)
    key = name.lower().strip()
    exact = [p for n, p in db.items() if n.lower() == key]
    if exact:
        return exact[0]
    near = [n for n in db if key in n.lower()]
    if len(near) == 1:
        return db[near[0]]
    if not near and root is None:                          # a scanned plug-in at its usual place, even if unlistable
        for kind in ("VST3", "VST", "AU", "CLAP"):
            p = paths.plugin_db() / "Installed" / "Effects" / kind / f"{name.strip()}.fst"
            if os.path.lexists(p):
                return p
    raise ValueError(f"Effect '{name}' is " + (f"ambiguous: {near[:12]}" if near else
                     "not in FL's plug-in database. Scan in the Plugin Manager or use fl.plugins('search')."))


def fl_root(midi_file: str | None) -> Path | None:
    """FL's install folder, from the location of the midi.py that FL itself runs."""
    if os.environ.get("FLLINK_FL_DIR"):
        return Path(os.environ["FLLINK_FL_DIR"])
    parts = Path(midi_file).parts if midi_file else ()
    return Path(*parts[: len(parts) - 1 - parts[::-1].index("Shared")]) if "Shared" in parts else None


def presets(plugin: str, midi_file: str | None) -> dict[str, Path]:
    """The user's presets first, then FL's own."""
    bases = [paths.user_data() / "FL Studio" / "Presets" / "Plugin presets" / "Effects"]
    root = fl_root(midi_file)
    if root:
        bases.append(root / "Data" / "Patches" / "Plugin presets" / "Effects")
    found: dict[str, Path] = {}
    for base in bases:
        for folder in base.iterdir() if base.is_dir() else ():
            if folder.is_dir() and folder.name.lower() == plugin.lower().strip():
                for f in sorted(folder.rglob("*.fst")):
                    found.setdefault(f.stem, f)
    return found


def find_preset(plugin: str, preset: str, midi_file: str | None) -> Path:
    found = presets(plugin, midi_file)
    for name, path in found.items():
        if name.lower() == preset.lower().strip():
            return path
    near = [n for n in found if preset.lower().strip() in n.lower()]
    if len(near) == 1:
        return found[near[0]]
    raise ValueError(f"Preset {preset!r} for {plugin}: " + (f"ambiguous {near[:20]}" if near else
                     f"not found. Available: {list(found)[:40]}"))


def relative_to_fl(preset: Path, midi_file: str | None) -> str:
    """launchAudioEditor only takes a path relative to <FL Studio>/Data/System."""
    root = fl_root(midi_file)
    if root is None:
        raise ValueError("FL's installation folder is unknown. Set the environment variable FLLINK_FL_DIR.")
    system = root / "Data" / "System"
    if preset.drive.lower() != system.drive.lower():
        stage = Path(tempfile.gettempdir()) / "fllink"
        if stage.drive.lower() != system.drive.lower():
            raise ValueError("The preset is on another drive than FL Studio.")
        stage.mkdir(exist_ok=True)
        preset = Path(shutil.copy(preset, stage))
    return os.path.relpath(preset, system)
