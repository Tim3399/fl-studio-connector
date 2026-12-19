"""Where FL Studio keeps its user data."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def user_data() -> Path:
    """Documents/Image-Line, or the folder chosen in FL's File settings."""
    if os.environ.get("FLLINK_USER_DATA"):
        return Path(os.environ["FLLINK_USER_DATA"]).expanduser()
    if sys.platform == "win32":
        import winreg
        for key, value, suffix in (
            (r"Software\Image-Line\Shared\Paths", "Shared data", ""),
            (r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders", "Personal", "Image-Line"),
        ):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                    found = os.path.expandvars(winreg.QueryValueEx(k, value)[0]).strip()
            except OSError:
                continue
            if found:
                return Path(found) / suffix
    return Path.home() / "Documents" / "Image-Line"


def script_dir() -> Path:
    return user_data() / "FL Studio" / "Settings" / "Hardware" / "FLLink"


def piano_roll_dir() -> Path:
    return user_data() / "FL Studio" / "Settings" / "Piano roll scripts"


def plugin_db() -> Path:
    return user_data() / "FL Studio" / "Presets" / "Plugin database"


def recent_projects() -> list[Path]:
    """The .flp files in FL's recent-files list, which also knows projects outside FL Studio/Projects."""
    import re
    try:
        text = (user_data() / "FL Studio" / "Settings" / "Browser" / "Recent files.scr").read_bytes()
    except OSError:
        return []
    found = []
    for raw in re.findall(rb"(?:[A-Za-z]:\\|/)[^\x00-\x1f\"]*?\.flp", text):
        p = Path(raw.decode("utf-8", "replace"))
        if p not in found and "Backup" not in p.parts and p.is_file():
            found.append(p)
    return found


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
