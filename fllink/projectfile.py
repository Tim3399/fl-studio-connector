"""The file name of the project FL has open. Its own module, so that fllink.sdk can name the project without importing
fllink.project, which looks at fllink.sdk's classes (CodeQL: cyclic import)."""
from __future__ import annotations

import os
import re

from .platforms import current as platform


class ProjectNotFound(ValueError):
    """FLLink does not know the open project's file. reason: "unnamed" (FL shows no file name: never saved, or FL does
    not tell, as on macOS), "missing" (FL names a file that is in none of the known folders, such as after a move) or
    "ambiguous" (several files have that name). name: the file name FL shows; files: the files of an ambiguous name."""

    def __init__(self, text: str, reason: str, name: str | None = None, files=()):
        super().__init__(text)
        self.reason, self.name, self.files = reason, name, [str(f) for f in files]


_FILE = re.compile(r"[^\\/:*?\"<>|]+?\.flp", re.I)


def open_name(fl) -> str | None:
    """File name of the open project, or None: never saved, or FL does not show it."""
    if os.environ.get("FLLINK_PROJECT"):
        return os.path.basename(os.environ["FLLINK_PROJECT"])
    title = fl.info()["title"]
    if ".flp" not in title.lower():
        title = platform.fl_window_title() or title
    if found := _FILE.findall(title):                                 # also if FLLink cannot find the file itself
        return found[0].strip()
    try:
        return fl._project_file()[0].name
    except (ValueError, OSError):
        return None
