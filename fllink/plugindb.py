"""Effects FL knows: one .fst file each in the Plugin database."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

from . import paths


def _builtin_db() -> list[Path]:
    """FL's own copy of the database for its native effects, inside the install folder (readable on macOS
    even when the user's Documents are not)."""
    roots = []
    if os.environ.get("FLLINK_FL_DIR"):
        roots.append(Path(os.environ["FLLINK_FL_DIR"]))
    if sys.platform == "darwin":
        roots += sorted(Path("/Applications").glob("FL Studio 20*.app/Contents/Resources/FL"), reverse=True)
    elif sys.platform == "win32":
        base = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Image-Line"
        roots += sorted(base.glob("FL Studio*"), reverse=True)
    return [r / "Data" / "Patches" / "Plugin database" for r in roots]


def effects(root: Path | None = None) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for db in ([root] if root else [paths.plugin_db(), *_builtin_db()]):
        for base in (db / "Effects", db / "Installed" / "Effects"):
            try:
                files = sorted(base.rglob("*.fst")) if base.is_dir() else ()
            except OSError:                                  # macOS may refuse to list Documents
                files = ()
            for f in files:
                found.setdefault(f.stem, f)
    return found


def find(name: str, root: Path | None = None) -> Path:
    if name.lower().endswith(".fst"):
        p = Path(name)
        if not p.is_file():
            raise ValueError(f"Preset-Datei nicht gefunden: {name}")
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
    raise ValueError(f"Effekt '{name}' ist " + (f"mehrdeutig: {near[:12]}" if near else
                     "nicht in FLs Plugin-Datenbank. Im Plugin Manager scannen oder fl.plugins('suchwort') nutzen."))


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
    raise ValueError(f"Preset {preset!r} für {plugin}: " + (f"mehrdeutig {near[:20]}" if near else
                     f"nicht gefunden. Vorhanden: {list(found)[:40]}"))


def relative_to_fl(preset: Path, midi_file: str | None) -> str:
    """launchAudioEditor only takes a path relative to <FL Studio>/Data/System."""
    root = fl_root(midi_file)
    if root is None:
        raise ValueError("FLs Installationsordner ist unbekannt. Umgebungsvariable FLLINK_FL_DIR setzen.")
    system = root / "Data" / "System"
    if preset.drive.lower() != system.drive.lower():
        stage = Path(tempfile.gettempdir()) / "fllink"
        if stage.drive.lower() != system.drive.lower():
            raise ValueError("Das Preset liegt auf einem anderen Laufwerk als FL Studio.")
        stage.mkdir(exist_ok=True)
        preset = Path(shutil.copy(preset, stage))
    return os.path.relpath(preset, system)
