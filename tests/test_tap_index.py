"""The block index of a take: both names, and only an index that fits the audio."""
import json

import numpy as np
import pytest

from fllink import tap

RATE = 48000


def _files(base, index, frames=4800, ppq=None):
    """A finished take with an index per suffix: {".idx": [(time, frames, flags)]} or raw bytes."""
    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix(".f32").write_bytes(np.full((frames, 2), .25, "<f4").tobytes())
    for ext, rows in index.items():
        base.with_suffix(ext).write_bytes(rows if isinstance(rows, bytes) else np.array(rows, dtype=tap.INDEX).tobytes())
    if ppq is not None:
        np.array(ppq, "<f8").tofile(base.with_suffix(".ppq"))
    base.with_suffix(".json").write_text(json.dumps({"rate": RATE, "done": True, "overflow": False}))


WHOLE = [(0, 4800, 1)]


@pytest.mark.parametrize("index", [{".idx": WHOLE}, {".indexFile": WHOLE}, {".idx": WHOLE, ".indexFile": WHOLE},
                                   {".idx": [(0, 512, 1)], ".indexFile": WHOLE},          # one is of another take
                                   {".idx": WHOLE, ".indexFile": b"half a record"}])
def test_both_names_of_the_index_are_read(tmp_path, index):
    """Taps built from 4045a5e on wrote ".indexFile": every live recording failed (Windows, 1 Jan 2027)."""
    base = tmp_path / "take1-track0"
    _files(base, index, ppq=[0.0])
    assert tap.PluginTap._read(base, .1).shape == (4800, 2)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("index, ppq, why", [
    ({}, None, "no index file"),
    ({".idx": [(0, 4700, 1)]}, None, "counts 4700 frames, the audio has 4800"),
    ({".idx": WHOLE}, [0.0, 1.0], "has 1 blocks, .ppq has 2"),
    ({".indexFile": b"x" * 15}, None, "damaged"),
    ({".idx": WHOLE, ".indexFile": [(96000, 4800, 1)]}, None, "two different"),
])
def test_an_index_that_does_not_fit_is_refused_and_cleaned_up(tmp_path, index, ppq, why):
    base = tmp_path / "take1-track0"
    _files(base, index, ppq=ppq)
    with pytest.raises(RuntimeError, match=why):
        tap.PluginTap._read(base, .1)
    assert list(tmp_path.iterdir()) == []
