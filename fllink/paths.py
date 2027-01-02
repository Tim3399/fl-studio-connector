"""Where FL Studio keeps its user data."""
from __future__ import annotations

import os
from pathlib import Path

from .platforms import current as platform


def user_data() -> Path:
    """Documents/Image-Line, or the folder chosen in FL's File settings."""
    if os.environ.get("FLLINK_USER_DATA"):
        return Path(os.environ["FLLINK_USER_DATA"]).expanduser()
    return platform.fl_user_data() or Path.home() / "Documents" / "Image-Line"


def script_dir() -> Path:
    return user_data() / "FL Studio" / "Settings" / "Hardware" / "FLLink"


def piano_roll_dir() -> Path:
    return user_data() / "FL Studio" / "Settings" / "Piano roll scripts"


def plugin_db() -> Path:
    return user_data() / "FL Studio" / "Presets" / "Plugin database"


def recent_projects() -> list[Path]:
    """The .flp files in FL's recent-files list, which also knows projects outside FL Studio/Projects. The file may
    hold the paths as bytes or as UTF-16 (both are read)."""
    import re
    try:
        raw = (user_data() / "FL Studio" / "Settings" / "Browser" / "Recent files.scr").read_bytes()
    except OSError:
        return []
    texts = [raw.decode("utf-8", "replace")]
    if raw.count(b"\x00") > len(raw) // 4:                  # UTF-16 (Windows)
        texts += [raw.decode("utf-16-le", "replace"), raw[1:].decode("utf-16-le", "replace")]
    found = []
    for text in texts:
        for m in re.findall(r"(?:[A-Za-z]:\\|/)[^\x00-\x1f\"]*?\.flp", text, re.I):
            p = Path(m)
            if p not in found and "Backup" not in p.parts and p.is_file():
                found.append(p)
    return found


def config() -> dict:
    """~/FLLink/config.json, the user's settings for FLLink (empty if missing or broken)."""
    import json
    try:
        return json.loads((Path.home() / "FLLink" / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def project_roots() -> list[Path]:
    """Folders searched for the open project's .flp: FLLINK_PROJECT_ROOTS (separated by os.pathsep),
    "project_roots" in ~/FLLink/config.json, then FL Studio/Projects."""
    roots = [Path(p).expanduser() for p in os.environ.get("FLLINK_PROJECT_ROOTS", "").split(os.pathsep) if p]
    roots += [Path(p).expanduser() for p in config().get("project_roots", []) if isinstance(p, str)]
    roots.append(user_data() / "FL Studio" / "Projects")
    return list(dict.fromkeys(roots))


def save_places() -> list[Path]:
    """Folders where a user may save a new project: FL's projects and the folders of its recent files (and their
    parents), the remembered project roots, Documents, Desktop, Music and every OneDrive (Windows names its folder in
    OneDrive / OneDriveConsumer / OneDriveCommercial, also on another drive)."""
    home = Path.home()
    places = [*project_roots()]
    for f in recent_projects():
        places += [f.parent, f.parent.parent]
    for env in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if os.environ.get(env):
            places.append(Path(os.environ[env]))
    places += [home / "Documents", home / "Desktop", home / "Music", *sorted(home.glob("OneDrive*"))]
    return [p for p in dict.fromkeys(places) if p.is_dir()]


_SKIP = {"appdata", "library", "node_modules", "backup", "$recycle.bin", "windows", "program files"}


def fresh_projects(name: str, since: float, depth: int = 3) -> list[Path]:
    """Files called `name` (from FL's window title) written at or after `since`, up to `depth` folders below each of
    save_places(). For a project saved the first time: FL writes its recent-files list later (TR), so that list does
    not know the new file yet."""
    found, seen = set(), set()

    def walk(folder: Path, left: int) -> None:
        try:
            real = folder.resolve()
            if real in seen:
                return
            seen.add(real)
            with os.scandir(folder) as it:
                for e in it:
                    if e.is_file() and e.name.lower() == name.lower() and e.stat().st_mtime >= since - 2:
                        found.add(Path(e.path).resolve())
                    elif left and e.is_dir(follow_symlinks=False) and not e.name.startswith(".") \
                            and e.name.lower() not in _SKIP:
                        walk(Path(e.path), left - 1)
        except OSError:
            pass  # a folder we may not read is skipped
    for place in save_places():
        walk(place, depth)
    return sorted(found)


def add_project_root(folder) -> list[Path]:
    """Remember a folder in ~/FLLink/config.json so the open project is found there. Returns all roots."""
    import json
    folder = Path(folder).expanduser().resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"{folder} is not a folder.")
    data = config()
    roots = [r for r in data.get("project_roots", []) if isinstance(r, str)]
    if str(folder) not in roots:
        data["project_roots"] = [*roots, str(folder)]
        path = Path.home() / "FLLink" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    return project_roots()


def exchange_dir() -> Path:
    """Where host and FL swap command.json and response.json. It must be the script's own folder:
    FL 26.1.7's Python refuses open() anywhere else (checked on macOS: ~/FLLink, /tmp and Settings fail)."""
    d = Path(os.environ["FLLINK_EXCHANGE"]).expanduser() if os.environ.get("FLLINK_EXCHANGE") else script_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def session_dir() -> Path:
    d = Path(os.environ.get("FLLINK_SESSION", Path.home() / "FLLink"))
    d.mkdir(parents=True, exist_ok=True)
    return d
