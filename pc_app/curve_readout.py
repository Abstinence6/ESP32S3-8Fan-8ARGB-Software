"""Shared local drag readout for the single-FAN and group curve editors."""
from __future__ import annotations

import pyqtgraph as pg


class CurveReadout(pg.TextItem):
    def __init__(self, plot):
        super().__init__(color="#edf2f7", fill=pg.mkBrush("#181e26"),
                         border=pg.mkPen("#82b6ff"), anchor=(0, 1))
        self.plot = plot
        self.setZValue(100)
        plot.addItem(self, ignoreBounds=True)
        self.hide()

    def show_at(self, x, y):
        (left, right), (bottom, top) = self.plot.viewRange()
        # Keep the readout on the inner side of the nearest chart edge.
        self.setAnchor((1.08 if x > (left + right) / 2 else -0.08,
                        -0.20 if y > (bottom + top) / 2 else 1.20))
        self.setText(f"{x:.0f}°C · {y:.0f}% PWM", color="#edf2f7")
        self.setPos(x, y)
        self.show()


class CurveDragTarget(pg.TargetItem):
    def __init__(self, readout, **kwargs):
        super().__init__(**kwargs)
        self.readout = readout

    def mouseDragEvent(self, event):
        # Existing target signals constrain the local curve before this
        # method reads the position. No hardware command is issued here.
        super().mouseDragEvent(event)
        if event.isFinish():
            self.readout.hide()
        elif event.isAccepted():
            position = self.pos()
            self.readout.show_at(position.x(), position.y())
