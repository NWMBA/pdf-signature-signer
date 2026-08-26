from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QMouseEvent, QPixmap, QWheelEvent
from PyQt6.QtWidgets import QApplication

from signature_signer.models import PlacedStamp
from signature_signer.ui.main_window import default_signed_path
from signature_signer.ui.pdf_view import PDFPageWidget, PDFView


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _blank_pixmap(width: int = 200, height: int = 200) -> QPixmap:
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.GlobalColor.white)
    return pixmap


def test_default_signed_path_uses_same_directory_and_suffix() -> None:
    assert default_signed_path(Path("/tmp/contracts/example.pdf")) == Path("/tmp/contracts/example-signed.pdf")


def test_preview_moves_to_only_the_active_page(qapp: QApplication) -> None:
    view = PDFView()
    view.set_pages([(_blank_pixmap(), 200.0, 200.0, 1.0), (_blank_pixmap(), 200.0, 200.0, 1.0)])
    view.set_placing_enabled(True)

    first, second = view.page_widgets
    first.mouseMoveEvent(
        QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(50, 50),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert first.preview_rect is not None
    assert second.preview_rect is None

    second.mouseMoveEvent(
        QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(60, 60),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert first.preview_rect is None
    assert second.preview_rect is not None


def test_right_click_deletes_stamp_without_placing_or_context_menu(qapp: QApplication) -> None:
    widget = PDFPageWidget(page_index=0)
    widget.set_page(_blank_pixmap(), 200.0, 200.0, 1.0)
    widget.set_placing_enabled(True)
    widget.set_stamps(
        [PlacedStamp(page_index=0, x=20, y=20, width=80, height=30, kind="signature", id=42)],
        selected_stamp_id=None,
    )
    deleted: list[int] = []
    placed: list[tuple[int, float, float]] = []
    widget.deleteRequested.connect(deleted.append)
    widget.placementRequested.connect(lambda page, x, y: placed.append((page, x, y)))

    widget.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(30, 30),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )

    assert deleted == [42]
    assert placed == []
    assert widget.contextMenuPolicy() == Qt.ContextMenuPolicy.NoContextMenu


def test_left_click_stamps_blank_area_and_right_click_blank_area_does_not_stamp(qapp: QApplication) -> None:
    widget = PDFPageWidget(page_index=0)
    widget.set_page(_blank_pixmap(), 200.0, 200.0, 1.0)
    widget.set_placing_enabled(True)
    placed: list[tuple[int, float, float]] = []
    widget.placementRequested.connect(lambda page, x, y: placed.append((page, x, y)))

    widget.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(80, 90),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert placed == []

    widget.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(80, 90),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert placed == [(0, 80.0, 90.0)]


def test_wheel_scrolls_by_default_and_ctrl_wheel_resizes(qapp: QApplication) -> None:
    widget = PDFPageWidget(page_index=0)
    widget.set_page(_blank_pixmap(), 200.0, 200.0, 1.0)
    widget.set_placing_enabled(True)
    adjustments: list[int] = []
    widget.scaleAdjustRequested.connect(adjustments.append)

    widget.wheelEvent(
        QWheelEvent(
            QPointF(50, 50),
            QPointF(50, 50),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
    )
    assert adjustments == []

    widget.wheelEvent(
        QWheelEvent(
            QPointF(50, 50),
            QPointF(50, 50),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
    )
    assert adjustments == [1]
