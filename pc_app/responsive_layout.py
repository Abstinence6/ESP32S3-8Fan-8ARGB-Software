"""A native, height-for-width action row, wrapping only when space runs out."""
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QWidget, QBoxLayout, QSizePolicy, QGridLayout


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


class ResponsiveCardPair(QWidget):
    """Two cards side by side at desktop widths, stacked on narrow windows."""

    def __init__(self, first, second, parent=None, *, spacing=12):
        super().__init__(parent)
        self.cards = (first, second)
        self.row = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(spacing)
        for card in self.cards:
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self.row.addWidget(card, 1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def arrange(self):
        required = 2 * max(card.minimumSizeHint().width() for card in self.cards) + self.row.spacing()
        direction = (QBoxLayout.Direction.LeftToRight if self.width() >= required
                     else QBoxLayout.Direction.TopToBottom)
        if direction != self.row.direction():
            self.row.setDirection(direction)
            self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def showEvent(self, event):
        super().showEvent(event)
        self.arrange()


class ResponsiveCardGrid(QWidget):
    """Equal-width v57 columns; collapse to a single column if necessary."""

    def __init__(self, cards, parent=None, *, spacing=12):
        super().__init__(parent)
        self.cards = tuple(cards)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(spacing)
        self.columns = 0
        for card in self.cards:
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.arrange()

    def arrange(self):
        required = max(760, 2 * max(card.minimumSizeHint().width() for card in self.cards) +
                       self.grid.spacing())
        columns = 2 if self.width() >= required else 1
        if columns == self.columns:
            return
        self.columns = columns
        for card in self.cards:
            self.grid.removeWidget(card)
        for i, card in enumerate(self.cards):
            self.grid.addWidget(card, i // columns, i % columns)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1 if columns == 2 else 0)
        self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def showEvent(self, event):
        super().showEvent(event)
        self.arrange()
