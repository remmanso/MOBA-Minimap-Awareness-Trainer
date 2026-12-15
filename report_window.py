# Copyright (c) 2022 Eyeware Tech SA. All rights reserved.
#
# Licensed under the MIT License. See LICENSE file for license information.

# Qt libraries
from PySide6 import QtWidgets, QtCore, QtGui, QtCharts

# Built-in libraries
import math
from typing import List, Optional, Sequence

from sessions import METRICS, MIN_COMPARABLE_SECONDS, Comparison, Metric, Session, compare, improvement
from settings import Region

GOOD_COLOR = QtGui.QColor("#3fb950")
BAD_COLOR = QtGui.QColor("#f85149")
PERSONAL_BEST_MARK = " ★"
_DEFAULT_SIZE = QtCore.QSize(1100, 620)
# Only every few minutes is labelled on the chart, so that long games stay readable
_MINUTE_LABEL_STEP = 5
# Share of a minute's width taken by its two bars, which touch each other
_BAR_WIDTH = 0.45


def format_duration(seconds: float) -> str:
    minutes, seconds = divmod(int(round(seconds)), 60)
    return "{}:{:02d}".format(minutes, seconds)


def comparison_color(metric: Metric, difference: Optional[float]) -> Optional[QtGui.QColor]:
    """
    Green for an improvement, red for a regression, None when there is nothing to compare
    """
    if difference is None or improvement(metric, difference) == 0:
        return None
    return GOOD_COLOR if improvement(metric, difference) > 0 else BAD_COLOR


