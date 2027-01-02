"""fllink/platforms is the only place that knows the operating system, and both systems offer the same names."""
import inspect
import re
from pathlib import Path

import pytest

from fllink import connector, hotkey, paths, wake
from fllink.platforms import current, macos, windows

PACKAGE = Path(macos.__file__).parent.parent


def _public(module) -> dict:
    return {name: (list(inspect.signature(obj).parameters) if inspect.isfunction(obj) else
                   list(inspect.signature(obj.send).parameters) if inspect.isclass(obj) else type(obj).__name__)
            for name, obj in vars(module).items()
            if not name.startswith("_") and getattr(obj, "__module__", module.__name__) == module.__name__
            and not inspect.ismodule(obj) and name not in ("annotations", "Path")}


def test_both_systems_offer_the_same_names_and_parameters():
    assert _public(macos) == _public(windows)
    assert macos.NAME == "macos" and windows.NAME == "windows" and current in (macos, windows)


def test_only_platforms_asks_for_the_operating_system():
    asks = re.compile(r"sys\.platform|os\.name\b|platform\.system\(|\bwinreg\b|\bwindll\b|osascript")
    found = [f"{f.relative_to(PACKAGE)}:{n}" for f in sorted(PACKAGE.rglob("*.py"))
             if "platforms" not in f.parts and "fl_script" not in f.parts
             for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1) if asks.search(line)]
    assert not found, f"Move this into fllink/platforms: {found}"


def test_launchers(tmp_path):
    python = Path("/usr/bin/python3")                              # written as this system spells the path
    mac = macos.write_launcher(tmp_path, python)
    assert mac.name == "connect.command" and f'exec "{python}" -m fllink connect' in mac.read_text()
    win = windows.write_launcher(tmp_path, Path("C:/Python/pythonw.exe"))
    assert win.name == "connect.cmd" and "python.exe" in win.read_text() and "pythonw" not in win.read_text()
    hidden = (tmp_path / "connect-hidden.cmd").read_text()                   # FLLink Tap starts it without a window
    assert "-m fllink connect --with-tap" in hidden and "connector.log" in hidden and "pause" not in hidden
    assert "--with-tap" in (tmp_path / "connect-hidden.sh").read_text()
    assert connector.launcher() == paths.session_dir() / current.write_launcher(tmp_path, Path("x")).name


def test_wake_and_hotkeys_go_through_the_platform(monkeypatch):
    sent, pressed = [], []

    class Port:
        def __init__(self, pick, name): self.name = pick(["Other", "IAC FLLink Bus"])
        def send(self, *message): sent.append(message)

    monkeypatch.setattr(current, "MidiPort", Port)
    monkeypatch.setattr(current, "press_move_mixer_track", lambda left, times: pressed.append((left, times)) or True)
    monkeypatch.delenv("CODEX_SANDBOX", raising=False)
    port = wake.open_port()
    port()
    assert port.name == "IAC FLLink Bus" and sent == [(0xBF, 119, 127)]          # CC 119 = 127 on channel 16
    from fllink import tap
    from fllink.bridge import FLError
    tap.new_job()
    with pytest.raises(FLError, match="pressed no key"):                   # not allowed in this job yet
        hotkey.move_mixer_track(1)
    monkeypatch.setitem(tap._input, "ok", True)
    assert hotkey.move_mixer_track(-3) and hotkey.move_mixer_track(2) and hotkey.move_mixer_track(0)
    assert pressed == [(True, 3), (False, 2)]


def test_the_mido_message_is_the_same_wake_up():
    import mido
    m = mido.Message.from_bytes([0xBF, 119, 127])
    assert (m.type, m.channel, m.control, m.value) == ("control_change", 15, 119, 127)


def test_mac_creates_its_own_port_when_none_exists(monkeypatch):
    """Tim: after a restart the port was gone and the user had to create it. Now FLLink creates it."""
    import sys
    import types
    from fllink.platforms import macos
    opened = []
    fake = types.SimpleNamespace(get_output_names=lambda: ["Other"],
                                 open_output=lambda name, virtual=False: opened.append((name, virtual)) or object())
    monkeypatch.setitem(sys.modules, "mido", fake)
    port = macos.MidiPort(wake._pick, "FLLink")
    assert port.created and port.name == "FLLink" and opened == [("FLLink", True)]
    fake.get_output_names = lambda: ["IAC Driver FLLink"]
    port = macos.MidiPort(wake._pick, "FLLink")
    assert not port.created and opened[-1] == ("IAC Driver FLLink", False)
