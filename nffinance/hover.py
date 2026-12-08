"""鼠标停在数字上 2.5 秒后，弹出运算过程和用到的数据（不影响原有的点击、选择、编辑）。"""
from html import escape

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QTimer, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QAbstractItemView, QToolTip

DELAY_MS = 2500
ROLE_KEY = Qt.UserRole + 30       # 表格第 0 列的单元格里存这一行的含义（如 ("cat", "采购")）


class HoverExplain(QObject):
    """provider(row, col) → 文字（表格）；provider() → 文字（标签等）。返回 None / 空 = 不显示。"""

    def __init__(self, widget, provider, parent=None):
        super().__init__(parent or widget)
        self.widget, self.provider = widget, provider
        self.is_table = isinstance(widget, QAbstractItemView)
        self.target = widget.viewport() if self.is_table else widget
        self.target.setMouseTracking(True)
        self.target.installEventFilter(self)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(DELAY_MS)
        self.timer.timeout.connect(self._show)
        self.cell = self.shown = None
        self.gpos = QPoint()

    def _cell_at(self, pos):
        if not self.is_table:
            return ("label",)
        idx = self.widget.indexAt(pos)
        return (idx.row(), idx.column()) if idx.isValid() else None

    def eventFilter(self, obj, ev):
        if obj is not self.target:
            return False
        t = ev.type()
        if t in (QEvent.MouseMove, QEvent.Enter):
            pos = ev.position().toPoint() if t == QEvent.MouseMove else self.target.mapFromGlobal(QCursor.pos())
            self.gpos = self.target.mapToGlobal(pos)
            cell = self._cell_at(pos)
            if cell == self.shown:                   # 提示还显示着，鼠标没离开这个数字
                return False
            if cell != self.cell:
                QToolTip.hideText()
                self.shown, self.cell = None, cell
                self.timer.stop()
                if cell is not None:
                    self.timer.start()
        elif t in (QEvent.Leave, QEvent.MouseButtonPress, QEvent.Wheel, QEvent.Hide, QEvent.KeyPress):
            self.timer.stop()
            self.cell = self.shown = None
            QToolTip.hideText()
        return False

    def _show(self):
        if self.cell is None:
            return
        try:
            text = self.provider(*self.cell) if self.is_table else self.provider()
        except Exception as e:  # noqa: BLE001  说明文字出错不能影响主界面
            text = f"(error: {e})"
        if not text:
            return
        self.shown = self.cell
        body = escape(text).replace("\n", "<br>")
        QToolTip.showText(self.gpos + QPoint(14, 18), f"<div style='white-space:pre-wrap'>{body}</div>", self.target, QRect(), 120000)


def row_key(table, row):
    it = table.item(row, 0)
    return it.data(ROLE_KEY) if it is not None else None
