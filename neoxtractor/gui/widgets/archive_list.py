"""QTreeView host for one archive's entries (flat or directory-grouped).

It owns an :class:`ArchiveListModel` over an :class:`ArchiveSource` and turns
view interactions into neutral signals keyed by entry: preview / open /
extract carry ``(key, name)`` (extract a list of keys).  Directory nodes are
pure grouping rows -- they never emit preview or open; extraction expands a
selected directory into every entry beneath it, so "select a folder, export
it" keeps each entry's full display path (the structure comes from the names,
not the tree).

Filtering hides rows through the model's visibility walk; the
helpers here give the main window the anchor (top visible row's DFS order)
and the scroll-to-row it needs to keep the viewport in place across a pass.
"""

from __future__ import annotations

from typing import Callable

from PySide6 import QtCore, QtGui, QtWidgets

from neoxtractor.gui.models.archive_list_model import ArchiveListModel
from neoxtractor.gui.models.archive_source import ArchiveSource
from neoxtractor.gui.utils.scrolling import PixelWheelScroller
from neoxtractor.gui.viewers import registry

# One knob for the tree's row metrics: per-level indentation (the branch
# cell occupies one indentation step) and the row height, so each level
# reads as one square step.
_ROW_METRICS_PX = 20


class _RowHeightDelegate(QtWidgets.QStyledItemDelegate):
    """Fix every row at ``_ROW_METRICS_PX`` tall; width stays the style's."""

    def sizeHint(
        self,
        option: QtWidgets.QStyleOptionViewItem,
        index: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
    ) -> QtCore.QSize:
        size = super().sizeHint(option, index)
        size.setHeight(_ROW_METRICS_PX)
        return size


def _open_handler(widget: "ArchiveList", viewer_name: str, keys: list[int]):
    """Bind one viewer name + key set into a no-arg menu callback."""

    def handler() -> None:
        widget._open_with(viewer_name, keys)

    return handler


