"""Vector sample labels and final-output decoding for the local QR tool."""

import numpy as np
import pymupdf
from qrcode import QRCode
from qrcode.constants import ERROR_CORRECT_H
from qrcode.util import pattern_position

from qr.decoder import decode_qr
from ..qr_contract import canonical_payload

TEST_HOSTNAME = "qr.example.test"
PT_PER_MM = 72 / 25.4
ROWS, COLUMNS = 7, 6
QR_MM = 30
MARGIN_MM = 10

# A base, two shoulder links and an open gripper. Coordinates use a 10-unit box.
ARM = ('<path d="M2 8.5h4M4 8.5V7l-2-2 4-2 1.5 1.5'
       'M7.5 4.5l1.2-.4M7.5 4.5l-.4 1.2" fill="none" stroke="#000" '
       'stroke-width="1.2" stroke-linejoin="round" stroke-linecap="round"/>')


class LabelDecodeError(ValueError):
    pass


def qr_svg(identifier: str, *, branded: bool = True) -> bytes:
    payload = canonical_payload(TEST_HOSTNAME, identifier)
    code = QRCode(error_correction=ERROR_CORRECT_H, border=4)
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
        base = (f'<svg xmlns="http://www.w3.org/2000/svg" width="30mm" height="30mm" '
                f'viewBox="0 0 {size} {size}"><rect width="{size}" height="{size}" fill="#fff"/>'
                f'<path d="{modules}" fill="#000"/>')
        for logo in logos:
            svg = (base + logo + "</svg>").encode("ascii")
            with pymupdf.open(stream=svg, filetype="svg") as source:
                with pymupdf.open(stream=source.convert_to_pdf(), filetype="pdf") as rendered:
                    if decode_page(rendered[0]) == payload:
                        return svg
    raise LabelDecodeError(identifier)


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
    return decode_qr(pixels)


def mm_rect(x, y, width, height):
    return pymupdf.Rect(x * PT_PER_MM, y * PT_PER_MM, (x + width) * PT_PER_MM, (y + height) * PT_PER_MM)


def sku_caption(sku, font, max_width):
    lines = []
    line = ""
    caption = "SKU " + "".join(char if char.isprintable() else ascii(char)[1:-1] for char in sku)
    for char in caption + " · KILO-ARM TEST":
        if font.text_length(line + char, fontsize=6) > max_width:
            lines.append(line.rstrip())
            line = ""
        line += char
    return [*lines, line.strip()]


def print_pdf(labels: list[tuple[str, str]]) -> bytes:
    cell_w = (210 - 2 * MARGIN_MM) / COLUMNS
    font = pymupdf.Font("helv")
    captions = [sku_caption(sku, font, (cell_w - 3) * PT_PER_MM) for _, sku in labels]
    max_lines = max(map(len, captions))
    rows = min(ROWS, int((297 - 2 * MARGIN_MM) / (39.4 + (max_lines - 1) * 3)))
    cell_h = (297 - 2 * MARGIN_MM) / rows
    placements = []
    with pymupdf.open() as document:
        for index, ((identifier, _), caption) in enumerate(zip(labels, captions)):
            page_number, slot = divmod(index, rows * COLUMNS)
            if slot == 0:
                document.new_page(width=210 * PT_PER_MM, height=297 * PT_PER_MM)
            page = document[page_number]
            row, col = divmod(slot, COLUMNS)
            left, top = MARGIN_MM + col * cell_w, MARGIN_MM + row * cell_h
            rect = mm_rect(left + (cell_w - QR_MM) / 2, top + 1.5, QR_MM, QR_MM)
            with pymupdf.open(stream=qr_svg(identifier), filetype="svg") as svg:
                with pymupdf.open(stream=svg.convert_to_pdf(), filetype="pdf") as vector_label:
                    page.show_pdf_page(rect, vector_label, 0)
            page.draw_rect(mm_rect(left, top, cell_w, cell_h), color=(.6, .6, .6), width=.3)
            center = (left + cell_w / 2) * PT_PER_MM
            writer = pymupdf.TextWriter(page.rect)
            lines = [(identifier, 35, 7)]
            lines.extend((line, 38.5 + offset * 3, 6) for offset, line in enumerate(caption))
            for text, baseline, size in lines:
                x = center - font.text_length(text, fontsize=size) / 2
                writer.append((x, (top + baseline) * PT_PER_MM), text, font=font, fontsize=size)
            writer.write_text(page)
            placements.append((page_number, rect, identifier))
        pdf = document.tobytes(garbage=4, deflate=True)
    with pymupdf.open(stream=pdf, filetype="pdf") as rendered:
        for page_number, rect, identifier in placements:
            if decode_page(rendered[page_number], rect) != canonical_payload(TEST_HOSTNAME, identifier):
                raise LabelDecodeError(identifier)
    return pdf
