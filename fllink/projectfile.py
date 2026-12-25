"""The file name of the project FL has open. Its own module, so that fllink.sdk can name the project without importing
fllink.project, which looks at fllink.sdk's classes (CodeQL: cyclic import)."""
from __future__ import annotations

import os
import re

from .platforms import current as platform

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