class ArchiveList(QtWidgets.QTreeView):
    """Archive entries as a tree, with preview / open / extract actions."""

    preview_entry = QtCore.Signal(int, str)  # key, name
    open_entry = QtCore.Signal(int, str)  # key, name
    open_entry_with = QtCore.Signal(int, str, str)  # key, name, viewer
    extract = QtCore.Signal(list, bool)  # keys, decoded
    selection_changed = QtCore.Signal()  # for Export enablement

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._source: ArchiveSource | None = None
        self._wheel = PixelWheelScroller()

        self.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection
        )
        # Uniform row heights: without this, every setRowHidden/dataChanged
        # makes the view re-measure the whole column.
        self.setUniformRowHeights(True)
        # Scroll by pixels, not rows: the scrollbar value is a pixel offset,
        # so wheelEvent's per-notch pixel math maps directly instead of one
        # step jumping a whole row.
        self.setVerticalScrollMode(
            QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.setHorizontalScrollMode(
            QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.setDragEnabled(False)
        self.setAcceptDrops(False)
        self.setRootIsDecorated(True)
        self.setHeaderHidden(True)
        self.setIndentation(_ROW_METRICS_PX)
        self.setItemDelegate(_RowHeightDelegate(self))
        self.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.doubleClicked.connect(self._on_double_clicked)

    # --- click handling -------------------------------------------------------

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        """Click-select without Qt's delayed scroll-to-pressed-row.

        QAbstractItemView arms a ``doubleClickInterval + 100 ms`` timer on
        every press and then calls ``scrollTo(pressedIndex, EnsureVisible)``
        when it fires.  With hidden rows (an active filter), the view's
        logical-vs-visual index bookkeeping disagrees across that path's
        geometry math, so rows that are already fully visible jump a little
        -- in an arbitrary direction, one second after the click.

        The timer is gated by the same ``autoScroll`` flag that drives the
        useful edge auto-scroll during drag selection, so the flag is
        flipped only around the base press handler: the delayed timer never
        starts, while drag-selection scrolling stays enabled.
        """
        self.setAutoScroll(False)
        try:
            super().mousePressEvent(event)
        finally:
            self.setAutoScroll(True)

    # --- scrolling ----------------------------------------------------------

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        """Scroll by pixels on the ScrollPerPixel bars, from either channel."""
        steps = self._wheel.pixel_steps(event)
        if steps is None:
            super().wheelEvent(event)
            return
        self._scroll_pixels(steps[0], steps[1])
        event.accept()

    def _scroll_pixels(self, dx: int, dy: int) -> None:
        """Move the pixel-valued scrollbars by a signed pixel offset."""
        if dx:
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - dx)
        if dy:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() - dy)

    # --- viewport anchors ---------------------------------------------------

    def top_visible_order(self) -> int:
        """The DFS order of the row at the viewport's top edge, or -1.

        Hidden rows are never laid out, so the item under the viewport's
        top-left pixel is the topmost visible row; a row scrolled partly off
        the top still owns that pixel.  Orders don't survive a mode switch (the
        whole tree is rebuilt).
        """
        model = self.model()
        if not isinstance(model, ArchiveListModel):
            return -1
        index = self.indexAt(QtCore.QPoint(0, 0))
        if not index.isValid():
            return -1
        return model.order_of_index(index)

    def scroll_to_index(
        self, index: QtCore.QModelIndex, hint: QtWidgets.QAbstractItemView.ScrollHint
    ) -> None:
        if index.isValid():
            self.scrollTo(index, hint)

    # --- filtering ----------------------------------------------------------

    def apply_visibility(
        self, entry_visible: Callable[[int], bool]
    ) -> list[tuple[QtCore.QModelIndex, int, bool, bool]]:
        """Run the full visibility pass; return the walk's node rows.

        Each row is ``(index, order, visible, is_entry)`` in DFS order, with
        the matching ``setRowHidden`` already applied (directories included:
        a group with no visible descendant hides itself).  Updates are
        coalesced behind one repaint.
        """
        model = self.model()
        if not isinstance(model, ArchiveListModel):
            return []
        rows = model.visibility_map(entry_visible)
        self.setUpdatesEnabled(False)
        try:
            for index, _order, visible, _is_entry in rows:
                self.setRowHidden(index.row(), index.parent(), not visible)
        finally:
            self.setUpdatesEnabled(True)
        return rows

    def update_entry_visibility(
        self, key: int, entry_visible: Callable[[int], bool]
    ) -> bool | None:
        """Re-apply the predicate to one entry and its ancestor chain.

        The incremental path for probe arrivals mid-scan: the entry row and,
        bottom-up, its directories (a group shows when any descendant
        shows).  Returns the entry's new visibility when it changed, else
        ``None`` -- directories move no entry count.
        """
        model = self.model()
        if not isinstance(model, ArchiveListModel):
            return None
        index = model.index_for_key(key)
        if not index.isValid():
            return None
        visible = entry_visible(key)
        changed = self.isRowHidden(index.row(), index.parent()) == visible
        if not changed:
            return None
        self.setRowHidden(index.row(), index.parent(), not visible)
        # Propagate upward until an ancestor's own state stands: above it,
        # nothing can have moved either.
        parent = index.parent()
        while parent.isValid():
            any_child = False
            for row in range(model.rowCount(parent)):
                if not self.isRowHidden(row, parent):
                    any_child = True
                    break
            if self.isRowHidden(parent.row(), parent.parent()) == (not any_child):
                break
            self.setRowHidden(parent.row(), parent.parent(), not any_child)
            parent = parent.parent()
        return visible

    # --- selection ----------------------------------------------------------

    def selected_keys(self) -> list[int]:
        """Entry keys for the selection; a directory contributes its subtree."""
        model = self.model()
        if not isinstance(model, ArchiveListModel):
            return []
        keys: set[int] = set()
        for index in self.selectedIndexes():
            keys.update(model.descendant_keys(index))
        return sorted(keys)

    def export_selection(self) -> tuple[list[int], bool]:
        """The Export request for the selection: ``(keys, single_file)``.

        One selected entry node is a single-file export (save dialog);
        several entries, or any directory node, expand to the full key set
        for a directory export.  An empty selection returns ``([], False)``.
        """
        model = self.model()
        if not isinstance(model, ArchiveListModel):
            return [], False
        indexes = list(self.selectedIndexes())
        if len(indexes) == 1:
            ref = model.entry_ref(indexes[0])
            if ref is not None:
                return [ref[1]], True
        keys: set[int] = set()
        for index in indexes:
            keys.update(model.descendant_keys(index))
        return sorted(keys), False

    # --- binding ------------------------------------------------------------

    def set_source(self, source: ArchiveSource | None) -> None:
        """Show one archive's entries, or clear the view when *source* is None."""
        self._source = source
        if source is None:
            self.setModel(None)
            return
        model = ArchiveListModel(source, self)
        model.max_width_changed.connect(self._relayout_width)
        model.set_indentation(self.indentation())
        self.setModel(model)
        self.header().resizeSection(0, model.content_width())
        # setModel builds the selection model; connect only after it exists.
        selection = self.selectionModel()
        if selection is not None:
            selection.currentChanged.connect(self._on_current_changed)
            selection.selectionChanged.connect(self._on_selection_changed)

    def set_grouped(self, grouped: bool) -> None:
        """Switch the current model between flat and directory grouping.

        Entry keys carry across the reset explicitly (ancestors expanded,
        the first kept current without collapsing the multi-selection);
        with nothing selected the tree resets empty and collapsed.  The
        viewport returns to the top.
        """
        model = self.model()
        if not isinstance(model, ArchiveListModel):
            return
        keys = self.selected_keys()
        model.set_grouped(grouped)
        selection = self.selectionModel()
        if selection is None:
            return
        flags = (
            QtCore.QItemSelectionModel.SelectionFlag.Select
            | QtCore.QItemSelectionModel.SelectionFlag.Rows
        )
        selection.clearSelection()
        if not keys:
            self.setCurrentIndex(QtCore.QModelIndex())
            self.collapseAll()
            self._scroll_to_top()
            return
        for key in keys:
            index = model.index_for_key(key)
            if index.isValid():
                selection.select(index, flags)
                parent = index.parent()
                while parent.isValid():
                    self.expand(parent)
                    parent = parent.parent()
        first = model.index_for_key(keys[0])
        if first.isValid():
            # NoUpdate moves only the current index: the view-level
            # setCurrentIndex would collapse the restored multi-selection.
            selection.setCurrentIndex(
                first, QtCore.QItemSelectionModel.SelectionFlag.NoUpdate
            )
        self._scroll_to_top()

    def _scroll_to_top(self) -> None:
        self.verticalScrollBar().setValue(0)
        self.horizontalScrollBar().setValue(0)

    def _relayout_width(self) -> None:
        """Apply the tracked column width directly."""
        model = self.model()
        if isinstance(model, ArchiveListModel):
            self.header().resizeSection(0, model.content_width())
        self.viewport().update()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        """Re-measure every row width when the view's font changes."""
        if event.type() == QtCore.QEvent.Type.FontChange:
            model = self.model()
            if isinstance(model, ArchiveListModel):
                model.remeasure_all()
        super().changeEvent(event)

    # --- selection handlers -------------------------------------------------

    def _entry_pair(self, index: QtCore.QModelIndex) -> tuple[int, str] | None:
        model = self.model()
        if not isinstance(model, ArchiveListModel):
            return None
        ref = model.entry_ref(index)
        if ref is None:
            return None  # directory node: no bytes, no preview/open
        return ref[1], model.display_name(index)

    def _on_current_changed(
        self, current: QtCore.QModelIndex, previous: QtCore.QModelIndex
    ) -> None:
        del previous
        if self._source is None:
            return
        pair = self._entry_pair(current)
        if pair is not None:
            self.preview_entry.emit(pair[0], pair[1])

    def _on_double_clicked(self, index: QtCore.QModelIndex) -> None:
        pair = self._entry_pair(index)
        if pair is not None:
            self.open_entry.emit(pair[0], pair[1])

    def _on_selection_changed(
        self, selected: QtCore.QItemSelection, deselected: QtCore.QItemSelection
    ) -> None:
        del selected, deselected
        self.selection_changed.emit()

    # --- context menu -------------------------------------------------------

    def _show_context_menu(self, position: QtCore.QPoint) -> None:
        if self._source is None:
            return
        keys = self.selected_keys()
        if not keys:
            return

        menu = QtWidgets.QMenu(self)

        menu.addAction("Extract", lambda: self.extract.emit(keys, True))
        menu.addAction("Extract Raw", lambda: self.extract.emit(keys, False))
        menu.addSeparator()

        for viewer_name in registry.viewer_names():
            info = registry.info_for(viewer_name)
            label = info.display_name if info is not None else viewer_name
            menu.addAction(f"Open in {label}", _open_handler(self, viewer_name, keys))

        menu.exec(self.viewport().mapToGlobal(position))

    def _open_with(self, viewer_name: str, keys: list[int]) -> None:
        assert self._source is not None
        for key in keys:
            self.open_entry_with.emit(key, self._source.display_name(key), viewer_name)
