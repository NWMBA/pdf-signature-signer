from __future__ import annotations

import os
import stat
from pathlib import Path

import fitz
import pytest

from signature_signer.models import AppConfig, PlacedStamp
from signature_signer.pdf_service import PDFDocumentService, signature_stamp_size, text_stamp_size


class MemoryConfigManager:
    """ConfigManager stand-in that never touches ~/.config."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def load(self) -> AppConfig:
        return self.config

    def save(self, config: AppConfig) -> None:
        self.config = config

    def has_valid_signature(self, config: AppConfig) -> bool:
        return bool(config.signature_path) and Path(config.signature_path).is_file()


def _write_signature(path: Path, width: int = 200, height: int = 100) -> None:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, width, height), False)
    pix.clear_with(0)
    pix.save(path)


def _write_pdf(path: Path, pages: int = 1) -> None:
    doc = fitz.open()
    for _ in range(pages):
        doc.new_page(width=612, height=792)
    doc.save(path)
    doc.close()


@pytest.fixture
def window(qapp, tmp_path: Path):
    from signature_signer.ui.main_window import MainWindow

    signature = tmp_path / "signature.png"
    _write_signature(signature)
    pdf = tmp_path / "doc.pdf"
    _write_pdf(pdf, pages=3)
    config = AppConfig(signature_path=str(signature), signer_name="Ada Lovelace", signer_city="Berlin")
    win = MainWindow(MemoryConfigManager(config), initial_pdf_path=str(pdf))
    win.show()
    qapp.processEvents()
    yield win
    win.dirty = False
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_signature_stamp_size_keeps_image_aspect_and_swaps_on_rotation(qapp, tmp_path: Path) -> None:
    signature = tmp_path / "signature.png"
    _write_signature(signature, 300, 100)

    width, height = signature_stamp_size(str(signature), 1.0)
    assert width == pytest.approx(140.0)
    assert height == pytest.approx(140.0 / 3)

    rotated = signature_stamp_size(str(signature), 1.0, rotation=90)
    assert rotated == pytest.approx((height, width))


def test_text_stamp_size_fits_text(qapp) -> None:
    short_w, short_h = text_stamp_size("Berlin", 1.0)
    long_w, long_h = text_stamp_size("Berlin-Charlottenburg-Wilmersdorf", 1.0)
    assert short_h == long_h == pytest.approx(26.0)
    assert short_w < 90  # the old fixed box was 180 wide
    assert long_w > short_w * 3


def test_overwrite_keeps_file_permissions(qapp, tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    signature = tmp_path / "signature.png"
    _write_pdf(pdf)
    _write_signature(signature)
    os.chmod(pdf, 0o644)

    service = PDFDocumentService()
    service.open(str(pdf))
    stamp = PlacedStamp(0, 10, 10, 50, 25, "signature", image_path=str(signature))
    service.save_with_stamps(str(pdf), [stamp])
    service.close()

    assert stat.S_IMODE(pdf.stat().st_mode) == 0o644
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_password_pdf_open_leaves_service_closed(tmp_path: Path) -> None:
    pdf = tmp_path / "locked.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.save(pdf, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="secret")
    doc.close()

    service = PDFDocumentService()
    with pytest.raises(ValueError):
        service.open(str(pdf))
    assert service.doc is None and service.path is None


def test_delete_key_works_on_multi_page_pdf(window, qapp) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    window.place_stamp(1, 200, 200)
    assert len(window.state.stamps) == 1

    window.pdf_view.page_widgets[1].setFocus()
    QTest.keyClick(window.pdf_view.page_widgets[1], Qt.Key.Key_Delete)
    qapp.processEvents()

    assert window.state.stamps == []


def test_shift_click_places_over_existing_stamp(window, qapp) -> None:
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    window.place_stamp(0, 200, 200)
    page = window.pdf_view.page_widgets[0]
    zoom = window.state.zoom
    target = QPoint(int(200 * zoom), int(200 * zoom))

    QTest.mouseClick(page, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, target)
    assert len(window.state.stamps) == 1  # plain click selects the existing stamp

    QTest.mouseClick(page, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, target)
    assert len(window.state.stamps) == 2


def test_rotating_selected_signature_turns_its_box(window) -> None:
    window.place_stamp(0, 300, 300)
    stamp = window.state.stamps[0]
    width, height = stamp.width, stamp.height
    center = (stamp.x + width / 2, stamp.y + height / 2)

    window.rotate_stamp()

    assert (stamp.width, stamp.height) == pytest.approx((height, width))
    assert (stamp.x + stamp.width / 2, stamp.y + stamp.height / 2) == pytest.approx(center)


def test_overwrite_clears_stamps_so_they_are_not_saved_twice(window) -> None:
    window.place_stamp(0, 300, 300)
    assert window.dirty

    assert window._save_to_path(window.state.pdf_path)

    assert window.state.stamps == []
    assert not window.dirty
    assert window.pdf_service.page_count() == 3
