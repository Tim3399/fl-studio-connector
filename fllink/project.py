"""Which project a script is for (Tim): it names the project, FLLink compares that with what FL has open and refuses
before the first step if they differ.

    # project: Song.flp          a line in the comment block at the top of the script; or project="Song.flp" (MCP),
                                 fllink exec --project Song.flp

Scripts that only read need no name. A script that changes something without one is refused as well, with the line to
add: a hint would come with the answer, when the wrong project is already changed.

The name is the file name in the line "[FL project: ...]" that starts every answer; the whole line may be pasted.
Song.flp and Song_fllink.flp are two projects. FLLink Tap's id cannot tell them apart ("Save as" copies it), so an id
counts only while FLLink knows no file name: the project was never saved, or FL does not show its name (macOS).
"""
from __future__ import annotations

import ast
import os
import re
import unicodedata

from .changelog import is_change
from .check import REFUSED
from .platforms import current as platform

UNSAVED = "unsaved"
_NO_ID = "ohne-id"                                 # changelog.project_id() without a tap and without a title
_ID = re.compile(r"[0-9a-f]{16}|titel-.*|" + _NO_ID)
_FILE = re.compile(r"[^\\/:*?\"<>|]+?\.flp", re.I)

# Commands that leave the project as it is; every other command of these classes changes it, new ones included.
# FLLink Tap's start check loads only FLLink's own plug-in and must work before anything else, so it counts as reading.
READS = {
    "FL": {"ab", "add_project_root", "arrangement", "busy", "channel", "check_arrangement", "check_song",
           "compare_reference", "dynamics", "ensure_piano_roll_ready", "ensure_tap", "export", "export_finish", "info",
           "instruments", "key", "listen", "markers", "multitrack", "notes", "pattern", "piano_roll_status", "play",
           "playlist_track", "plugins", "presets", "process_audio", "project", "project_files", "project_header",
           "samples", "scan", "select", "sibilance", "snapshot", "stems_sidechain", "stop", "style", "tap_window",
           "tempo_at", "theme", "track", "tuning", "use_fllink_project", "why_silent"},
    "Labelled": {"current_preset", "get", "info", "instrument", "key", "params", "presets", "read"},
    "Effect": {"allowed", "band_info", "compresses", "current", "get", "layout", "mapping", "names", "params",
               "slot_names"},
}
READS_WITHOUT_VALUES = {"tempo", "time_signature", "swing", "volume", "pan", "pitch", "stereo", "polarity", "crossovers"}
CHANGES_WITH = {"style": "apply", "pattern": "create"}               # fl.style() plans, fl.style(apply=True) does it


def _bases() -> dict:
    from .arrange import Labelled
    from .fx.base import Effect
    from .sdk import FL
    return {"FL": FL, "Labelled": Labelled, "Effect": Effect}


def _is_false(node) -> bool:
    return isinstance(node, ast.Constant) and not node.value


def changes(cls: type | None, name: str, call: ast.Call) -> bool:
    """Does this command of an FLLink class change the project?"""
    kind = next((k for k, base in _bases().items() if cls and issubclass(cls, base)), None)
    if kind is None:
        return False
    named = {k.arg: k.value for k in call.keywords}
    if name in CHANGES_WITH:
        value = named.get(CHANGES_WITH[name])
        if value is None:                                             # fl.style(True), fl.pattern("Verse", True)
            place = 0 if name == "style" else 1
            value = call.args[place] if len(call.args) > place else None
        return value is not None and not _is_false(value)
    if name == "arrange" and kind == "FL":
        dry = named.get("dry", call.args[1] if len(call.args) > 1 else None)
        return dry is None or _is_false(dry)
    if name in READS_WITHOUT_VALUES and not call.args and not call.keywords:
        return False
    return name not in READS[kind]


def raw_changes(call: ast.Call) -> bool:
    """fl.bridge.call("mixer.setTrackVolume", ...): FL's own functions."""
    if call.func.attr == "call" and call.args and isinstance(call.args[0], ast.Constant):
        return is_change(str(call.args[0].value))
    return True


def declared(code: str) -> str:
    """The project named in the comment block at the top of a script."""
    for line in code.lstrip("\ufeff").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            break
        if m := re.match(r"#\s*project\s*:\s*(.+)", line, re.I):
            return m[1].strip()
    return ""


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


def _plain(name: str) -> str:
    name = unicodedata.normalize("NFC", re.split(r"[\\/]", name.strip().strip("\"'`"))[-1]).casefold()
    return name if name.endswith(".flp") else name + ".flp"


def _song(name: str) -> str:
    return _plain(name).removesuffix(".flp").removesuffix("_fllink")


def _parse(wanted: str) -> tuple[str, str]:
    """(file name, id) from "Song.flp", an id, or the whole line "[FL project: Song.flp · id 0123... · unsaved changes]"."""
    text = re.sub(r"^\[?\s*(FL project:)?\s*", "", wanted.strip(), flags=re.I).removesuffix("]").strip()
    name, pid = [], ""
    for part in text.split(" · "):
        bare = part.strip().removeprefix("id ").strip()
        if _ID.fullmatch(bare):
            pid = bare
        elif part.strip() != "unsaved changes" and not part.startswith("file unknown"):
            name.append(part)
    return " · ".join(name).strip(), pid


def mismatch(wanted: str, name: str | None, pid: str) -> bool:
    """Is the open project (name, id) another one than the script wants?"""
    file, wanted_id = _parse(wanted)
    if name is None:
        return wanted_id != pid if wanted_id else file.casefold() != UNSAVED
    if not file or (file.casefold() == UNSAVED and _plain(name) != _plain(UNSAVED)):
        return True                                                   # an id cannot tell Song from Song_fllink
    return _plain(file) != _plain(name) or (bool(wanted_id) and wanted_id != pid)


def refusal(fl, wanted: str, changing: list[tuple[int, str]]) -> str:
    """Why this script must not run against the open project; "" if it may. changing: (line, command) that change it."""
    if fl is None or (not wanted and not changing):
        return ""
    try:
        name = open_name(fl)
        pid = fl.changes.project_id()
    except Exception as e:                                            # FL closed or busy: nothing is certain
        return f"{REFUSED}FLLink could not check which project FL has open: {e}"
    if wanted and not mismatch(wanted, name, pid):
        return ""
    token = name or (pid if pid != _NO_ID else UNSAVED)
    shown = name or f"a project without a known file name ({'never saved' if pid == _NO_ID else f'id {pid}'})"
    use = f"put this line at the top of the script: # project: {token}   (MCP: project={token!r})"
    if not wanted:
        line, command = changing[0]
        return (f"{REFUSED}line {line} ({command}) changes the project, but the script does not say which project it is "
                f"for. FL has {shown} open. If that is the project this work is for, {use}")
    file, _ = _parse(wanted)
    why = f"the script is for {file or wanted}, but FL has {shown} open. The project is unchanged."
    if name and file and _song(file) == _song(name) and _plain(file) != _plain(name):
        why += " These are two files of one song: the main project and its FLLink copy."
    return f"{REFUSED}{why} The script runs once {file or wanted} is open in FL. Only if the open project is the right one, {use}"
