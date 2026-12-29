"""High-contrast PNG and pure-vector SVG QR code generation engine.

Preserves the full ISO/IEC 18004 4-module quiet zone around QR modules, strips
XML-illegal control characters from captions, validates strict #RRGGBB hex
colors, and enforces WCAG >=7:1 scanning contrast and >=12:1 default ink/caption
contrast.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from html import escape
from io import BytesIO
import re
from typing import Any, Literal

import qrcode
from PIL import Image, ImageDraw, ImageFont

ErrorLevel = Literal["M", "Q", "H"]

ERROR_LEVELS: dict[str, int] = {
    "M": qrcode.constants.ERROR_CORRECT_M,
    "Q": qrcode.constants.ERROR_CORRECT_Q,
    "H": qrcode.constants.ERROR_CORRECT_H,
}

QR_INK_HEX = "#0F172A"
QR_BG_HEX = "#FFFFFF"
QR_CAPTION_HEX = "#1E293B"

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_XML_ILLEGAL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_FONT_CANDIDATES = (
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
)


@dataclass(frozen=True)
class QRRenderOptions:
    """Configuration for rendering a QR code."""

    caption: str = ""
    show_caption: bool = True
    error_correction: ErrorLevel = "H"
    box_size: int = 12
    border: int = 4
    ink_color: str = QR_INK_HEX
    bg_color: str = QR_BG_HEX


@dataclass(frozen=True)
class QRResult:
    """Rendered PNG bytes, SVG markup, preview data URI, and dimensions."""

    png_bytes: bytes
    svg_text: str
    data_uri: str
    width: int
    height: int
    module_count: int


def _validate_hex_color(color: str) -> str:
    if not isinstance(color, str) or not _HEX_COLOR_RE.match(color.strip()):
        raise ValueError(f"Expected strict #RRGGBB hex color, got {color!r}")
    return color.strip()


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    cleaned = _validate_hex_color(color)[1:]
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    channels = []
    for channel in rgb:
        srgb = channel / 255.0
        channels.append(
            srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4
        )
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(hex_fg: str, hex_bg: str) -> float:
    """Compute WCAG 2.1 contrast ratio between two strict #RRGGBB hex colors."""
    lum1 = _relative_luminance(_hex_to_rgb(hex_fg))
    lum2 = _relative_luminance(_hex_to_rgb(hex_bg))
    lighter, darker = (lum1, lum2) if lum1 >= lum2 else (lum2, lum1)
    return (lighter + 0.05) / (darker + 0.05)


def _sanitize_caption(text: str) -> str:
    if not isinstance(text, str):
        return ""
    cleaned = _XML_ILLEGAL_CHARS.sub("", text)
    return " ".join(cleaned.split())


def _resolve_caption_color(opts: QRRenderOptions) -> str:
    """Pick a caption color guaranteed to have >= 7:1 contrast against opts.bg_color."""
    if contrast_ratio(QR_CAPTION_HEX, opts.bg_color) >= 7.0:
        return QR_CAPTION_HEX
    return opts.ink_color


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _build_qr_matrix(data: str, error_correction: str) -> list[list[bool]]:
    if not isinstance(data, str) or not data.strip():
        raise ValueError("QR data must be a non-empty string")
    if error_correction not in ERROR_LEVELS:
        raise ValueError(f"Unsupported error correction level: {error_correction!r}")
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_LEVELS[error_correction],
        box_size=1,
        border=0,
    )
    qr.add_data(data)
    qr.make(fit=True)
    return qr.get_matrix()


