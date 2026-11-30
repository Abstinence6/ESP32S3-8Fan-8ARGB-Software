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


def curve_x_range(points):
    """The shared single/group editor viewport, including legacy readback."""
    return min(15,points[0][0])-4,max(100,points[-1][0])+4


def constrain_curve_point(points,index,x,y):
    left=15 if index==0 else max(15,points[index-1][0]+1)
    right=100 if index==len(points)-1 else min(100,points[index+1][0]-1)
    if left>right:return tuple(points[index])
    low=0 if index==0 else points[index-1][1]
    high=100 if index==len(points)-1 else points[index+1][1]
    return max(left,min(right,round(x))),max(low,min(high,round(y)))


def curve_target(readout,temp,pwm):
    return CurveDragTarget(readout,pos=(temp,pwm),size=16,symbol="o",movable=True,
                           pen=pg.mkPen("#f2f6fa",width=2),brush=pg.mkBrush("#3abac8"))


def configure_curve_plot(plot):
    plot.setLabel("left","PWM",units="%")
    plot.setLabel("bottom","Температура",units="°C")
    plot.setRange(xRange=(11,104),yRange=(-4,104),padding=0)
    plot.showGrid(x=True,y=True,alpha=.18)
    plot.setMouseEnabled(x=False,y=False)
    plot.setMenuEnabled(False)
    plot.hideButtons()
    plot.setMinimumWidth(190)
    line=plot.plot([],[],pen=pg.mkPen("#83b6ff",width=2))
    line.setFillLevel(0)
    line.setBrush(100,150,220,32)
    return line
