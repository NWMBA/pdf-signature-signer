from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

from PyQt6.QtCore import QPointF, QRectF, QSizeF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QMouseEvent, QPainter, QPen, QPixmap, QWheelEvent
from PyQt6.QtWidgets import QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from ..models import PlacedStamp
from ..pdf_service import draw_text_stamp, signature_image_bytes_for_pdf


@lru_cache(maxsize=16)
def _signature_pixmap(image_path: str, rotation: int, _mtime_ns: int) -> QPixmap:
    pix = QPixmap()
    pix.loadFromData(signature_image_bytes_for_pdf(image_path, rotation), "PNG")
    return pix


def signature_pixmap(image_path: str, rotation: int) -> QPixmap | None:
    try:
        pix = _signature_pixmap(image_path, rotation % 360, os.stat(image_path).st_mtime_ns)
    except (OSError, ValueError):
        return None
    return None if pix.isNull() else pix


@dataclass
class PageMetrics:
    page_index: int
    pdf_width: float
    pdf_height: float
    scale: float


class PDFPageWidget(QLabel):
    placementRequested = pyqtSignal(int, float, float)
    stampMoved = pyqtSignal(int, int, float, float)
    stampSelected = pyqtSignal(int)
    deleteRequested = pyqtSignal(int)
    scaleAdjustRequested = pyqtSignal(int)
    previewPositionChanged = pyqtSignal(int, float, float)

    def __init__(self, page_index: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.page_index = page_index
        self.metrics = PageMetrics(page_index, 1.0, 1.0, 1.0)
        self.stamps: list[PlacedStamp] = []
        self.preview_rect: QRectF | None = None
        self.selected_stamp_id: int | None = None
        self.placing_enabled = False
        self.drag_stamp_id: int | None = None
        self.drag_offset = QPointF()
        self.preview_size_pdf = QSizeF(140.0, 49.0)
        self.preview_kind = "signature"
        self.preview_text = ""
        self.preview_image_path = ""
        self.preview_rotation = 0
        self.last_mouse_pos = QPointF(0.0, 0.0)
        self.setMouseTracking(True)
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        # Right-click is used as a direct delete gesture, so do not show a
        # context menu. The Delete key is a window-level shortcut (MainWindow).
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

    def set_page(self, pixmap: QPixmap, pdf_width: float, pdf_height: float, scale: float) -> None:
        self.setPixmap(pixmap)
        self.resize(pixmap.size())
        self.metrics = PageMetrics(self.page_index, pdf_width, pdf_height, scale)
        self.update()

    def set_stamps(self, stamps: list[PlacedStamp], selected_stamp_id: int | None) -> None:
        self.stamps = stamps
        self.selected_stamp_id = selected_stamp_id
        self.update()

    def set_preview(self, rect: QRectF | None) -> None:
        self.preview_rect = rect
        self.update()

    def set_preview_payload(self, kind: str, text: str, image_path: str, rotation: int = 0) -> None:
        self.preview_kind = kind
        self.preview_text = text
        self.preview_image_path = image_path
        self.preview_rotation = rotation % 360
        self.update()

    def set_placing_enabled(self, enabled: bool) -> None:
        self.placing_enabled = enabled
        if not enabled:
            self.preview_rect = None
        self.update()

    def set_preview_position_pdf(self, pdf_x: float, pdf_y: float) -> None:
        scale = self.metrics.scale or 1.0
        self.last_mouse_pos = QPointF(pdf_x * scale, pdf_y * scale)
        self.preview_rect = self._preview_rect_for_widget_pos(self.last_mouse_pos)
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        self.last_mouse_pos = pos
        if self.drag_stamp_id is not None:
            x = max(0.0, min(pos.x() - self.drag_offset.x(), self.width()))
            y = max(0.0, min(pos.y() - self.drag_offset.y(), self.height()))
            pdf_x, pdf_y = self._widget_to_pdf(QPointF(x, y))
            self.stampMoved.emit(self.page_index, self.drag_stamp_id, pdf_x, pdf_y)
            return

        if self.placing_enabled:
            pdf_x, pdf_y = self._widget_to_pdf(pos)
            self.previewPositionChanged.emit(self.page_index, pdf_x, pdf_y)
            self.preview_rect = self._preview_rect_for_widget_pos(pos)
            self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position()

        if event.button() == Qt.MouseButton.RightButton:
            hit = self._hit_test(pos)
            if hit is not None:
                self.deleteRequested.emit(hit.id)
            event.accept()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        force_place = self.placing_enabled and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        hit = None if force_place else self._hit_test(pos)
        if hit is not None:
            self.selected_stamp_id = hit.id
            self.stampSelected.emit(hit.id)
            rect = self._pdf_rect_to_widget(hit)
            self.drag_stamp_id = hit.id
            self.drag_offset = QPointF(pos.x() - rect.x(), pos.y() - rect.y())
            self.update()
            return

        if self.placing_enabled:
            pdf_x, pdf_y = self._widget_to_pdf(pos)
            self.placementRequested.emit(self.page_index, pdf_x, pdf_y)
            return

        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.drag_stamp_id = None
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:
        if self.drag_stamp_id is None and self.preview_rect is not None:
            self.preview_rect = None
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self.placing_enabled and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            step = 1 if event.angleDelta().y() > 0 else -1
            self.scaleAdjustRequested.emit(step)
            self.preview_rect = self._preview_rect_for_widget_pos(self.last_mouse_pos)
            self.update()
            event.accept()
            return
        super().wheelEvent(event)

    def clear_preview(self) -> None:
        if self.preview_rect is not None:
            self.preview_rect = None
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        for stamp in self.stamps:
            rect = self._pdf_rect_to_widget(stamp)
            pen = QPen(QColor("#cc3333") if stamp.id == self.selected_stamp_id else QColor("#2277cc"))
            pen.setWidth(2)
            painter.setPen(pen)
            painter.drawRect(rect)
            self._draw_stamp_content(painter, stamp.kind, rect, stamp.text, stamp.image_path, stamp.rotation)

        if self.preview_rect is not None:
            pen = QPen(QColor("#22aa55"))
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setWidth(2)
            painter.setPen(pen)
            painter.drawRect(self.preview_rect)
            painter.fillRect(self.preview_rect, QColor(34, 170, 85, 40))
            self._draw_stamp_content(
                painter,
                self.preview_kind,
                self.preview_rect,
                self.preview_text,
                self.preview_image_path,
                self.preview_rotation,
                preview=True,
            )

    def _draw_stamp_content(
        self,
        painter: QPainter,
        kind: str,
        rect: QRectF,
        text: str,
        image_path: str,
        rotation: int = 0,
        preview: bool = False,
    ) -> None:
        if kind == "signature":
            pix = signature_pixmap(image_path, rotation) if image_path else None
            if pix is not None:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawPixmap(rect, pix, QRectF(pix.rect()))
            return

        draw_text_stamp(painter, rect, text, "#555555" if preview else "#000000")

    def set_preview_size_pdf(self, width: float, height: float) -> None:
        self.preview_size_pdf = QSizeF(width, height)
        self.update_preview_from_current_rect()

    def update_preview_from_current_rect(self) -> None:
        if self.preview_rect is not None:
            center = self.preview_rect.center()
        else:
            center = self.last_mouse_pos
        self.preview_rect = self._preview_rect_for_widget_pos(center)
        self.update()

    def _preview_rect_for_widget_pos(self, pos: QPointF) -> QRectF:
        scale = self.metrics.scale or 1.0
        width = self.preview_size_pdf.width() * scale
        height = self.preview_size_pdf.height() * scale
        x = max(0.0, min(pos.x() - width / 2, self.width() - width))
        y = max(0.0, min(pos.y() - height / 2, self.height() - height))
        return QRectF(x, y, width, height)

    def _widget_to_pdf(self, pos: QPointF) -> tuple[float, float]:
        scale = self.metrics.scale or 1.0
        return pos.x() / scale, pos.y() / scale

    def _pdf_rect_to_widget(self, stamp: PlacedStamp) -> QRectF:
        scale = self.metrics.scale or 1.0
        return QRectF(stamp.x * scale, stamp.y * scale, stamp.width * scale, stamp.height * scale)

    def _hit_test(self, pos: QPointF) -> PlacedStamp | None:
        for stamp in reversed(self.stamps):
            if self._pdf_rect_to_widget(stamp).contains(pos):
                return stamp
        return None


class PDFView(QScrollArea):
    placementRequested = pyqtSignal(int, float, float)
    stampMoved = pyqtSignal(int, int, float, float)
    stampSelected = pyqtSignal(int)
    deleteRequested = pyqtSignal(int)
    scaleAdjustRequested = pyqtSignal(int)
    previewPositionChanged = pyqtSignal(int, float, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.container = QWidget()
        self.layout = QVBoxLayout(self.container)
        self.layout.setContentsMargins(16, 16, 16, 16)
        self.layout.setSpacing(24)
        self.page_widgets: list[PDFPageWidget] = []
        self.setWidget(self.container)
        self.setWidgetResizable(True)
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

    def clear_pages(self) -> None:
        while self.layout.count():
            item = self.layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.page_widgets.clear()

    def set_pages(self, pages: list[tuple[QPixmap, float, float, float]]) -> None:
        self.clear_pages()
        for page_index, (pixmap, pdf_width, pdf_height, scale) in enumerate(pages):
            widget = PDFPageWidget(page_index)
            widget.set_page(pixmap, pdf_width, pdf_height, scale)
            widget.placementRequested.connect(self.placementRequested)
            widget.stampMoved.connect(self.stampMoved)
            widget.stampSelected.connect(self.stampSelected)
            widget.deleteRequested.connect(self.deleteRequested)
            widget.scaleAdjustRequested.connect(self.scaleAdjustRequested)
            widget.previewPositionChanged.connect(self._on_preview_position_changed)
            self.layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignHCenter)
            self.page_widgets.append(widget)
        self.layout.addStretch(1)

    def _on_preview_position_changed(self, page_index: int, pdf_x: float, pdf_y: float) -> None:
        for widget in self.page_widgets:
            if widget.page_index != page_index:
                widget.clear_preview()
        self.previewPositionChanged.emit(page_index, pdf_x, pdf_y)

    def update_page_stamps(self, page_index: int, stamps: list[PlacedStamp], selected_stamp_id: int | None, placing_enabled: bool) -> None:
        if 0 <= page_index < len(self.page_widgets):
            widget = self.page_widgets[page_index]
            widget.set_stamps(stamps, selected_stamp_id)
            widget.set_placing_enabled(placing_enabled)

    def set_placing_enabled(self, enabled: bool) -> None:
        for widget in self.page_widgets:
            widget.set_placing_enabled(enabled)

    def set_preview_size_pdf(self, width: float, height: float) -> None:
        for widget in self.page_widgets:
            widget.set_preview_size_pdf(width, height)

    def set_preview_payload(self, kind: str, text: str, image_path: str, rotation: int = 0) -> None:
        for widget in self.page_widgets:
            widget.set_preview_payload(kind, text, image_path, rotation)

    def set_preview_position_pdf(self, page_index: int, pdf_x: float, pdf_y: float) -> None:
        for widget in self.page_widgets:
            if widget.page_index == page_index:
                widget.set_preview_position_pdf(pdf_x, pdf_y)
            else:
                widget.clear_preview()
