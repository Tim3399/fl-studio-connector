"""FLLink Tap's source and FLLink's reader name the same files, and a take of the BUILT plug-in can be read. The other
tests write their takes themselves, so they stayed green while the plug-in wrote ".indexFile" instead of ".idx".

The second test needs the plug-in and its test host: FLLINK_TAP_BUILD=<CMake build folder>, as CI does after the build."""
import os
import re
import subprocess
from pathlib import Path

import numpy as np
import pytest

from fllink import tap

HOME = Path.home()                                 # before conftest's temporary one: the plug-in asks the system
BUILD = os.environ.get("FLLINK_TAP_BUILD")


def test_the_plugin_writes_the_files_fllink_reads():
    source = (tap.ROOT / "plugin" / "source" / "fllinktap.cpp").read_text(encoding="utf-8")
    written = set(re.findall(r'openPart \("([^"]+)"\)', source)) | set(re.findall(r'json \+= "([^"]+)"', source))
    assert written == set(tap.PARTS)


@pytest.mark.skipif(not BUILD, reason="FLLINK_TAP_BUILD is not set: no built plug-in")
def test_a_take_of_the_built_plugin(monkeypatch):
    build, take = Path(BUILD).resolve(), 9871
    host = next(f for f in (build / "host").glob("FLLinkTapHost*") if f.suffix in ("", ".exe"))
    bundle = next(build.rglob("FLLinkTap.vst3"))
    base = HOME / "FLLink" / "tap" / f"take{take}-track0"
    tap.remove_take(base)
    done = subprocess.run([str(host), str(bundle), str(take)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert all(base.with_suffix(ext).is_file() for ext in tap.PARTS)
    x = tap.PluginTap._read(base, .6, start_beat=0)            # 0.2 s of the song, checked up to 0.1 s
    assert x.shape == (20 * 480, 2)                            # without the two blocks before Play
    assert np.allclose(x, [.5, -.25]) and not list(base.parent.glob(base.name + ".*"))
