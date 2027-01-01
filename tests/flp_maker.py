"""Small synthetic FL project files for tests: channels, named patterns with notes, and a playlist in FL 2026's
record layout (60-byte clips, 88 bytes in FL 26.1.6)."""
import struct


def _event(key: int, payload: bytes) -> bytes:
    if key < 192:                                              # fixed sizes: 1, 2 or 4 bytes
        return bytes([key]) + payload[: 1 << key // 64]
    n, out = len(payload), bytearray([key])
    while True:
        byte, n = n & 127, n >> 7
        out.append(byte | (128 if n else 0))
        if not n:
            break
    return bytes(out) + payload


def _text(s: str) -> bytes:
    return s.encode("utf-16-le") + b"\0\0"


def clip(start: int, pattern: int, length: int, track: int, source=None, size: int = 60) -> bytes:
    """pattern < 0: a channel clip (audio or automation) of channel -pattern - 1. source: (first, last) moment of its
    audio file in ms, (-1, -1) for an uncut clip; for a pattern clip an int, its cut in ticks."""
    item = 20480 + pattern if pattern >= 0 else -pattern - 1
    head = struct.pack("<IHHIHH", start, 20480, item, length, 500 - track, 0)
    cut = struct.pack("<ff", *source) if isinstance(source, tuple) else struct.pack("<II", source or 0, length)
    return head + b"\x78\x00\x40\x00\x40\x64\x80\x80" + cut + bytes(size - 32)


def note(tick: int, channel: int, length: int, pitch: int, muted: bool = False) -> bytes:
    raw = bytearray(struct.pack("<IHHIH", tick, 0x8000 if muted else 0x4000, channel, length, pitch) + bytes(10))
    raw[21] = 100
    return bytes(raw)


def flp(clips, patterns=None, channels=None, ppq: int = 96, version: str = "26.1.7.5000", markers=(),
        samples=None, tempo: float | None = 120, lanes=None, kinds=None, size: int = 60) -> bytes:
    """clips: (start ticks, pattern, length ticks, track); patterns: {number: (name, [note bytes])};
    channels: {index: name}; markers: (tick, name, None or (numerator, denominator));
    samples: {channel index: path of its audio file}; lanes: {playlist track: switched on? or None for a record that
    is too short to say}; kinds: {channel index: FL's channel type, 5 is automation}; size: bytes per clip record."""
    body = _event(199, version.encode() + b"\0")
    if tempo:
        body += _event(156, struct.pack("<I", round(tempo * 1000)))
    for index, name in (channels or {0: "808", 1: "Voc"}).items():
        body += _event(64, struct.pack("<H", index)) + _event(192, _text(name))
        if index in (kinds or {}):
            body += _event(21, bytes([kinds[index]]))
        if index in (samples or {}):
            body += _event(196, _text(samples[index]))
    for number, (name, notes) in (patterns or {1: ("Verse", []), 2: ("Chorus", [])}).items():
        body += _event(65, struct.pack("<H", number)) + _event(193, _text(name))
        if notes:
            body += _event(224, b"".join(notes))
    body += _event(99, struct.pack("<H", 0))
    for tick, name, sig in markers:                            # sig (3, 4) makes a time signature marker
        body += _event(148, struct.pack("<I", tick + (0x08000000 if sig else 0))) + _event(205, _text(name))
        if sig:
            body += _event(33, bytes([sig[0]])) + _event(34, bytes([sig[1]]))
    body += _event(233, b"".join(clip(*c, size=size) for c in clips))
    for number, on in (lanes or {}).items():
        body += _event(238, struct.pack("<III", number, 0, 0) + (b"" if on is None else bytes([on]) + bytes(53)))
    return b"FLhd" + struct.pack("<IhHH", 6, 0, 0, ppq) + b"FLdt" + struct.pack("<I", len(body)) + body
