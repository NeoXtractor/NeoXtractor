"""Shared container for the bundled binary indexes.

Both the path index and the Wwise event index use the same outer header:

    [0:8]    magic  b"NXZ1\\0\\0\\0\\0"
    [8:16]   u64 LE build time (unix seconds)
    [16:24]  u64 LE uncompressed size
    [24:]    ZSTD frame

The decompressed payload keeps its own internal layout (``NXTR`` path table or
the Wwise hash/name pool).
"""
import struct
import time

MAGIC = b"NXZ1\0\0\0\0"
HDR_FMT = "<8sQQ"
HDR_LEN = struct.calcsize(HDR_FMT)


def compress(raw: bytes, build_time: int | None = None, level: int = 19) -> bytes:
    """Wrap ``raw`` in the shared container, falling back to raw when zstd is missing."""
    try:
        import zstandard
    except ImportError:  # pragma: no cover
        return raw
    stamp = int(time.time()) if build_time is None else int(build_time)
    head = struct.pack(HDR_FMT, MAGIC, stamp, len(raw))
    return head + zstandard.ZstdCompressor(level=level).compress(raw)


def decompress(data: bytes) -> tuple[bytes, int]:
    """Return ``(raw, build_time)`` for a container payload."""
    import zstandard

    magic, build_time, raw_size = struct.unpack_from(HDR_FMT, data, 0)
    if magic != MAGIC:
        raise ValueError("Not an index container")
    raw = zstandard.ZstdDecompressor().decompress(
        data[HDR_LEN:], max_output_size=raw_size
    )
    if len(raw) != raw_size:
        raise ValueError("Truncated index container")
    return raw, build_time


def is_container(data: bytes) -> bool:
    return data[:8] == MAGIC
