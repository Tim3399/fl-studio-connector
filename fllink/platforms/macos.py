"""macOS: an IAC or own virtual CoreMIDI port for MIDI, System Events for shortcuts, ~/Library for plug-ins."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

NAME = "macos"

KEYSTROKE_HINT = ("On macOS the shortcut needs FL to be allowed to receive keystrokes from FLLink's terminal "
                  "(System Settings > Privacy > Accessibility) if it fails; else the user runs FLLinkNotes again.")

_ARROW = {True: 123, False: 124}                                    # key codes: left, right


class MidiPort:
    """The wake-up port: an IAC port named FLLink if one exists, else FLLink's own virtual CoreMIDI source "FLLink"
    (mido / python-rtmidi), which needs no IAC setup and lives while this process holds it."""

    def __init__(self, pick, name: str = "FLLink"):
        import mido
        self.mido = mido
        found = pick(mido.get_output_names())
        self.created = found is None
        self.name = found or name
        self.port = mido.open_output(self.name, virtual=self.created)

    def send(self, status: int, control: int, value: int) -> None:
        self.port.send(self.mido.Message.from_bytes([status, control, value]))


def fl_user_data() -> Path | None:
    return None                                                     # always ~/Documents/Image-Line


def fl_install_dirs() -> list[Path]:
    return sorted(Path("/Applications").glob("FL Studio 20*.app/Contents/Resources/FL"), reverse=True)


def fl_window_title() -> str:
    return ""


def press_run_last_script() -> bool:
    return _keys('keystroke "y" using {command down, option down}')


def press_clone_channel() -> bool:
    return _keys('keystroke "c" using {option down}')               # Opt+C [not tested live on macOS]


def press_edit(action: str) -> bool:
    """FL's edit keys: duplicate (Cmd+B), copy (Cmd+C), paste (Cmd+V), delete (forward delete)
    [not tested live on macOS]."""
    if action == "delete":
        return _keys("key code 117")
    key = {"duplicate": "b", "copy": "c", "paste": "v"}.get(action)
    if key is None:
        raise ValueError(f"unknown edit action {action!r}")
    return _keys(f'keystroke "{key}" using {{command down}}')


def press_browser_search(text: str, enter: bool = True) -> bool:
    """Cmd+F in FL's focused browser, the old text removed (Cmd+A, Delete), the text, Return; an empty text clears
    the search [not tested live on macOS]."""
    quoted = text.replace("\\", "\\\\").replace('"', '\\"')
    typed = f'keystroke "{quoted}"\n' if text else ""
    return _keys(f'keystroke "f" using {{command down}}\ndelay 0.2\nkeystroke "a" using {{command down}}\n'
                 f'key code 51\n{typed}' + ("key code 36" if enter else ""))


def press_next_search_hit() -> bool:
    return _keys("key code 99")                                     # F3


def press_escape() -> bool:
    return _keys("key code 53")


def bring_fl_to_front() -> bool:
    return _keys("")


def press_move_mixer_track(left: bool, times: int) -> bool:
    return _keys(f"repeat {times} times\nkey code {_ARROW[left]} using {{option down}}\ndelay 0.05\nend repeat")


def _keys(keys: str) -> bool:
    script = '''tell application "System Events"
set fl to first process whose name contains "FL Studio" or name contains "OsxFL"
set frontmost of fl to true
delay 0.3
if frontmost of fl then
tell fl
%s
end tell
return "ok"
end if
end tell'''
    try:
        done = subprocess.run(["/usr/bin/osascript", "-e", script % keys], capture_output=True, text=True, timeout=30)
    except OSError:                                                 # not macOS
        return False
    return done.stdout.strip() == "ok"


def fl_windows() -> list[dict]:
    return []                                                       # not built: needs its own drag code on macOS


def window_at(x: int, y: int) -> list[int]:
    return []


def drop_file(path: str, x: int, y: int, let_go: bool) -> dict:
    raise OSError("Dropping files onto FL is not built for macOS yet.")


def vst3_dir() -> Path:
    return Path.home() / "Library" / "Audio" / "Plug-Ins" / "VST3"


def copy_as_admin(source: Path, target: Path) -> bool:
    return False                                                    # the user's own Library needs no admin rights


def ninja_finds_compiler() -> bool:
    return True


def write_launcher(folder: Path, python: Path) -> Path:
    """connect.command: Finder opens it in Terminal."""
    path = folder / "connect.command"
    path.write_text(f'#!/bin/sh\n# FLLink connector: leave this window open while you work with FL Studio.\n'
                    f'exec "{python}" -m fllink connect\n', encoding="utf-8")
    os.chmod(path, 0o700)                                           # only the user starts it
    # FLLink Tap starts this one without Terminal (Tim: no terminal window); it ends when no tap is left.
    hidden = folder / "connect-hidden.sh"
    hidden.write_text(f'#!/bin/sh\nexec "{python}" -m fllink connect --with-tap > "{folder / "connector.log"}" 2>&1\n',
                      encoding="utf-8")
    os.chmod(hidden, 0o700)
    return path
