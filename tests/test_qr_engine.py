"""Tests for high-contrast PNG and vector SVG QR rendering."""

from __future__ import annotations

from io import BytesIO
import xml.etree.ElementTree as ET

from PIL import Image
import pytest

from pdf_drive_qr.core.qr_engine import (
    QR_BG_HEX,
    QR_CAPTION_HEX,
    QR_INK_HEX,
    QRRenderOptions,
    contrast_ratio,
    generate_qr_png_bytes,
    generate_qr_svg,
    render_qr_bundle,
)


def test_wcag_contrast_ratios_exceed_aaa() -> None:
    assert contrast_ratio(QR_INK_HEX, QR_BG_HEX) >= 15.0
    assert contrast_ratio(QR_CAPTION_HEX, QR_BG_HEX) >= 12.0
    # Legacy #999999 on white was only 2.85:1 — verify our math flags it accurately
    assert contrast_ratio("#999999", "#FFFFFF") < 3.0


def test_low_contrast_qr_is_refused() -> None:
    with pytest.raises(ValueError, match="contrast"):
        generate_qr_png_bytes(
            "https://example.com",
            QRRenderOptions(ink_color="#999999", bg_color="#FFFFFF"),
        )


def test_png_and_svg_bundle_render_with_and_without_caption() -> None:
    with_cap = render_qr_bundle(
        "https://drive.google.com/file/d/abc123/view?usp=sharing",
        QRRenderOptions(caption="Договір_2026.pdf", show_caption=True, error_correction="H"),
    )
    without_cap = render_qr_bundle(
        "https://drive.google.com/file/d/abc123/view?usp=sharing",
        QRRenderOptions(caption="Договір_2026.pdf", show_caption=False, error_correction="H"),
    )

    assert with_cap.height > without_cap.height
    assert with_cap.width == without_cap.width
    assert with_cap.data_uri.startswith("data:image/png;base64,")

    img = Image.open(BytesIO(with_cap.png_bytes))
    assert img.size == (with_cap.width, with_cap.height)
    assert img.mode == "RGB"
    # Corners must be crisp white quiet zone
    assert img.getpixel((0, 0)) == (255, 255, 255)


def test_svg_is_valid_xml_and_escapes_special_chars() -> None:
    svg = generate_qr_svg(
        "https://example.com?a=1&b=2",
        QRRenderOptions(caption='<script>alert("xss")</script> & \x01\x0b menu', show_caption=True),
    )
    assert "<script>" not in svg
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert any(el.tag.endswith("path") for el in root)
    assert any(el.tag.endswith("text") for el in root)


def test_dark_bg_caption_and_strict_hex_validation() -> None:
    svg = generate_qr_svg(
        "https://example.com",
        QRRenderOptions(caption="Dark Mode QR", ink_color="#FFFFFF", bg_color="#0F172A"),
    )
    # Must NOT use dark #1E293B caption on dark #0F172A background!
    assert 'fill="#FFFFFF"' in svg
    ET.fromstring(svg)

    with pytest.raises(ValueError, match="#RRGGBB"):
        generate_qr_png_bytes("https://example.com", QRRenderOptions(ink_color="000000", bg_color="#FFFFFF"))
