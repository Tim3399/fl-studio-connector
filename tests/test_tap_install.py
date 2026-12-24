"""Windows: a loader in the system VST3 folder once, FLLink Tap itself in ~/FLLink/tap/core (Tim: no admin prompt
for every update). Runs on every system: the platform's TAP_LOADER switch is set here."""
from pathlib import Path

import pytest

from fllink import tap


def _bundle(root: Path, text: str, loader: bool = False) -> Path:
    b = root / "FLLinkTap.vst3"
    (b / "Contents" / "x86_64-win").mkdir(parents=True)
    (b / "Contents" / "x86_64-win" / "FLLinkTap.vst3").write_text(text)
    if loader:
        (b / "Contents" / "Resources").mkdir()
        (b / "Contents" / "Resources" / "fllink-loader.txt").write_text(tap.LOADER_VERSION + "\n")
    return b


@pytest.fixture
def win(tmp_path, monkeypatch):
    system = tmp_path / "system"
    monkeypatch.setattr(tap.platform, "TAP_LOADER", True, raising=False)
    monkeypatch.setattr(tap.platform, "vst3_dir", lambda: system)
    monkeypatch.delenv("FLLINK_VST3_DIR", raising=False)
    copies = []

    def admin(source, target):                                    # the UAC prompt
        copies.append(target)
        import shutil
        shutil.rmtree(target, ignore_errors=True)                 # robocopy /MIR replaces the old copy
        shutil.copytree(source, target)
        return True
    monkeypatch.setattr(tap.platform, "copy_as_admin", admin)
    real = tap._copy_bundle

    def copy(bundle, target):                                     # the system folder: only with admin rights
        if system in target.parents:
            return admin(bundle, target)
        return real(bundle, target)
    monkeypatch.setattr(tap, "_copy_bundle", copy)
    return {"root": tmp_path, "system": system, "admin": copies}


def test_the_loader_needs_admin_once_and_updates_need_none(win):
    loader = _bundle(win["root"] / "l", "loader", loader=True)
    first = _bundle(win["root"] / "a", "build 1")
    tap.install(first, loader)
    assert len(win["admin"]) == 1 and tap.loader_version(win["system"] / "FLLinkTap.vst3") == tap.LOADER_VERSION
    tap.install(_bundle(win["root"] / "b", "build 2"), loader)
    assert len(win["admin"]) == 1                                   # an update: no admin prompt (Tim)
    order = tap._order(tap.core_dir())
    assert len(order) == 2 and all(n.replace("-", "").replace("_", "").isalnum() for n in order)
    newest = tap.core_dir() / order[0] / "FLLinkTap.vst3" / "Contents" / "x86_64-win" / "FLLinkTap.vst3"
    assert newest.read_text() == "build 2"


def test_a_loaded_build_is_kept_and_never_overwritten(win):
    loader = _bundle(win["root"] / "l", "loader", loader=True)
    tap.install(_bundle(win["root"] / "a", "build 1"), loader)
    first = tap._order(tap.core_dir())[0]
    (tap.core_dir() / "loaded-1234.txt").write_text(first)          # FL runs with it
    for k in range(2, 6):
        tap.install(_bundle(win["root"] / f"b{k}", f"build {k}"), loader)
    order = tap._order(tap.core_dir())
    assert first in order and (tap.core_dir() / first).is_dir()      # FL still has it: kept, as a fallback too
    assert len([p for p in tap.core_dir().iterdir() if p.is_dir()]) == tap.KEEP_BUILDS + 1
    again = tap.install_core(_bundle(win["root"] / "same", "build 5"))
    assert again["new"] is False and again["order"][0] == tap._order(tap.core_dir())[0]


def test_an_old_full_tap_in_the_system_folder_is_replaced_by_the_loader(win):
    old = win["system"] / "FLLinkTap.vst3"
    _bundle(win["system"], "full tap 0.6")
    assert tap.loader_version(old) == ""
    tap.install(_bundle(win["root"] / "a", "build 1"), _bundle(win["root"] / "l", "loader", loader=True))
    assert tap.loader_version(old) == tap.LOADER_VERSION


def test_the_connector_start_installs_a_new_build_without_admin(win, monkeypatch):
    loader = _bundle(win["root"] / "l", "loader", loader=True)
    tap.install(_bundle(win["root"] / "a", "build 1"), loader)
    newer = _bundle(win["root"] / "n", "build 2")
    monkeypatch.setattr(tap, "_built", lambda loader=False: newer)
    got = tap.update_core()
    assert got and got["new"] and len(win["admin"]) == 1
    assert tap.update_core() is None                               # already there: nothing to do


def test_macos_copies_the_tap_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(tap.platform, "TAP_LOADER", False, raising=False)
    monkeypatch.setenv("FLLINK_VST3_DIR", str(tmp_path / "vst3"))
    target = tap.install(_bundle(tmp_path / "a", "tap"))
    assert target == tmp_path / "vst3" / "FLLinkTap.vst3" and tap.update_core() is None
