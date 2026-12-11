from __future__ import annotations

import os
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

import fitz

from .models import PlacedStamp
from .pdf_geometry import displayed_rect_to_pdf_rect

FLATTEN_SCALE = 3.0
OVERLAY_SCALE = 3.0

SAVE_MODE_KEEP_TEXT = "keep_text"
SAVE_MODE_FLATTEN = "flatten"
SAVE_MODES = (SAVE_MODE_KEEP_TEXT, SAVE_MODE_FLATTEN)

_METADATA_KEYS = ("title", "author", "subject", "keywords", "creator", "producer", "creationDate", "modDate")


# Signature boxes are fitted inside this box (PDF points, before stamp scale),
# keeping the signature image's own aspect ratio.
SIGNATURE_BOX_WIDTH = 140.0
SIGNATURE_BOX_HEIGHT = 60.0
TEXT_STAMP_HEIGHT = 26.0
TEXT_FONT_RATIO = 0.58
TEXT_PADDING_RATIO = 0.3


def signature_image_bytes_for_pdf(image_path: str, rotation: int = 0) -> bytes:
    """Return PNG bytes for both preview and flattened PDF output.

    The signer has one non-negotiable rule: what the user sees in the live
    preview must be what gets saved into the PDF. Qt's image reader is used here
    as the single source of truth for image decoding, including orientation
    metadata from files created by phones or scanners. Manual stamp rotation is
    still baked in explicitly so the Rotate button remains predictable.

    Results are cached per (path, rotation, file mtime) because the viewer
    calls this on every repaint.
    """
    return _load_signature(image_path, rotation % 360, os.stat(image_path).st_mtime_ns)[0]


def signature_pixel_size(image_path: str, rotation: int = 0) -> tuple[int, int]:
    """Pixel (width, height) of the signature image after orientation and rotation."""
    _, width, height = _load_signature(image_path, rotation % 360, os.stat(image_path).st_mtime_ns)
    return width, height


def signature_stamp_size(image_path: str, scale: float, rotation: int = 0) -> tuple[float, float]:
    """Stamp size in PDF points that matches the signature's aspect ratio.

    The unrotated image is fitted inside SIGNATURE_BOX_* x scale; a 90/270
    rotation swaps the resulting width and height so the stamp turns with the
    image instead of squashing it.
    """
    max_w = SIGNATURE_BOX_WIDTH * scale
    max_h = SIGNATURE_BOX_HEIGHT * scale
    try:
        px_w, px_h = signature_pixel_size(image_path, 0)
    except (OSError, ValueError):
        px_w, px_h = 0, 0
    if px_w <= 0 or px_h <= 0:
        width, height = max_w, max_w * 0.35
    else:
        fit = min(max_w / px_w, max_h / px_h)
        width, height = px_w * fit, px_h * fit
    if rotation % 180 == 90:
        width, height = height, width
    return width, height


@lru_cache(maxsize=16)
def _load_signature(image_path: str, rotation: int, _mtime_ns: int) -> tuple[bytes, int, int]:
    try:
        from PyQt6.QtCore import QByteArray, QBuffer, QIODevice
        from PyQt6.QtGui import QImageReader, QTransform
    except ImportError:
        # Headless test/container environments may lack desktop libraries needed
        # by QtGui. The desktop app itself requires Qt; this fallback keeps the
        # non-GUI PDF tests runnable there.
        if rotation:
            raise
        return Path(image_path).read_bytes(), 0, 0

    reader = QImageReader(image_path)
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError(f"Could not read signature image: {image_path}")

    if rotation:
        image = image.transformed(QTransform().rotate(rotation))

    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise ValueError("Could not prepare signature image for PDF output")
    if not image.save(buffer, "PNG"):
        raise ValueError("Could not encode signature image for PDF output")
    buffer.close()
    return bytes(data), image.width(), image.height()


def text_stamp_font(pixel_size: float):
    from PyQt6.QtGui import QFont

    font = QFont("Helvetica")
    font.setPixelSize(max(1, round(pixel_size)))
    return font


def text_stamp_size(text: str, scale: float) -> tuple[float, float]:
    """Stamp size in PDF points that hugs the text instead of a fixed wide box."""
    from PyQt6.QtGui import QFontMetricsF

    height = TEXT_STAMP_HEIGHT * scale
    # Measure at a large reference size and scale down for stable metrics.
    reference = 100.0
    advance = QFontMetricsF(text_stamp_font(reference)).horizontalAdvance(text or " ")
    font_size = height * TEXT_FONT_RATIO
    width = advance * font_size / reference + height * TEXT_PADDING_RATIO
    return width, height


def _qimage_to_png_bytes(image) -> bytes:
    from PyQt6.QtCore import QByteArray, QBuffer, QIODevice

    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise ValueError("Could not prepare flattened page image")
    if not image.save(buffer, "PNG"):
        raise ValueError("Could not encode flattened page image")
    buffer.close()
    return bytes(data)


