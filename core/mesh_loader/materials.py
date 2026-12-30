"""Resolve optional NeoX material metadata without opening paths from game data."""

from pathlib import Path
from xml.etree import ElementTree as ET

from core.formats.bxml import BXML_MAGIC, parse_bxml_bytes
from core.logger import get_logger
from core.mesh_loader.types import Mesh


def _section(data: bytes, tag: str):
    if not data:
        return None
    try:
        root = ET.fromstring(parse_bxml_bytes(data) if data.startswith(BXML_MAGIC) else data)
        return root if root.tag == tag else root.find(tag)
    except Exception as exc:
        # A malformed optional companion must not block geometry export.
        get_logger().warning("Ignoring invalid %s metadata: %s", tag, exc)
        return None


def bind_materials(mesh: Mesh, gim: bytes = b"", mtg: bytes = b"") -> None:
    """Use SubN/MtlIdx for shared materials. Never infer sharing from MTG count."""
    count = len(mesh.submeshes)
    if not count or not (gim or mtg):
        return
    slots = list(range(count))
    group = _section(gim, "SubMesh")
    if group is not None and len(group) == count:
        try:
            indices = [int(group.find(f"Sub{i}").attrib["MtlIdx"]) for i in range(count)]
            if all(0 <= i < 65536 for i in indices):
                slots = indices
        except (AttributeError, KeyError, ValueError):
            pass

    used = sorted(set(slots))
    compact = {slot: i for i, slot in enumerate(used)}
    mesh.material_indices = [compact[s] for s in slots]
    mesh.material_names = []
    table = _section(mtg, "MaterialGroup")
    if table is None:
        return
    names = []
    for slot in used:
        node = table.find(f"Material_{slot}")
        if node is None:
            return
        stem = Path(node.get("Path", "").replace("\\", "/")).stem
        name = "".join(c if c.isalnum() or c in "._-" else "_" for c in stem)
        if not name:
            return
        names.append(f"Mat{slot}_{name}")
    mesh.material_names = names


def bind_file_materials(mesh: Mesh, path: Path) -> None:
    def sibling(suffix):
        try:
            return path.with_suffix(suffix).read_bytes()
        except OSError:
            return b""

    bind_materials(mesh, sibling(".gim"), sibling(".mtg"))


def bind_archive_materials(mesh: Mesh, entry, archive, cache: dict) -> None:
    """Look up exact sibling paths in the current archive's loaded entries."""
    if archive is None or not mesh.submeshes:
        return
    filename = entry.name.replace("\\", "/").casefold()
    if not filename.endswith(".mesh"):
        return
    if "files" not in cache:
        files = {}
        for item in list(archive.entries.values()):
            key = item.name.replace("\\", "/").casefold()
            if key.endswith((".gim", ".mtg", ".mesh")):
                files[key] = item
        cache["files"] = files
    files = cache["files"]
    if files.get(filename) is not entry:
        return
    gim = files.get(filename[:-5] + ".gim")
    mtg = files.get(filename[:-5] + ".mtg")
    if gim or mtg:
        bind_materials(mesh, gim.data if gim else b"", mtg.data if mtg else b"")
