"""A native, height-for-width action row, wrapping only when space runs out."""
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QLayout


class ActionFlowLayout(QLayout):
    """Keep button order and size; avoid forcing a workspace wider than its viewport."""

    def __init__(self, parent=None, spacing=8):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)
        self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            self.invalidate()
            return item
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def minimumSize(self):
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        return size

    def sizeHint(self):
        sizes = [item.sizeHint() for item in self._items if not item.isEmpty()]
        if not sizes:
            return QSize(0, 0)
        return QSize(sum(s.width() for s in sizes) + self.spacing() * (len(sizes) - 1),
                     max(s.height() for s in sizes))

    def _arrange(self, rect, apply):
        x = 0
        y = 0
        line_height = 0
        space = self.spacing()
        for item in self._items:
            if item.isEmpty():
                continue
            size = item.sizeHint()
            width = max(item.minimumSize().width(), min(size.width(), rect.width()))
            height = size.height()
            if x and x + width > rect.width():
                x = 0
                y += line_height + space
                line_height = 0
            if apply:
                item.setGeometry(QRect(rect.x() + x, rect.y() + y, width, height))
            x += width + space
            line_height = max(line_height, height)
        return y + line_height