class _SelectedRowDelegate(QtWidgets.QStyledItemDelegate):
    """
    Paints the selected row as a plain band, keeping each cell's own text colour, which the style would
    replace with its selected text colour
    """

    def __init__(self, band: QtGui.QColor, parent: QtCore.QObject) -> None:
        super().__init__(parent)
        self._band = band

    def paint(self, painter: QtGui.QPainter, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> None:
        if option.state & QtWidgets.QStyle.State_Selected:
            painter.fillRect(option.rect, self._band)
            option = QtWidgets.QStyleOptionViewItem(option)
            option.state &= ~(QtWidgets.QStyle.State_Selected | QtWidgets.QStyle.State_HasFocus)
        super().paint(painter, option, index)


class _NoRowPanelStyle(QtWidgets.QProxyStyle):
    """
    The application's style without the row panel drawn under each cell, where the Windows 11 style puts
    a selection marker in front of every cell of the selected row
    """

    def drawPrimitive(
        self,
        element: QtWidgets.QStyle.PrimitiveElement,
        option: QtWidgets.QStyleOption,
        painter: QtGui.QPainter,
        widget: QtWidgets.QWidget = None,
    ) -> None:
        if element != QtWidgets.QStyle.PE_PanelItemViewRow:
            super().drawPrimitive(element, option, painter, widget)


class ReportWindow(QtWidgets.QWidget):
    """
    One line per recorded game, newest first, and the minute by minute distribution of the selected game
    """
    geometryChanged = QtCore.Signal(tuple)

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent, QtCore.Qt.Window)
        self.setWindowTitle("Minimap trainer - report")
        self._sessions: List[Session] = []

        self._empty_label = QtWidgets.QLabel(
            "No games recorded yet: start the trainer, then play a game.", self
        )
        self._empty_label.setAlignment(QtCore.Qt.AlignCenter)

        headers = ["Date", "Training time", "Valids", "Missed"]
        for metric in METRICS:
            headers += [metric.title, "vs previous", "vs average"]
        self._table = QtWidgets.QTableWidget(0, len(headers), self)
        self._table.setHorizontalHeaderLabels(headers)
        self._table.verticalHeader().hide()
        self._table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self._table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self._table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self._table.itemSelectionChanged.connect(self._showSelectedDistribution)
        self._table.viewport().setCursor(QtCore.Qt.PointingHandCursor)
        band = QtGui.QColor(self.palette().color(QtGui.QPalette.Highlight))
        band.setAlpha(110)
        self._table.setItemDelegate(_SelectedRowDelegate(band, self._table))
        row_style = _NoRowPanelStyle()
        row_style.setParent(self._table)
        self._table.setStyle(row_style)

        self._chart = QtCharts.QChart()
        self._chart.legend().setAlignment(QtCore.Qt.AlignBottom)
        dark = self.palette().color(QtGui.QPalette.Window).lightness() < 128
        self._chart.setTheme(QtCharts.QChart.ChartThemeDark if dark else QtCharts.QChart.ChartThemeLight)
        self._chart_view = QtCharts.QChartView(self._chart, self)
        self._chart_view.setRenderHint(QtGui.QPainter.Antialiasing)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical, self)
        splitter.addWidget(self._table)
        splitter.addWidget(self._chart_view)
        # The chart needs the height for its axes, the table rarely needs much per game
        self._chart_view.setMinimumHeight(280)
        splitter.setSizes([220, 400])

        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self._empty_label)
        layout.addWidget(splitter)
        self._splitter = splitter

    def setSessions(self, sessions: Sequence[Session]) -> None:
        """
        Shows the sessions, given oldest first, and selects the newest
        """
        self._sessions = list(sessions)
        comparisons = [compare(self._sessions, metric) for metric in METRICS]
        self._empty_label.setVisible(not self._sessions)
        self._splitter.setVisible(bool(self._sessions))
        self._table.setRowCount(len(self._sessions))
        # Newest first
        for row, index in enumerate(reversed(range(len(self._sessions)))):
            self._fillRow(row, self._sessions[index], [metric_comparisons[index] for metric_comparisons in comparisons])
        if self._sessions:
            self._table.selectRow(0)
            # Row 0 may have been selected already, in which case the selection change is not signalled
            self._showSelectedDistribution()

    def restorePosition(self, geometry: Optional[Region], anchor: QtWidgets.QWidget) -> None:
        """
        Puts the window where it was, if that is still on a screen, else next to the anchor
        """
        if geometry is not None:
            rect = QtCore.QRect(*geometry)
            if any(screen.availableGeometry().intersects(rect) for screen in QtGui.QGuiApplication.screens()):
                self.setGeometry(rect)
                return
        self.resize(_DEFAULT_SIZE)
        frame = self.frameGeometry()
        frame.moveCenter(anchor.frameGeometry().center())
        self.move(frame.topLeft())

    def showAndRaise(self) -> None:
        # Restores a minimized window, keeping it maximized if it was
        self.setWindowState(self.windowState() & ~QtCore.Qt.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def moveEvent(self, event: QtGui.QMoveEvent) -> None:
        super().moveEvent(event)
        self._emitGeometry()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._emitGeometry()

    def _emitGeometry(self) -> None:
        if self.isVisible():
            self.geometryChanged.emit(self.geometry().getRect())

    def _fillRow(self, row: int, session: Session, comparisons: List[Comparison]) -> None:
        date = session.started_at.strftime("%d %b %Y %H:%M")
        cells = [
            (date + (" (interrupted)" if session.interrupted else ""), None),
            (format_duration(session.active_seconds), None),
            (str(session.valids), None),
            (str(session.missed), None),
        ]
        for metric, comparison in zip(METRICS, comparisons):
            value = "-" if comparison.value is None else metric.format(comparison.value)
            # Coloured against the average of the earlier games, so the first game has no colour
            cells.append((value + (PERSONAL_BEST_MARK if comparison.personal_best else ""),
                          comparison_color(metric, comparison.vs_mean)))
            for difference in (comparison.vs_previous, comparison.vs_mean):
                text = "-" if difference is None else metric.format_difference(difference)
                cells.append((text, comparison_color(metric, difference)))
        for column, (text, color) in enumerate(cells):
            item = QtWidgets.QTableWidgetItem(text)
            item.setTextAlignment(QtCore.Qt.AlignCenter if column else QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft)
            if color is not None:
                item.setForeground(color)
            if not session.comparable:
                item.setForeground(self.palette().color(QtGui.QPalette.Disabled, QtGui.QPalette.Text))
                item.setToolTip(
                    "The trainer ran less than {:.0f} s in this game: it is not compared with the others".format(
                        MIN_COMPARABLE_SECONDS
                    )
                )
            self._table.setItem(row, column, item)

    def _showSelectedDistribution(self) -> None:
        rows = self._table.selectionModel().selectedRows()
        if not rows:
            return
        session = self._sessions[len(self._sessions) - 1 - rows[0].row()]
        self._chart.removeAllSeries()
        for axis in self._chart.axes():
            self._chart.removeAxis(axis)

        last_event = max(session.valid_times + session.missed_times, default=0.0)
        minutes = int(last_event // 60) + 1
        series = QtCharts.QBarSeries()
        series.setBarWidth(_BAR_WIDTH)
        series.setLabelsVisible(True)
        series.setLabelsPosition(QtCharts.QAbstractBarSeries.LabelsOutsideEnd)
        series.setLabelsFormat("@value")
        for title, times, color in (
            ("Valids", session.valid_times, GOOD_COLOR),
            ("Missed", session.missed_times, BAD_COLOR),
        ):
            counts = [0] * minutes
            for time in times:
                counts[int(time // 60)] += 1
            bar_set = QtCharts.QBarSet(title)
            bar_set.append(counts)
            bar_set.setColor(color)
            bar_set.setBorderColor(color)
            bar_set.setLabelColor(self.palette().color(QtGui.QPalette.WindowText))
            series.append(bar_set)
        self._chart.addSeries(series)

        minute_axis = QtCharts.QBarCategoryAxis()
        # Category labels must be unique, so the unlabelled minutes get blanks of different lengths
        minute_axis.append(
            [str(minute) if minute % _MINUTE_LABEL_STEP == 0 else " " * (minute + 1) for minute in range(minutes)]
        )
        minute_axis.setTitleText("Minute of the game")
        minute_axis.setGridLineVisible(False)
        self._chart.addAxis(minute_axis, QtCore.Qt.AlignBottom)
        series.attachAxis(minute_axis)

        highest = max((bar_set.at(index) for bar_set in series.barSets() for index in range(minutes)), default=0)
        # Ticks on whole counts only, about five of them, with room for the counts above the bars
        step = max(1, math.ceil(highest / 5))
        count_axis = QtCharts.QValueAxis()
        count_axis.setRange(0, max(1, math.ceil((highest + 1) / step)) * step)
        count_axis.setLabelFormat("%d")
        count_axis.setTickType(QtCharts.QValueAxis.TicksDynamic)
        count_axis.setTickAnchor(0)
        count_axis.setTickInterval(step)
        count_axis.setTitleText("Count")
        self._chart.addAxis(count_axis, QtCore.Qt.AlignLeft)
        series.attachAxis(count_axis)

        self._chart.setTitle(
            "Glances and missed alarms per minute - {}".format(session.started_at.strftime("%d %b %Y %H:%M"))
        )