def _pixmap_to_qimage(pix: fitz.Pixmap):
    from PyQt6.QtGui import QImage

    return QImage(
        pix.samples,
        pix.width,
        pix.height,
        pix.stride,
        QImage.Format.Format_RGB888,
    ).copy()


def _draw_signature_stamp(painter, stamp: PlacedStamp, scale: float) -> None:
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QImage

    signature = QImage()
    image_bytes = signature_image_bytes_for_pdf(stamp.image_path, stamp.rotation)
    if not signature.loadFromData(image_bytes, "PNG") or signature.isNull():
        raise ValueError(f"Could not load signature image for drawing: {stamp.image_path}")

    target = QRectF(stamp.x * scale, stamp.y * scale, stamp.width * scale, stamp.height * scale)
    painter.drawImage(target, signature)


def draw_text_stamp(painter, rect, text: str, color: str = "#000000") -> None:
    """Draw a text stamp into a rect in device pixels (shared by preview and save)."""
    from PyQt6.QtCore import QRectF, Qt
    from PyQt6.QtGui import QColor

    painter.save()
    painter.setPen(QColor(color))
    painter.setFont(text_stamp_font(rect.height() * TEXT_FONT_RATIO))
    pad = rect.height() * TEXT_PADDING_RATIO / 2
    inner = QRectF(rect.x() + pad, rect.y(), max(0.0, rect.width() - pad), rect.height())
    painter.drawText(inner, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
    painter.restore()


def _draw_text_stamp(painter, stamp: PlacedStamp, scale: float) -> None:
    from PyQt6.QtCore import QRectF

    rect = QRectF(stamp.x * scale, stamp.y * scale, stamp.width * scale, stamp.height * scale)
    draw_text_stamp(painter, rect, stamp.text)


def _flatten_page_to_png_bytes(page: fitz.Page, stamps: list[PlacedStamp], scale: float = FLATTEN_SCALE) -> bytes:
    """Render the page and draw stamps into the pixels that become the output.

    This deliberately avoids PDF overlay transforms such as insert_image CTMs.
    The saved PDF becomes image-only, but it is robust: the output is literally
    the rendered page plus the same stamp pixels the GUI preview draws.
    """
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    image = _pixmap_to_qimage(pix)
    _paint_stamps(image, stamps, scale)
    return _qimage_to_png_bytes(image)


def _paint_stamps(image, stamps: list[PlacedStamp], scale: float) -> None:
    """Draw stamps (in displayed-page PDF points) onto a QImage at `scale` px/pt."""
    from PyQt6.QtGui import QPainter

    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    try:
        for stamp in stamps:
            if stamp.kind == "signature":
                _draw_signature_stamp(painter, stamp, scale)
            else:
                _draw_text_stamp(painter, stamp, scale)
    finally:
        painter.end()


def _stamp_overlay_png_bytes(
    displayed_rect: fitz.Rect, rotation: int, stamps: list[PlacedStamp], scale: float = OVERLAY_SCALE
) -> bytes:
    """Transparent full-page stamp layer in the page's *unrotated* orientation.

    Stamps are drawn exactly as the viewer shows them (displayed orientation),
    then the whole layer is turned back by the page's /Rotate in Qt, so that
    when a PDF viewer applies /Rotate again the stamps land where they were
    placed, upright.
    """
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QImage, QTransform

    image = QImage(
        max(1, round(displayed_rect.width * scale)),
        max(1, round(displayed_rect.height * scale)),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.fill(Qt.GlobalColor.transparent)
    _paint_stamps(image, stamps, scale)
    if rotation % 360:
        image = image.transformed(QTransform().rotate(-(rotation % 360)))
    return _qimage_to_png_bytes(image)


def _build_flattened(source: fitz.Document, stamps_by_page: dict[int, list[PlacedStamp]]) -> fitz.Document:
    output = fitz.open()
    for page_index, source_page in enumerate(source):
        output_page = output.new_page(width=source_page.rect.width, height=source_page.rect.height)
        page_png = _flatten_page_to_png_bytes(source_page, stamps_by_page[page_index])
        output_page.insert_image(output_page.rect, stream=page_png, keep_proportion=False, overlay=True)
    return output


def _build_keep_text(source: fitz.Document, stamps_by_page: dict[int, list[PlacedStamp]]) -> fitz.Document:
    """Rebuild every page so stamps never inherit the source page's quirks.

    Appending stamps to the original page content is what used to save
    signatures upside down: some exporters (e.g. Google Docs) leave a flipped
    transform active at the end of the page content, and /Rotate makes
    insert_image place and turn things differently across PyMuPDF versions.

    Instead, each output page is a fresh, unrotated page that shows the source
    page as a sealed Form XObject (its transforms cannot leak out), with a
    transparent stamp layer on top. All of that happens with rotation 0; the
    source's /Rotate is applied to the new page last, as plain metadata.
    Text stays vector and selectable. Annotations and form fields are baked
    into page content first, since Form XObjects cannot carry them.
    """
    source.bake(annots=True, widgets=True)
    output = fitz.open()
    pending_links: list[tuple[int, dict]] = []
    for page_index, source_page in enumerate(source):
        rotation = source_page.rotation
        displayed_rect = fitz.Rect(source_page.rect)
        # get_links() reports displayed (rotated) coordinates while
        # insert_link() takes unrotated ones, so convert explicitly.
        for link in source_page.get_links():
            link.pop("xref", None)
            link.pop("id", None)
            link["from"] = displayed_rect_to_pdf_rect(source_page, link["from"])
            pending_links.append((page_index, link))
        # Work in unrotated space. `source` is a private in-memory copy.
        source_page.set_rotation(0)
        output_page = output.new_page(width=source_page.rect.width, height=source_page.rect.height)
        output_page.show_pdf_page(output_page.rect, source, page_index)

        page_stamps = stamps_by_page.get(page_index)
        if page_stamps:
            overlay = _stamp_overlay_png_bytes(displayed_rect, rotation, page_stamps)
            output_page.insert_image(output_page.rect, stream=overlay, keep_proportion=False, overlay=True)
        output_page.set_rotation(rotation)

    # Links are added once every page exists, so links to later pages resolve.
    for page_index, link in pending_links:
        try:
            output[page_index].insert_link(link)
        except Exception:
            pass  # a malformed link is not worth failing the save

    try:
        output.set_toc(source.get_toc(simple=True))
    except Exception:
        pass
    metadata = {key: value for key, value in (source.metadata or {}).items() if key in _METADATA_KEYS and value}
    if metadata:
        output.set_metadata(metadata)
    return output


class PDFDocumentService:
    def __init__(self) -> None:
        self.doc: fitz.Document | None = None
        self.path: str | None = None

    def open(self, path: str) -> None:
        self.close()
        doc = fitz.open(path)
        if doc.needs_pass:
            doc.close()
            raise ValueError("Password-protected PDFs are not supported in this MVP.")
        self.doc = doc
        self.path = path

    def close(self) -> None:
        if self.doc is not None:
            self.doc.close()
        self.doc = None
        self.path = None

    def page_count(self) -> int:
        return 0 if self.doc is None else len(self.doc)

    def page_size(self, page_index: int) -> tuple[float, float]:
        page = self._page(page_index)
        rect = page.rect
        return rect.width, rect.height

    def render_page(self, page_index: int, zoom: float):
        from PyQt6.QtGui import QPixmap

        page = self._page(page_index)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return QPixmap.fromImage(_pixmap_to_qimage(pix))

    def save_with_stamps(
        self, output_path: str, stamps: list[PlacedStamp], mode: str = SAVE_MODE_KEEP_TEXT
    ) -> None:
        if not self.path:
            raise ValueError("No PDF open")
        if mode not in SAVE_MODES:
            raise ValueError(f"Unknown save mode: {mode}")

        source_path = Path(self.path).resolve()
        target_path = Path(output_path).resolve()
        overwriting_original = source_path == target_path
        temp_output: Path | None = None
        source = fitz.open(source_path)
        output: fitz.Document | None = None
        stamps_by_page: dict[int, list[PlacedStamp]] = defaultdict(list)
        for stamp in stamps:
            stamps_by_page[stamp.page_index].append(stamp)

        try:
            build = _build_keep_text if mode == SAVE_MODE_KEEP_TEXT else _build_flattened
            output = build(source, stamps_by_page)

            if overwriting_original:
                with NamedTemporaryFile(
                    prefix=f".{source_path.stem}-",
                    suffix=source_path.suffix,
                    dir=source_path.parent,
                    delete=False,
                ) as temp_file:
                    temp_output = Path(temp_file.name)
                output.save(temp_output, garbage=4, deflate=True)
                # NamedTemporaryFile is created 0600; keep the original's permissions.
                os.chmod(temp_output, source_path.stat().st_mode & 0o7777)
            else:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                output.save(target_path, garbage=4, deflate=True)
        except BaseException:
            if temp_output is not None:
                temp_output.unlink(missing_ok=True)
            raise
        finally:
            if output is not None:
                output.close()
            source.close()

        if overwriting_original and temp_output is not None:
            if self.doc is not None:
                self.doc.close()
                self.doc = None
            try:
                temp_output.replace(source_path)
            except OSError:
                temp_output.unlink(missing_ok=True)
                raise
            finally:
                self.doc = fitz.open(source_path)
            self.path = str(source_path)

    def _page(self, page_index: int) -> fitz.Page:
        if self.doc is None:
            raise ValueError("No PDF open")
        return self.doc[page_index]
