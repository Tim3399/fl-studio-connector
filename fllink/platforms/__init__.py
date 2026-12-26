"""Everything that differs between macOS and Windows. The rest of FLLink never asks which system it runs on:
it calls `platforms.current`, the module for this system.

macos.py and windows.py offer the same names (tests/test_platforms.py checks that):

  NAME                          "macos" or "windows"
  MidiPort(pick, name)          the wake-up port: pick(names) chooses an existing one, or None: then the module
                                creates its own port `name`; .name, .created, .send(status, control, value)
  fl_user_data()                FL's user data folder if the system knows a non-default one, else None
  fl_install_dirs()             FL Studio's install folders, newest first
  fl_window_title()             the title of FL's main window ("Song.flp - FL Studio 2026"), "" if unknown
  press_run_last_script()       Ctrl/Cmd+Alt+Y in FL, only while FL has the keyboard; False if it did not happen
  press_move_mixer_track(left, times)   Alt/Opt+arrow in FL, the same way
  press_clone_channel()         Alt/Opt+C in FL: clones the selected channel (FLLink's ensure_channel)
  press_browser_search(text)    Ctrl/Cmd+F in FL's focused browser, the text, Enter: FL's own search (Tim)
  press_next_search_hit()       F3: the next search result
  press_escape()                Esc: ends the browser search
  press_edit(action)            FL's edit keys in the focused window: duplicate, copy, paste, delete (playlist sections)
  bring_fl_to_front()           make FL the window in front (FLLink Tap's "Done" card); False if it did not happen
  fl_windows()                  FL's visible windows: id, title, kind, box; [] where dropping files is not built
  window_at(x, y)               ids of the window at a screen point and of those around it, innermost first
  drop_file(path, x, y, let_go) drop a file there as if dragged from Explorer; let_go=False only asks the window
  KEYSTROKE_HINT                what the user must allow so that the two above work, "" if nothing
  vst3_dir()                    where FL finds VST3 plug-ins
  copy_as_admin(source, target) copy a bundle with admin rights; False if this system has no such way
  ninja_finds_compiler()        whether a Ninja build started from this process can find the C++ compiler
  write_launcher(folder, python)        write the file that starts `fllink connect` in its own window; its path

A module must import on every system, so system-only imports (winreg, ctypes.windll) stay inside the functions.
On any other system (Linux: tests and CI, no FL Studio) the macOS module is used: it needs nothing from macOS to
import, and its commands fail or return False there.
"""
from __future__ import annotations

import sys

if sys.platform == "win32":
    from . import windows as current
else:
    from . import macos as current

__all__ = ["current"]
