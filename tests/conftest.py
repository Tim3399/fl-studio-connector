"""Every test runs with a temporary home: nothing may touch the real ~/FLLink (workspaces.json, tap status, logs)."""
import pytest


@pytest.fixture(autouse=True)
def _private_home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("FLLINK_SESSION", str(home / "FLLink"))
    monkeypatch.delenv("FLLINK_MAILBOX", raising=False)
    monkeypatch.delenv("FLLINK_PROJECT", raising=False)
    yield home