def _truncate_caption(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> str:
    cleaned = _sanitize_caption(text)
    if draw.textlength(cleaned, font=font) <= max_width:
        return cleaned
    ellipsis = "…"
    lo, hi = 0, len(cleaned)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(cleaned[:mid] + ellipsis, font=font) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return (cleaned[:lo].rstrip() + ellipsis) if lo > 0 else ellipsis


def _validate_render_options(opts: QRRenderOptions) -> tuple[str, str]:
    if opts.box_size < 4 or opts.box_size > 32:
        raise ValueError("box_size must be between 4 and 32")
    if opts.border < 4 or opts.border > 10:
        raise ValueError("border must be at least 4 modules (ISO/IEC 18004 quiet zone) and at most 10")
    ink = _validate_hex_color(opts.ink_color)
    bg = _validate_hex_color(opts.bg_color)
    if contrast_ratio(ink, bg) < 7.0:
        raise ValueError("QR ink/background contrast must be at least 7:1 for reliable scanning")
    return ink, bg


def generate_qr_image(data: str, options: QRRenderOptions | None = None) -> tuple[Image.Image, int]:
    """Render a crisp PIL RGB image of the QR code preserving the full quiet zone."""
    opts = options or QRRenderOptions()
    ink_color, bg_color = _validate_render_options(opts)

    matrix = _build_qr_matrix(data, opts.error_correction)
    modules = len(matrix)
    qr_size = (modules + opts.border * 2) * opts.box_size

    caption = _sanitize_caption(opts.caption) if opts.show_caption else ""
    font_size = max(16, min(26, qr_size // 24))
    caption_band = (font_size + 32) if caption else 0

    img = Image.new("RGB", (qr_size, qr_size + caption_band), bg_color)
    draw = ImageDraw.Draw(img)

    offset = opts.border * opts.box_size
    bs = opts.box_size
    for row_idx, row in enumerate(matrix):
        y0 = offset + row_idx * bs
        y1 = y0 + bs - 1
        for col_idx, filled in enumerate(row):
            if filled:
                x0 = offset + col_idx * bs
                draw.rectangle((x0, y0, x0 + bs - 1, y1), fill=ink_color)

    if caption:
        font = _load_font(font_size)
        max_w = qr_size - offset * 2
        fitted = _truncate_caption(draw, caption, font, max(80, max_w))
        bbox = draw.textbbox((0, 0), fitted, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        tx = (qr_size - text_w) // 2
        # Place strictly below qr_size so the 4-module bottom quiet zone is 100% preserved
        ty = qr_size + max(4, (caption_band - text_h) // 2 - bbox[1])
        caption_color = _resolve_caption_color(opts)
        draw.text((tx, ty), fitted, fill=caption_color, font=font)

    return img, modules


def generate_qr_png_bytes(data: str, options: QRRenderOptions | None = None) -> bytes:
    """Return PNG-encoded bytes for a QR code."""
    img, _ = generate_qr_image(data, options)
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def generate_qr_svg(data: str, options: QRRenderOptions | None = None) -> str:
    """Generate a crisp, XML-valid vector SVG QR code (infinite print resolution)."""
    opts = options or QRRenderOptions()
    ink_color, bg_color = _validate_render_options(opts)

    matrix = _build_qr_matrix(data, opts.error_correction)
    modules = len(matrix)
    cell = opts.box_size
    pad = opts.border * cell
    qr_size = (modules + opts.border * 2) * cell

    caption = _sanitize_caption(opts.caption) if opts.show_caption else ""
    if len(caption) > 46:
        caption = caption[:45].rstrip() + "…"
    font_size = max(16, min(24, qr_size // 26))
    caption_band = (font_size + 32) if caption else 0
    total_h = qr_size + caption_band

    path_parts: list[str] = []
    for r, row in enumerate(matrix):
        y = pad + r * cell
        c = 0
        while c < modules:
            if row[c]:
                start = c
                while c < modules and row[c]:
                    c += 1
                w = (c - start) * cell
                x = pad + start * cell
                path_parts.append(f"M{x} {y}h{w}v{cell}h-{w}z")
            else:
                c += 1

    caption_el = ""
    if caption:
        text_y = qr_size + (caption_band // 2) + (font_size // 3)
        caption_color = _resolve_caption_color(opts)
        caption_el = (
            f'  <text x="{qr_size // 2}" y="{text_y}" '
            f'text-anchor="middle" fill="{caption_color}" '
            f'font-family="-apple-system, BlinkMacSystemFont, Helvetica Neue, Arial, sans-serif" '
            f'font-size="{font_size}" font-weight="500">{escape(caption)}</text>\n'
        )

    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {qr_size} {total_h}" '
        f'width="{qr_size}" height="{total_h}" role="img" aria-label="QR code">\n'
        f'  <rect width="{qr_size}" height="{total_h}" fill="{bg_color}"/>\n'
        f'  <path d="{"".join(path_parts)}" fill="{ink_color}" shape-rendering="crispEdges"/>\n'
        f"{caption_el}"
        f"</svg>\n"
    )


def render_qr_bundle(data: str, options: QRRenderOptions | None = None) -> QRResult:
    """Render both PNG bytes, vector SVG text, and a base64 preview data URI."""
    img, modules = generate_qr_image(data, options)
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()
    svg_text = generate_qr_svg(data, options)
    data_uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
    return QRResult(
        png_bytes=png_bytes,
        svg_text=svg_text,
        data_uri=data_uri,
        width=img.width,
        height=img.height,
        module_count=modules,
    )
