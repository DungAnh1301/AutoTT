# -*- coding: utf-8 -*-
"""
Core Zero-Lag GUI Infrastructure for Tool Up Xào:
1. LogBatchBuffer: Coalesces high-frequency log lines from worker threads into 100ms batched UI flushes (0 Event-Loop starvation).
2. SignalCoalescer: Coalesces rapid repeated triggers into a single frame-paced callback.
3. VirtualizedTableView: Pure C++ QTableView configured for 60-120 FPS viewport-only QPainter rendering,
   with thin read-only helpers (.rowCount(), .item(), .horizontalHeaderItem()) for 100% backward compatibility.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Callable, Optional

from PySide6.QtCore import QModelIndex, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QAbstractItemView, QPlainTextEdit, QTableView


class LogBatchBuffer(QObject):
    """
    Thread-safe log coalescer that collects log lines from any thread and flushes them
    to a QPlainTextEdit in a single block at most once every `interval_ms` (default 90ms).
    Prevents Signal storms from freezing the Qt GUI thread during heavy multi-worker runs.
    """

    _wake_sig = Signal()

    def __init__(
        self,
        target_editor: QPlainTextEdit,
        interval_ms: int = 90,
        max_batch_lines: int = 120,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent or target_editor)
        self._editor = target_editor
        self._lock = threading.Lock()
        self._queue: deque[str] = deque()
        self._max_batch_lines = max(20, int(max_batch_lines))
        self._wake_pending = False

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(16, int(interval_ms)))
        self._timer.timeout.connect(self.flush_now)
        self._wake_sig.connect(self._schedule_timer_on_gui_thread, Qt.QueuedConnection)

    def _schedule_timer_on_gui_thread(self):
        if not self._timer.isActive():
            self._timer.start()

    def push(self, line: str):
        if line is None:
            return
        need_wake = False
        with self._lock:
            self._queue.append(str(line))
            if not self._wake_pending:
                self._wake_pending = True
                need_wake = True
        if need_wake:
            self._wake_sig.emit()

    def clear(self):
        with self._lock:
            self._queue.clear()
            self._wake_pending = False
        if self._timer.isActive():
            self._timer.stop()
        if self._editor is not None:
            self._editor.clear()

    def flush_now(self):
        with self._lock:
            if not self._queue:
                self._wake_pending = False
                return
            chunk = []
            while self._queue and len(chunk) < self._max_batch_lines:
                chunk.append(self._queue.popleft())
            still_more = bool(self._queue)
            if not still_more:
                self._wake_pending = False

        if chunk and self._editor is not None:
            sb = self._editor.verticalScrollBar()
            at_bottom = (sb is None) or (sb.value() >= sb.maximum() - 12)
            block_txt = "\n".join(chunk)
            self._editor.setUpdatesEnabled(False)
            try:
                self._editor.appendPlainText(block_txt)
                if at_bottom:
                    self._editor.moveCursor(QTextCursor.End)
            finally:
                self._editor.setUpdatesEnabled(True)

        if still_more and not self._timer.isActive():
            self._timer.start()


class SignalCoalescer(QObject):
    """Coalesces rapid UI refresh requests into a single execution after `interval_ms`."""

    _wake_sig = Signal()

    def __init__(self, callback: Callable[[], Any], interval_ms: int = 80, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._cb = callback
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(16, int(interval_ms)))
        self._timer.timeout.connect(self._run)
        self._wake_sig.connect(self._arm, Qt.QueuedConnection)

    def _arm(self):
        if not self._timer.isActive():
            self._timer.start()

    def trigger(self):
        self._wake_sig.emit()

    def _run(self):
        self._cb()


class _ModelCellProxy:
    """Lightweight read-only cell proxy exposing .text() and .data() from a QModelIndex."""

    __slots__ = ("_index",)

    def __init__(self, index: QModelIndex):
        self._index = index

    def text(self) -> str:
        val = self._index.data(Qt.DisplayRole)
        return "" if val is None else str(val)

    def data(self, role: int = Qt.UserRole) -> Any:
        return self._index.data(role)

    def toolTip(self) -> str:
        val = self._index.data(Qt.ToolTipRole)
        return "" if val is None else str(val)


class _HeaderItemProxy:
    __slots__ = ("_text",)

    def __init__(self, text: str):
        self._text = text

    def text(self) -> str:
        return self._text


class VirtualizedTableView(QTableView):
    """
    60-120 FPS QTableView with 0 cell widgets:
    - Smooth pixel scrolling, hover tracking for custom QPainter delegates, fixed row height optimization.
    - Exposes .rowCount(), .columnCount(), .item(row, col), .horizontalHeaderItem(col) so existing callers/tests work seamlessly.
    """

    def __init__(self, default_row_height: int = 44, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover, True)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(default_row_height)
        self.verticalHeader().setMinimumSectionSize(default_row_height)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setAlternatingRowColors(True)
        self.setShowGrid(True)
        self.setWordWrap(False)

    def rowCount(self) -> int:
        m = self.model()
        return m.rowCount() if m is not None else 0

    def columnCount(self) -> int:
        m = self.model()
        return m.columnCount() if m is not None else 0

    def item(self, row: int, col: int) -> Optional[_ModelCellProxy]:
        m = self.model()
        if m is None or row < 0 or col < 0 or row >= m.rowCount() or col >= m.columnCount():
            return None
        idx = m.index(row, col)
        if not idx.isValid():
            return None
        return _ModelCellProxy(idx)

    def horizontalHeaderItem(self, col: int) -> Optional[_HeaderItemProxy]:
        m = self.model()
        if m is None or col < 0 or col >= m.columnCount():
            return None
        raw = m.headerData(col, Qt.Horizontal, Qt.DisplayRole)
        clean = str(raw or "").replace(" ▼", "").replace(" ▲", "").strip()
        return _HeaderItemProxy(clean)
