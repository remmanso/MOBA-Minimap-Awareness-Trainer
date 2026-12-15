# Copyright (c) 2022 Eyeware Tech SA. All rights reserved.
#
# Licensed under the MIT License. See LICENSE file for license information.

# Qt libraries
from PySide6 import QtWidgets, QtCore

# Built-in libraries
from typing import Optional


class Toast(QtWidgets.QLabel):
    """
    Short message shown just above a widget of its parent, which fades out on its own
    """
    _VISIBLE_MS: int = 3000
    _FADE_MS: int = 400
    _SPACING: int = 6
    _anchor: Optional[QtWidgets.QWidget] = None

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setWordWrap(True)
        self.setAlignment(QtCore.Qt.AlignCenter)
        # Clicks go through the toast to the widgets below
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        self.setStyleSheet(
            "background-color: rgb(32, 32, 32); color: white;"
            "border: 1px solid rgba(255, 255, 255, 40); border-radius: 6px; padding: 10px 14px;"
        )
        self._opacity = QtWidgets.QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._opacity)
        self._fade = QtCore.QPropertyAnimation(self._opacity, b"opacity", self)
        self._fade.setDuration(self._FADE_MS)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.finished.connect(self.hide)
        self._hide_timer = QtCore.QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(self._VISIBLE_MS)
        self._hide_timer.timeout.connect(self._fade.start)
        # Keeps the toast in place when the parent is resized
        parent.installEventFilter(self)
        self.hide()

    def showMessage(self, text: str, anchor: QtWidgets.QWidget) -> None:
        """
        Shows the text above the anchor, which must be inside the parent, or restarts the countdown if
        the toast is already showing
        """
        self.setText(text)
        self._anchor = anchor
        self._fade.stop()
        self._opacity.setOpacity(1.0)
        self._place()
        self.show()
        self.raise_()
        self._hide_timer.start()

    def dismiss(self) -> None:
        """
        Hides the toast at once, for a message that is no longer true
        """
        self._hide_timer.stop()
        self._fade.stop()
        self.hide()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self.parentWidget() and event.type() == QtCore.QEvent.Resize and self.isVisible():
            self._place()
        return False

    def _place(self) -> None:
        anchor_position = self._anchor.mapTo(self.parentWidget(), QtCore.QPoint(0, 0))
        width = self._anchor.width()
        height = self.heightForWidth(width)
        # Above the anchor, unless there is no room for it there
        top = max(0, anchor_position.y() - height - self._SPACING)
        self.setGeometry(anchor_position.x(), top, width, height)
