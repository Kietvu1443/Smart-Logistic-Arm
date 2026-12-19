"""Vector sample labels and final-output decoding for the local QR tool."""

import numpy as np
import pymupdf
from qrcode import QRCode
from qrcode.constants import ERROR_CORRECT_H, ERROR_CORRECT_M, ERROR_CORRECT_Q
from qrcode.util import pattern_position

from qr.decoder import decode_qr
from ..qr_contract import canonical_payload

TEST_HOSTNAME = "qr.example.test"
PT_PER_MM = 72 / 25.4
ROWS, COLUMNS = 7, 6
QR_MM = 30
MARGIN_MM = 10
A4_WIDTH_MM = 210
A4_HEIGHT_MM = 297
MIN_QUIET_ZONE_MODULES = 4
DEFAULT_NEW_LABEL_BRANDED = False

ECC_LEVELS = {
    "M": ERROR_CORRECT_M,
    "Q": ERROR_CORRECT_Q,
    "H": ERROR_CORRECT_H,
}

# Calculated from A4 printable area (190 x 277 mm) keeping quiet zone >= 4 modules,
# cutting guide margins, crisp human-readable ID, and wrapped SKU/caption clearance.
# Note: 4x6=24 at 40mm (cell_h=46.17mm) and 3x5=15 at 50mm (cell_h=55.40mm) leave
# only ~4-5mm below the QR symbol, crowding/clipping ID + caption lines.
LABEL_PRESETS = {
    30: {
        "qr_mm": 30,
        "columns": 6,
        "max_rows": 7,  # 42 labels / page (legacy compatible)
        "qr_top_mm": 1.5,
        "id_baseline_mm": 35.0,
        "id_font_pt": 7.0,
        "caption_baseline_mm": 38.5,
        "caption_font_pt": 6.0,
        "caption_line_step_mm": 3.0,
        "min_cell_h_mm": 39.4,
    },
    40: {
        "qr_mm": 40,
        "columns": 4,
        "max_rows": 5,  # 20 labels / page
        "qr_top_mm": 2.0,
        "id_baseline_mm": 46.0,
        "id_font_pt": 8.0,
        "caption_baseline_mm": 49.8,
        "caption_font_pt": 6.5,
        "caption_line_step_mm": 3.2,
        "min_cell_h_mm": 51.0,
    },
    50: {
        "qr_mm": 50,
        "columns": 3,
        "max_rows": 4,  # 12 labels / page
        "qr_top_mm": 2.5,
        "id_baseline_mm": 57.0,
        "id_font_pt": 8.5,
        "caption_baseline_mm": 61.0,
        "caption_font_pt": 7.0,
        "caption_line_step_mm": 3.4,
        "min_cell_h_mm": 63.0,
    },
}

# A base, two shoulder links and an open gripper. Coordinates use a 10-unit box.
ARM = ('<path d="M2 8.5h4M4 8.5V7l-2-2 4-2 1.5 1.5'
       'M7.5 4.5l1.2-.4M7.5 4.5l-.4 1.2" fill="none" stroke="#000" '
       'stroke-width="1.2" stroke-linejoin="round" stroke-linecap="round"/>')


class LabelDecodeError(ValueError):
    pass


def _resolve_ecc(ecc: str) -> tuple[str, int]:
    key = str(ecc).upper()
    if key not in ECC_LEVELS:
        raise ValueError(f"Unsupported ECC level {ecc!r}. Expected one of {tuple(ECC_LEVELS)}")
    return key, ECC_LEVELS[key]


def _resolve_preset(size_mm: int) -> dict:
    size = int(size_mm)
    if size not in LABEL_PRESETS:
        raise ValueError(f"Unsupported label size {size_mm!r} mm. Expected one of {tuple(LABEL_PRESETS)}")
    return LABEL_PRESETS[size]


def _validate_border(border: int) -> int:
    b = int(border)
    if b < MIN_QUIET_ZONE_MODULES:
        raise ValueError(f"Quiet zone border must be >= {MIN_QUIET_ZONE_MODULES} modules, got {border!r}")
    return b


def qr_metrics(
    identifier: str,
    *,
    size_mm: int = QR_MM,
    ecc: str = "H",
    border: int = MIN_QUIET_ZONE_MODULES,
    hostname: str = TEST_HOSTNAME,
) -> dict:
    """Return QR symbol version, module count, and physical mm dimensions for a preset."""
    preset = _resolve_preset(size_mm)
    ecc_key, ecc_const = _resolve_ecc(ecc)
    qz = _validate_border(border)
    payload = canonical_payload(hostname, identifier)
    code = QRCode(error_correction=ecc_const, border=qz)
    code.add_data(payload)
    code.make()
    modules_count = int(code.modules_count)
    total_modules = modules_count + 2 * qz
    module_mm = preset["qr_mm"] / total_modules
    return {
        "identifier": identifier,
        "hostname": hostname,
        "payload": payload,
        "size_mm": preset["qr_mm"],
        "ecc": ecc_key,
        "qr_version": int(code.version),
        "modules_count": modules_count,
        "border": qz,
        "total_modules": total_modules,
        "module_mm": round(module_mm, 4),
        "symbol_mm": round(modules_count * module_mm, 3),
        "quiet_zone_mm": round(qz * module_mm, 3),
    }


