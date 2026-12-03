"""Tree model over one archive's entries: flat or directory-grouped.

One :class:`ArchiveListModel` (a ``QAbstractItemModel``) drives a single
``QTreeView``.  Two view modes share the same node table: flat (every entry a
direct child of the root) and directory (entries grouped under synthetic
directory nodes split on the ``/`` in their display path).  Switching mode
rebuilds the table through a model reset; the entry content never changes
structurally after load, so there are no dynamic row insert/remove paths.

Node identity is ``(archive, key)``.  The tree lives in Python ``_Node``
objects reached through each index's ``internalPointer``; consumers read
identity through the public helpers (``entry_ref`` / ``is_dir`` /
``display_name`` / ``descendant_keys``) instead of the pointers, so a nested
archive can later carry its own archive reference per node with no change to
callers.

A directory node has no bytes of its own: ``entry_ref`` returns ``None`` for
it.  A synthetic "Unnamed" directory groups the nameless entries
(``NameSource.NONE``); it is flagged ``synthetic`` so a real entry directory
named ``Unnamed`` stays a distinct, sibling node instead of merging.

Width tracking feeds the view's no-ellipsis column: ``content_width()`` is
the widest node's text plus its tree indentation (a horizontal scrollbar
takes the overflow; text is never truncated).  A probe arrival can lengthen
a nameless entry's display (it gains a ``.ext`` suffix), so
``refresh_entry`` re-measures that node and keeps the maximum exact,
emitting ``max_width_changed`` whenever the budget moves.
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6 import QtCore, QtGui, QtWidgets

from neoxtractor.core.packages.base import Archive, Status
from neoxtractor.gui.models.archive_source import ArchiveSource

STATUS_COLORS: dict[Status, QtGui.QColor] = {
    Status.ENCRYPTED: QtGui.QColor("goldenrod"),
    Status.UNRECOGNIZED: QtGui.QColor("goldenrod"),
    Status.MISSING: QtGui.QColor("indianred"),
    Status.CORRUPTED: QtGui.QColor("goldenrod"),
}

# Foreground wash for directory rows so structural nodes read as containers.
_DIR_FOREGROUND = QtGui.QColor("gray")

# Background tint for the synthetic Unnamed group: a light yellow that
# marks the machine-named bucket against real directories.
_SYNTHETIC_BACKGROUND = QtGui.QColor("#ffff88")

UNNAMED_DIR_LABEL = "Unnamed"


class _Node:
    """One row in the tree: a directory grouping or an archive entry."""

    __slots__ = (
        "parent", "children", "row", "depth", "order",
        "is_dir", "key", "name", "synthetic", "text_width",
    )

    def __init__(self, parent: "_Node | None", depth: int) -> None:
        self.parent = parent
        self.children: list[_Node] = []
        self.row = len(self.parent.children) if self.parent is not None else 0
        self.depth = depth
        self.order = -1          # DFS ordinal, assigned by _assign_orders
        self.is_dir = False
        self.key: int = -1       # entry nodes: archive key
        self.name: str = ""      # dir nodes: the segment label
        self.synthetic = False   # the Unnamed group (never merges with a real dir)
        self.text_width = 0

    def add(self, child: "_Node") -> "_Node":
        child.row = len(self.children)
        self.children.append(child)
        return child


class ArchiveListModel(QtCore.QAbstractItemModel):
    """A tree of one archive's entries, flat or grouped by name path."""

    max_width_changed = QtCore.Signal()

    def __init__(
        self, source: ArchiveSource, parent: QtCore.QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._source = source
        self._grouped = False
        self._indentation = 20

        icons_from = parent if isinstance(parent, QtWidgets.QWidget) else None
        style = icons_from.style() if icons_from is not None else None
        self._file_icon = (
            style.standardIcon(QtWidgets.QStyle.StandardPixmap.SP_FileIcon)
            if style is not None
            else QtGui.QIcon()
        )
        self._dir_icon = (
            style.standardIcon(QtWidgets.QStyle.StandardPixmap.SP_DirIcon)
            if style is not None
            else QtGui.QIcon()
        )
        self._warn_icon = (
            style.standardIcon(
                QtWidgets.QStyle.StandardPixmap.SP_MessageBoxWarning
            )
            if style is not None
            else QtGui.QIcon()
        )
        self._error_icon = (
            style.standardIcon(
                QtWidgets.QStyle.StandardPixmap.SP_MessageBoxCritical
            )
            if style is not None
            else QtGui.QIcon()
        )

        self._view = (
            parent
            if isinstance(parent, QtWidgets.QAbstractItemView)
            else None
        )
        self._measure = QtWidgets.QStyledItemDelegate()

        # The node table: a root sentinel, a live set for pointer lifetime,
        # and key -> entry node for O(1) probe refresh.
        self._root = _Node(None, -1)
        self._nodes: list[_Node] = []
        self._by_key: dict[int, _Node] = {}
        self._max_width = 0
        self._max_nodes: set[int] = set()  # orders holding the maximum

        self._rebuild()

    # --- construction -------------------------------------------------------

    def _rebuild(self) -> None:
        """Rebuild the whole node table for the current mode, then reset."""
        self.beginResetModel()
        self._root = _Node(None, -1)
        self._nodes = []
        self._by_key = {}
        if self._grouped:
            self._build_grouped()
        else:
            self._build_flat()
        self._assign_orders(self._root, [0])
        self.endResetModel()
        self._measure_all()
        # The budget changed with the mode (grouped rows show leaf names
        # only): the view must re-apply the column width after the reset.
        self.max_width_changed.emit()

    def _build_flat(self) -> None:
        for key in range(len(self._source)):
            node = _entry_child(self._root, key)
            self._root.add(node)
            self._register(node)

    def _build_grouped(self) -> None:
        # path tuple -> directory node, so entries sharing a prefix nest once.
        dirs: dict[tuple[str, ...], _Node] = {}
        unnamed_children: list[_Node] = []
        for key in range(len(self._source)):
            info = self._source.entry_at(key)
            if info.name is None:
                # Nameless entries collect under one synthetic group, added
                # after every named row so it sits last in the view.
                unnamed_children.append(_entry_child(_Node(None, 0), key))
                continue

            segments = _split_path(self._source.display_name(key))
            parent = self._root
            prefix: tuple[str, ...] = ()
            for seg in segments[:-1]:
                prefix = prefix + (seg,)
                node = dirs.get(prefix)
                if node is None:
                    node = _Node(parent, parent.depth + 1)
                    node.is_dir = True
                    node.name = seg
                    parent.add(node)
                    self._register(node)
                    dirs[prefix] = node
                parent = node
            parent.add(_entry_child(parent, key))
            self._register(parent.children[-1])

        if unnamed_children:
            group = _Node(self._root, 0)
            group.is_dir = True
            group.synthetic = True
            group.name = UNNAMED_DIR_LABEL
            self._root.add(group)
            self._register(group)
            for child in unnamed_children:
                child.parent = group
                child.depth = group.depth + 1
                group.add(child)
                self._register(child)

    def _register(self, node: _Node) -> None:
        self._nodes.append(node)
        if not node.is_dir:
            self._by_key[node.key] = node

    # --- mode ----------------------------------------------------------------

    def set_grouped(self, grouped: bool) -> None:
        """Switch between flat and directory-grouped display."""
        if grouped == self._grouped:
            return
        self._grouped = grouped
        self._rebuild()

    def set_indentation(self, pixels: int) -> None:
        """Record the view's tree indentation and re-measure the budget."""
        if pixels == self._indentation:
            return
        self._indentation = pixels
        before = self._max_width
        self._measure_all()
        if self._max_width != before:
            self.max_width_changed.emit()

    # --- node helpers (public identity contract) ----------------------------

    def _node(self, index: QtCore.QModelIndex | QtCore.QPersistentModelIndex):
        if not index.isValid():
            return None
        node = index.internalPointer()
        return node if isinstance(node, _Node) else None

    def is_dir(self, index: QtCore.QModelIndex) -> bool:
        node = self._node(index)
        return bool(node and node.is_dir)

    def entry_ref(
        self, index: QtCore.QModelIndex
    ) -> tuple[Archive, int] | None:
        """``(archive, key)`` for an entry node, ``None`` for a directory."""
        node = self._node(index)
        if node is None or node.is_dir:
            return None
        return (self._source.archive, node.key)

    def display_name(self, index: QtCore.QModelIndex) -> str:
        node = self._node(index)
        if node is None:
            return ""
        if node.is_dir:
            return node.name
        full = self._source.display_name(node.key)
        return _leaf(full) if self._grouped else full

    def descendant_keys(self, index: QtCore.QModelIndex) -> list[int]:
        """Every entry key under a node (its own key if it is an entry)."""
        node = self._node(index)
        if node is None:
            return []
        keys: list[int] = []
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur.is_dir:
                stack.extend(cur.children)
            else:
                keys.append(cur.key)
        return sorted(keys)

    def index_for_key(self, key: int) -> QtCore.QModelIndex:
        """The live index of one entry node (invalid if the key is unknown)."""
        node = self._by_key.get(key)
        if node is None:
            return QtCore.QModelIndex()
        return self.createIndex(node.row, 0, node)

    def order_of_key(self, key: int) -> int:
        """The DFS ordinal of an entry (its top-to-bottom visual rank)."""
        node = self._by_key.get(key)
        return node.order if node is not None else -1

    def order_of_index(self, index: QtCore.QModelIndex) -> int:
        node = self._node(index)
        return node.order if node is not None else -1

    # --- QAbstractItemModel -------------------------------------------------

    def index(
        self,
        row: int,
        column: int,
        parent: QtCore.QModelIndex | QtCore.QPersistentModelIndex = QtCore.QModelIndex(),
    ) -> QtCore.QModelIndex:
        if column != 0:
            return QtCore.QModelIndex()
        pnode = self._node(parent) if parent.isValid() else self._root
        if pnode is None or not (0 <= row < len(pnode.children)):
            return QtCore.QModelIndex()
        return self.createIndex(row, column, pnode.children[row])

    # The base declares parent() doubly overloaded (no-arg -> QObject | None,
    # indexed -> QModelIndex); Python cannot restate both arms.
    def parent(  # type: ignore[override]
        self, index: QtCore.QModelIndex | QtCore.QPersistentModelIndex
    ) -> QtCore.QModelIndex:
        node = self._node(index)
        pnode = node.parent if node is not None else None
        if pnode is None or pnode is self._root:
            return QtCore.QModelIndex()
        return self.createIndex(pnode.row, 0, pnode)

    def rowCount(
        self,
        parent: QtCore.QModelIndex
        | QtCore.QPersistentModelIndex = QtCore.QModelIndex(),
    ) -> int:
        if not parent.isValid():
            return len(self._root.children)
        node = self._node(parent)
        return len(node.children) if node is not None else 0

    def columnCount(
            self, parent: QtCore.QModelIndex
            | QtCore.QPersistentModelIndex = QtCore.QModelIndex()) -> int:
        del parent
        return 1

    def data(
        self,
        index: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
        role: int = QtCore.Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        node = self._node(index)
        if node is None:
            return None
        match role:
            case QtCore.Qt.ItemDataRole.DisplayRole:
                if node.is_dir:
                    return node.name
                full = self._source.display_name(node.key)
                return _leaf(full) if self._grouped else full
            case QtCore.Qt.ItemDataRole.DecorationRole:
                return self._dir_icon if node.is_dir else self._icon_for(node)
            case QtCore.Qt.ItemDataRole.ForegroundRole:
                if node.is_dir:
                    return QtGui.QBrush(_DIR_FOREGROUND)
                color = STATUS_COLORS.get(self._source.entry_at(node.key).status)
                if color is None and self._source.is_unreadable(node.key):
                    color = STATUS_COLORS[Status.ENCRYPTED]
                return QtGui.QBrush(color) if color is not None else None
            case QtCore.Qt.ItemDataRole.BackgroundRole:
                # Grouped mode only: the machine-named bucket reads as one
                # tinted region (the synthetic group and its nameless rows).
                if not self._grouped:
                    return None
                if node.synthetic:
                    return QtGui.QBrush(_SYNTHETIC_BACKGROUND)
                if not node.is_dir and self._source.entry_at(node.key).name is None:
                    return QtGui.QBrush(_SYNTHETIC_BACKGROUND)
                return None
        return None

    def _icon_for(self, node: _Node) -> QtGui.QIcon:
        info = self._source.entry_at(node.key)
        if info.status is Status.MISSING:
            return self._error_icon
        if (
            info.status
            in (Status.ENCRYPTED, Status.CORRUPTED, Status.UNRECOGNIZED)
            or self._source.is_unreadable(node.key)
        ):
            return self._warn_icon
        return self._file_icon

    # --- visibility walk (filtering) ----------------------------------------

    def visibility_map(
        self, entry_visible: Callable[[int], bool]
    ) -> list[tuple[QtCore.QModelIndex, int, bool, bool]]:
        """Compute every node's visibility for a filter predicate.

        Returns ``(index, order, visible, is_entry)`` in DFS order.  An entry
        is visible when the predicate says so; a directory is visible when any
        descendant entry is, so an all-filtered-away group hides itself.  The
        view applies each ``setRowHidden`` from this list.
        """
        out: list[tuple[QtCore.QModelIndex, int, bool, bool]] = []

        def walk(node: _Node, index: QtCore.QModelIndex) -> bool:
            if node.is_dir:
                any_child = False
                # Reserve the dir's row, fill after children decide it.
                slot = len(out)
                out.append((index, node.order, False, False))
                for i, child in enumerate(node.children):
                    cidx = self.index(i, 0, index)
                    if walk(child, cidx):
                        any_child = True
                out[slot] = (index, node.order, any_child, False)
                return any_child
            visible = entry_visible(node.key)
            out.append((index, node.order, visible, True))
            return visible

        for i, child in enumerate(self._root.children):
            walk(child, self.index(i, 0))
        return out

    # --- probe refresh ------------------------------------------------------

    def refresh_entry(self, key: int) -> None:
        """Signal one entry's data changed (probe arrival) and retrack width."""
        node = self._by_key.get(key)
        if node is None:
            return
        idx = self.createIndex(node.row, 0, node)
        self.dataChanged.emit(idx, idx)
        self._track_width(node)

    # --- width tracking -----------------------------------------------------

    def content_width(self) -> int:
        """The column width that shows every node without truncation."""
        return self._max_width

    def _option(self) -> QtWidgets.QStyleOptionViewItem:
        option = QtWidgets.QStyleOptionViewItem()
        if self._view is not None:
            self._view.initViewItemOption(option)
        option.rect = QtCore.QRect(0, 0, 100, option.fontMetrics.height())
        return option

    def _measure_node(self, node: _Node, option) -> int:
        idx = self.createIndex(node.row, 0, node)
        base = self._measure.sizeHint(option, idx).width()
        # QTreeView indents each row by indentation * (depth + 1); the
        # delegate hint omits it, so add it to the per-node budget.
        return base + self._indentation * (node.depth + 1)

    def _measure_all(self) -> None:
        option = self._option()
        for node in self._nodes:
            node.text_width = self._measure_node(node, option)
        self._recompute_max()

    def _recompute_max(self) -> None:
        if not self._nodes:
            self._max_width = 0
            self._max_nodes = set()
            return
        self._max_width = max(n.text_width for n in self._nodes)
        self._max_nodes = {n.order for n in self._nodes if n.text_width == self._max_width}

    def remeasure_all(self) -> None:
        """Recompute every node width (a view font change)."""
        before = self._max_width
        self._measure_all()
        if self._max_width != before:
            self.max_width_changed.emit()

    def _track_width(self, node: _Node) -> None:
        width = self._measure_node(node, self._option())
        old = node.text_width
        if width == old:
            return
        node.text_width = width
        if width > self._max_width:
            self._max_width = width
            self._max_nodes = {node.order}
            self.max_width_changed.emit()
        elif width == self._max_width:
            self._max_nodes.add(node.order)
        elif node.order in self._max_nodes:
            self._max_nodes.discard(node.order)
            if not self._max_nodes:
                self._recompute_max()
                self.max_width_changed.emit()

    # --- ordering -----------------------------------------------------------

    def _assign_orders(self, node: _Node, counter: list[int]) -> None:
        for child in node.children:
            child.order = counter[0]
            counter[0] += 1
            if child.is_dir:
                self._assign_orders(child, counter)


def _entry_child(parent: _Node, key: int) -> _Node:
    node = _Node(parent, parent.depth + 1)
    node.key = key
    node.is_dir = False
    return node


def _split_path(name: str) -> list[str]:
    """Split a display path into segments on both separators."""
    return [seg for seg in name.replace("\\", "/").split("/") if seg != ""]


def _leaf(name: str) -> str:
    """The last path segment (a grouped-mode entry shows its leaf only)."""
    return name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
