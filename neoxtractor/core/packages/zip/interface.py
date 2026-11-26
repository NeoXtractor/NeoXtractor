"""ZIP container module: standard archives claimed by their local-header magic.

Identity is the four bytes ``PK\\x03\\x04`` (or ``PK\\x05\\x06`` for an empty
archive); the entry table is read from the end-of-central-directory record at
the file tail, so no scanning of local headers happens at load.  Entries are
addressed by central-directory order (key == position).  Stored (method 0) and
deflate (method 8) payloads decode; anything else (bzip2, zstd, AES) is an
unknown algorithm and raises at ``get_res``.  Zip64 and self-extracting
prefixes are out of scope for this build.
"""

from __future__ import annotations

import io
import struct
import zlib
from typing import Any

from neoxtractor.core.packages.base import (
    Archive,
    Capability,
    Claim,
    EntryInfo,
    NameSource,
    PackageFile,
    ReadOptions,
    RefKind,
    Status,
    Unit,
)
from neoxtractor.core.packages.errors import (
    NoSuchEntry,
    PayloadDecodeError,
    UnsupportedRef,
)

FORMAT = "zip"
PRIORITY = 100
OPTIONS_TYPE = ReadOptions

_MAGIC_LOCAL = b"PK\x03\x04"
_MAGIC_EMPTY = b"PK\x05\x06"
_EOCD_SIG = b"PK\x05\x06"
_EOCD_MIN = 22

_SUPPORTED_KINDS = (RefKind.INDEX, RefKind.NAME)

# Central-directory field offsets.
_CD_NAME = 46


class ZIPArchive(Archive):
    """A loaded ZIP session: central directory in RAM, payload sliced on demand."""

    def __init__(self, source: PackageFile, options: ReadOptions) -> None:
        self.format = FORMAT
        self.path = source.path
        self.members: tuple[str, ...] = (source.path,)

        self._source = source
        self._closed = False
        self._entries: list[EntryInfo] = []
        self._by_name: dict[str, int] = {}
        # (local-header offset, compress method, stored size, data offset)
        self._data: list[tuple[int, int, int, int]] = []
        self.count = 0
        self.capabilities = frozenset({Capability.DATA, Capability.NAMES_PLAINTEXT})

    # --- loading -----------------------------------------------------------

    def load_index(self) -> None:
        size = self._source.size()
        tail_len = min(size, _EOCD_MIN + 0xFFFF)
        with self._source.open() as handle:
            handle.seek(size - tail_len)
            tail = handle.read(tail_len)
            at = tail.rfind(_EOCD_SIG)
            if at < 0 or size - tail_len + at + _EOCD_MIN > size:
                raise PayloadDecodeError(FORMAT, self.path, "corrupt",
                                         "no end-of-central-directory record")
            # EOCD: +8/+10 entry counts (use the total), +12 dir size, +16 dir offset
            count = struct.unpack_from("<H", tail, at + 10)[0]
            dir_size, dir_off = struct.unpack_from("<II", tail, at + 12)
            if dir_off + dir_size > size:
                raise PayloadDecodeError(FORMAT, self.path, "corrupt",
                                         "central directory out of bounds")
            handle.seek(dir_off)
            blob = handle.read(dir_size)

        pos = 0
        for index in range(count):
            if blob[pos:pos + 4] != b"PK\x01\x02":
                raise PayloadDecodeError(FORMAT, self.path, "corrupt",
                                         f"central entry {index} has no header")
            (method, _time, _date, _crc, csize, usize, nlen, elen,
             clen) = struct.unpack_from("<HHHIIIHHH", blob, pos + 10)
            flags = struct.unpack_from("<H", blob, pos + 8)[0]
            local = struct.unpack_from("<I", blob, pos + 42)[0]
            raw = blob[pos + _CD_NAME: pos + _CD_NAME + nlen]
            name = raw.decode("utf-8" if flags & 0x800 else "cp437", "replace")
            # A trailing slash marks a directory entry: it carries no bytes,
            # and the tree groups by path prefix, so it never becomes a row.
            if not name.endswith(("/", "\\")):
                self._add(name, local, method, csize, usize)
            pos += _CD_NAME + nlen + elen + clen

    def _add(self, name: str, local: int, method: int,
             csize: int, usize: int) -> None:
        key = len(self._entries)
        self._data.append((local, method, csize, 0))
        self._by_name.setdefault(name, key)
        self._entries.append(
            EntryInfo(
                key=key,
                name=name,
                name_source=NameSource.NXFN,
                signature=None,
                content_hash=None,
                ext_hint=_ext(name),
                stored_size=csize,
                decoded_size=usize,
                container=self.path,
                status=Status.OK,
                extra={"method": method},
            )
        )
        self.count = len(self._entries)

    # --- archive protocol ---------------------------------------------------

    def entries(self, *, include_deleted: bool = False) -> Any:
        del include_deleted
        return iter(self._entries)

    def _resolve_key(self, ref: int | str | bytes, kind: RefKind) -> int:
        if kind is RefKind.INDEX:
            if isinstance(ref, int) and 0 <= ref < len(self._entries):
                return ref
            raise NoSuchEntry(ref, kind)
        if kind is RefKind.NAME:
            key = self._by_name.get(str(ref))
            if key is None:
                raise NoSuchEntry(ref, kind)
            return key
        raise UnsupportedRef(FORMAT, kind, list(_SUPPORTED_KINDS))

    def get_res(
        self,
        ref: int | str | bytes,
        kind: RefKind = RefKind.INDEX,
        *,
        decoded: bool = True,
    ) -> io.BytesIO:
        if self._closed:
            raise ValueError("get_res on a closed archive")
        key = self._resolve_key(ref, kind)
        local, method, csize, _ = self._data[key]
        with self._source.open() as handle:
            handle.seek(local)
            head = handle.read(30)
            if head[:4] not in (_MAGIC_LOCAL, _MAGIC_EMPTY):
                raise PayloadDecodeError(FORMAT, self.path, "corrupt",
                                         f"entry {key} local header missing")
            nlen, elen = struct.unpack_from("<HH", head, 26)
            handle.seek(local + 30 + nlen + elen)
            raw = handle.read(csize)

        if not decoded:
            return io.BytesIO(raw)
        if method == 0:
            return io.BytesIO(raw)
        if method == 8:
            try:
                return io.BytesIO(zlib.decompressobj(-15).decompress(raw))
            except zlib.error as exc:
                raise PayloadDecodeError(FORMAT, self.path, "corrupt",
                                         f"deflate failed for entry {key}: {exc}",
                                         entry=key) from exc
        raise PayloadDecodeError(FORMAT, self.path, "unknown-algorithm",
                                 f"compression method {method} is not supported",
                                 entry=key)

    def close(self) -> None:
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed

    def __enter__(self) -> "ZIPArchive":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _ext(name: str) -> str | None:
    base = name.rsplit("/", 1)[-1]
    if "." not in base or base.startswith("."):
        return None
    return base.rsplit(".", 1)[1].lower() or None


def matches(
    file: PackageFile, want_ask: "tuple[str, Any] | None" = None
) -> Claim | None:
    """Claim a standard ZIP archive by its local-header magic."""
    if file.read_head(4) not in (_MAGIC_LOCAL, _MAGIC_EMPTY):
        return None
    return Claim(
        format=FORMAT,
        entry=file.path,
        role=None,
        key=None,
        companions=(),
        parents=(),
        wants=(),
    )


def load(unit: Unit, options: ReadOptions) -> ZIPArchive:
    archive = ZIPArchive(unit.root.consumed[0], options)
    archive.load_index()
    return archive