def qr_svg(
    identifier: str,
    *,
    branded: bool = True,
    size_mm: int = QR_MM,
    ecc: str = "H",
    border: int = MIN_QUIET_ZONE_MODULES,
    hostname: str = TEST_HOSTNAME,
) -> bytes:
    """Render a vector SVG QR label.

    Default branded=True preserves legacy reprint appearance because Parcel has no
    historical label-style metadata. Use new_label_svg() for newly generated labels
    where the center logo defaults to OFF.
    """
    preset = _resolve_preset(size_mm)
    _, ecc_const = _resolve_ecc(ecc)
    qz = _validate_border(border)
    payload = canonical_payload(hostname, identifier)
    code = QRCode(error_correction=ecc_const, border=qz)
    code.add_data(payload)
    code.make()
    logos = logo_options(code) if branded else [""]
    for mask in (None, *range(8)):
        if mask is not None:
            code.mask_pattern = mask
            code.make(fit=False)
        matrix = code.get_matrix()
        size = len(matrix)
        modules = "".join(f"M{x} {y}h1v1h-1z" for y, row in enumerate(matrix)
                          for x, dark in enumerate(row) if dark)
        base = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{preset["qr_mm"]}mm" height="{preset["qr_mm"]}mm" '
                f'viewBox="0 0 {size} {size}" shape-rendering="crispEdges">'
                f'<rect width="{size}" height="{size}" fill="#fff"/>'
                f'<path d="{modules}" fill="#000"/>')
        for logo in logos:
            svg = (base + logo + "</svg>").encode("ascii")
            with pymupdf.open(stream=svg, filetype="svg") as source:
                with pymupdf.open(stream=source.convert_to_pdf(), filetype="pdf") as rendered:
                    if decode_page(rendered[0]) == payload:
                        return svg
    raise LabelDecodeError(identifier)


def new_label_svg(
    identifier: str,
    *,
    branded: bool = DEFAULT_NEW_LABEL_BRANDED,
    size_mm: int = QR_MM,
    ecc: str = "H",
    border: int = MIN_QUIET_ZONE_MODULES,
    hostname: str = TEST_HOSTNAME,
) -> bytes:
    """Render a newly generated vector SVG label (center logo defaults to OFF)."""
    return qr_svg(
        identifier,
        branded=branded,
        size_mm=size_mm,
        ecc=ecc,
        border=border,
        hostname=hostname,
    )


def logo_options(code):
    logos = []
    for width in (7, 5):
        start = (code.modules_count - width) // 2
        # A central box must miss the edge structures and all alignment footprints.
        if start < 9 or any(
            start - 2 <= y < start + width + 2 and start - 2 <= x < start + width + 2
            for y in pattern_position(code.version) for x in pattern_position(code.version)
        ):
            continue
        corner = start + code.border
        logos.append(f'<g transform="translate({corner} {corner}) scale({width / 10})">'
                     f'<rect width="10" height="10" fill="#fff"/>{ARM}</g>')
    return logos


def decode_page(page, rect=None, *, dpi=300):
    pixmap = page.get_pixmap(dpi=dpi, clip=rect, colorspace=pymupdf.csGRAY)
    pixels = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width)
    decoded = decode_qr(pixels)
    if not decoded and rect is not None:
        # Retry with a 1 pt (~0.35 mm) white margin so sub-pixel mm->px clip rounding
        # does not produce an off-square border that trips OpenCV's QRCodeDetector.
        padded = pymupdf.Rect(rect.x0 - 1, rect.y0 - 1, rect.x1 + 1, rect.y1 + 1) & page.rect
        pixmap = page.get_pixmap(dpi=dpi, clip=padded, colorspace=pymupdf.csGRAY)
        pixels = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width)
        decoded = decode_qr(pixels)
    return decoded


def mm_rect(x, y, width, height):
    return pymupdf.Rect(x * PT_PER_MM, y * PT_PER_MM, (x + width) * PT_PER_MM, (y + height) * PT_PER_MM)


def sku_caption(sku, font, max_width, *, fontsize: float = 6, suffix: str = " · KILO-ARM TEST"):
    lines = []
    line = ""
    caption = "SKU " + "".join(char if char.isprintable() else ascii(char)[1:-1] for char in sku)
    for char in caption + suffix:
        if font.text_length(line + char, fontsize=fontsize) > max_width:
            lines.append(line.rstrip())
            line = ""
        line += char
    return [*lines, line.strip()]


def _wrap_text(text: str, font, max_width: float, fontsize: float) -> list[str]:
    lines = []
    line = ""
    for char in text:
        if line and font.text_length(line + char, fontsize=fontsize) > max_width:
            lines.append(line.rstrip())
            line = ""
        line += char
    return [*lines, line.strip()] if line or not lines else lines


def print_pdf(
    labels: list[tuple[str, str]],
    *,
    branded: bool = True,
    size_mm: int = QR_MM,
    ecc: str = "H",
    border: int = MIN_QUIET_ZONE_MODULES,
    hostname: str = TEST_HOSTNAME,
    caption_mode: str = "sku",
) -> bytes:
    """Render an A4 vector PDF of QR labels and self-check every label at 300 DPI.

    Default branded=True preserves legacy reprint behavior (Parcel stores no historical
    label-style metadata). Use new_labels_pdf() for newly generated labels (logo OFF).
    """
    preset = _resolve_preset(size_mm)
    _resolve_ecc(ecc)
    qz = _validate_border(border)
    qr_mm = preset["qr_mm"]
    columns = preset["columns"]
    max_rows = preset["max_rows"]
    cap_font_pt = preset["caption_font_pt"]
    line_step_mm = preset["caption_line_step_mm"]
    cell_w = (A4_WIDTH_MM - 2 * MARGIN_MM) / columns
    font = pymupdf.Font("helv")
    max_text_w = (cell_w - 3) * PT_PER_MM
    if caption_mode == "raw":
        captions = [_wrap_text(text, font, max_text_w, cap_font_pt) for _, text in labels]
    else:
        captions = [sku_caption(sku, font, max_text_w, fontsize=cap_font_pt) for _, sku in labels]
    max_lines = max(map(len, captions)) if captions else 1
    rows = max(1, min(max_rows, int((A4_HEIGHT_MM - 2 * MARGIN_MM) / (preset["min_cell_h_mm"] + (max_lines - 1) * line_step_mm))))
    cell_h = (A4_HEIGHT_MM - 2 * MARGIN_MM) / rows
    placements = []
    with pymupdf.open() as document:
        for index, ((identifier, _), caption) in enumerate(zip(labels, captions)):
            page_number, slot = divmod(index, rows * columns)
            if slot == 0:
                document.new_page(width=A4_WIDTH_MM * PT_PER_MM, height=A4_HEIGHT_MM * PT_PER_MM)
            page = document[page_number]
            row, col = divmod(slot, columns)
            left, top = MARGIN_MM + col * cell_w, MARGIN_MM + row * cell_h
            rect = mm_rect(left + (cell_w - qr_mm) / 2, top + preset["qr_top_mm"], qr_mm, qr_mm)
            svg_bytes = qr_svg(identifier, branded=branded, size_mm=qr_mm, ecc=ecc, border=qz, hostname=hostname)
            with pymupdf.open(stream=svg_bytes, filetype="svg") as svg:
                with pymupdf.open(stream=svg.convert_to_pdf(), filetype="pdf") as vector_label:
                    page.show_pdf_page(rect, vector_label, 0)
            page.draw_rect(mm_rect(left, top, cell_w, cell_h), color=(.6, .6, .6), width=.3)
            center = (left + cell_w / 2) * PT_PER_MM
            writer = pymupdf.TextWriter(page.rect)
            lines = [(identifier, preset["id_baseline_mm"], preset["id_font_pt"])]
            lines.extend((line, preset["caption_baseline_mm"] + offset * line_step_mm, cap_font_pt) for offset, line in enumerate(caption))
            for text, baseline, size in lines:
                x = center - font.text_length(text, fontsize=size) / 2
                writer.append((x, (top + baseline) * PT_PER_MM), text, font=font, fontsize=size)
            writer.write_text(page)
            placements.append((page_number, rect, identifier))
        pdf = document.tobytes(garbage=4, deflate=True)
    with pymupdf.open(stream=pdf, filetype="pdf") as rendered:
        for page_number, rect, identifier in placements:
            if decode_page(rendered[page_number], rect) != canonical_payload(hostname, identifier):
                raise LabelDecodeError(identifier)
    return pdf


def new_labels_pdf(
    labels: list[tuple[str, str]],
    *,
    branded: bool = DEFAULT_NEW_LABEL_BRANDED,
    size_mm: int = QR_MM,
    ecc: str = "H",
    border: int = MIN_QUIET_ZONE_MODULES,
    hostname: str = TEST_HOSTNAME,
    caption_mode: str = "sku",
) -> bytes:
    """Render an A4 PDF for newly generated labels (center logo defaults to OFF)."""
    return print_pdf(
        labels,
        branded=branded,
        size_mm=size_mm,
        ecc=ecc,
        border=border,
        hostname=hostname,
        caption_mode=caption_mode,
    )
