"""Generate the Phase 4A A4 physical QR test sheet PDF and qr_real/labels.json template.

Uses strictly isolated non-production test identities on TEST_HOSTNAME (qr.example.test):
PKG-TEST4A000001 .. PKG-TEST4A000012 (never registered in PostgreSQL, never kiloarm.qd.je).
Covers all 12 combinations:
  - size_mm: 30, 40, 50
  - ecc: M, Q (the 2 best ECC candidates from tests/fixtures/qr_print/)
  - branded (logo): False (OFF), True (ON)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import pymupdf

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.qr_contract import canonical_payload
from backend.app.services.qr_print import (
    A4_HEIGHT_MM,
    A4_WIDTH_MM,
    LabelDecodeError,
    MARGIN_MM,
    PT_PER_MM,
    TEST_HOSTNAME,
    decode_page,
    mm_rect,
    qr_metrics,
    qr_svg,
)

SIZES_MM = (30, 40, 50)
CANDIDATE_ECCS = ("M", "Q")
LOGO_STATES = (False, True)


def _draw_scale_bar(page, font, x_mm: float, y_mm: float, length_mm: float = 100.0) -> None:
    """Draw a 100 mm calibration ruler so operators can verify 100% print scale."""
    x0, y0 = x_mm * PT_PER_MM, y_mm * PT_PER_MM
    x1 = (x_mm + length_mm) * PT_PER_MM
    page.draw_line((x0, y0), (x1, y0), color=(0, 0, 0), width=0.8)
    for tick in range(0, int(length_mm) + 1, 10):
        tx = (x_mm + tick) * PT_PER_MM
        th = (3.5 if tick % 50 == 0 else 2.0) * PT_PER_MM
        page.draw_line((tx, y0 - th / 2), (tx, y0 + th / 2), color=(0, 0, 0), width=0.6)
    writer = pymupdf.TextWriter(page.rect)
    label = f"100 mm scale check (measure with ruler — print at 100% / Actual size)"
    writer.append((x1 + 3 * PT_PER_MM, y0 + 1.2 * PT_PER_MM), label, font=font, fontsize=7)
    writer.write_text(page)


def generate_test_sheet(
    pdf_path: Path,
    labels_json_path: Path,
    *,
    preview_dir: Path | None = None,
) -> dict:
    combos = []
    idx = 0
    for size_mm in SIZES_MM:
        for ecc in CANDIDATE_ECCS:
            for branded in LOGO_STATES:
                idx += 1
                pid = f"PKG-TEST4A{idx:06d}"
                metrics = qr_metrics(pid, size_mm=size_mm, ecc=ecc, hostname=TEST_HOSTNAME)
                combos.append({
                    "public_id": pid,
                    "size_mm": size_mm,
                    "ecc": ecc,
                    "branded": branded,
                    "metrics": metrics,
                })

    font = pymupdf.Font("helv")
    placements = []
    with pymupdf.open() as doc:
        page = doc.new_page(width=A4_WIDTH_MM * PT_PER_MM, height=A4_HEIGHT_MM * PT_PER_MM)

        # Header
        hw = pymupdf.TextWriter(page.rect)
        hw.append((MARGIN_MM * PT_PER_MM, (MARGIN_MM + 5) * PT_PER_MM),
                  "Kilo-Arm Phase 4A — Physical QR Test Sheet (NON-PRODUCTION)",
                  font=font, fontsize=11)
        hw.append((MARGIN_MM * PT_PER_MM, (MARGIN_MM + 10) * PT_PER_MM),
                  f"Host: {TEST_HOSTNAME} (isolated test namespace, never production)  |  ECC candidates: M, Q  |  Logo: OFF / ON  |  Sizes: 30 / 40 / 50 mm",
                  font=font, fontsize=7.5)
        hw.write_text(page)

        _draw_scale_bar(page, font, MARGIN_MM, MARGIN_MM + 16, 100.0)

        # Three clean horizontal rows: Row 0 = 30mm (4 cols), Row 1 = 40mm (4 cols), Row 2 = 50mm (4 cols).
        # At 4 columns in 190mm width, each column is 47.5mm -> wait: 50mm labels need 3+ cols or 2 pages!
        # Put 30mm + 40mm on page 1 (4 cols x 47.5mm fits 30mm & 40mm easily with generous margins),
        # and 50mm on page 2 (2x2 grid -> 95mm cell width, HUGE quiet/cutting clearance).
        row_configs = [
            (0, 30, MARGIN_MM + 24, 4, 47.5, 48.0),
            (0, 40, MARGIN_MM + 86, 4, 47.5, 58.0),
        ]
        doc.new_page(width=A4_WIDTH_MM * PT_PER_MM, height=A4_HEIGHT_MM * PT_PER_MM)
        page2 = doc[1]
        hw2 = pymupdf.TextWriter(page2.rect)
        hw2.append((MARGIN_MM * PT_PER_MM, (MARGIN_MM + 5) * PT_PER_MM),
                   "Kilo-Arm Phase 4A — Physical QR Test Sheet (Page 2/2: 50 mm labels)",
                   font=font, fontsize=11)
        hw2.append((MARGIN_MM * PT_PER_MM, (MARGIN_MM + 10) * PT_PER_MM),
                   f"Host: {TEST_HOSTNAME}  |  Print A4 at 100% / Actual size  |  Photograph with cam2 for Phase 4B",
                   font=font, fontsize=7.5)
        hw2.write_text(page2)
        _draw_scale_bar(page2, font, MARGIN_MM, MARGIN_MM + 16, 100.0)

        # Place 30 mm (row 0) and 40 mm (row 1) on page 1
        for pno, size_mm, top_y, cols, cell_w, cell_h in row_configs:
            p = doc[pno]
            group = [c for c in combos if c["size_mm"] == size_mm]
            sw = pymupdf.TextWriter(p.rect)
            sw.append((MARGIN_MM * PT_PER_MM, (top_y - 2) * PT_PER_MM),
                      f"Size preset: {size_mm} x {size_mm} mm (incl. 4-module quiet zone)",
                      font=font, fontsize=8.5)
            sw.write_text(p)
            for col_i, c in enumerate(group):
                left = MARGIN_MM + col_i * cell_w
                qr_rect = mm_rect(left + (cell_w - size_mm) / 2, top_y + 2.5, size_mm, size_mm)
                svg_bytes = qr_svg(
                    c["public_id"],
                    branded=c["branded"],
                    size_mm=size_mm,
                    ecc=c["ecc"],
                    hostname=TEST_HOSTNAME,
                )
                with pymupdf.open(stream=svg_bytes, filetype="svg") as svg_doc:
                    with pymupdf.open(stream=svg_doc.convert_to_pdf(), filetype="pdf") as vec:
                        p.show_pdf_page(qr_rect, vec, 0)
                p.draw_rect(mm_rect(left, top_y, cell_w, cell_h), color=(0.6, 0.6, 0.6), width=0.3)
                center = (left + cell_w / 2) * PT_PER_MM
                m = c["metrics"]
                logo_lbl = "Logo ON" if c["branded"] else "Logo OFF"
                lines = [
                    (c["public_id"], top_y + 2.5 + size_mm + 4.0, 7.0),
                    (f"{size_mm}mm · ECC-{c['ecc']} · {logo_lbl}", top_y + 2.5 + size_mm + 7.5, 6.5),
                    (f"V{m['qr_version']} {m['modules_count']}x{m['modules_count']} · {m['module_mm']:.3f}mm/mod · {TEST_HOSTNAME}", top_y + 2.5 + size_mm + 10.6, 5.2),
                ]
                tw = pymupdf.TextWriter(p.rect)
                for txt, by, fsz in lines:
                    tw.append((center - font.text_length(txt, fontsize=fsz) / 2, by * PT_PER_MM), txt, font=font, fontsize=fsz)
                tw.write_text(p)
                placements.append((pno, qr_rect, c["public_id"]))

        # Place 50 mm labels in a spacious 2x2 grid on page 2
        page2 = doc[1]
        group50 = [c for c in combos if c["size_mm"] == 50]
        cell_w50, cell_h50 = 95.0, 76.0
        start_y50 = MARGIN_MM + 28
        sw50 = pymupdf.TextWriter(page2.rect)
        sw50.append((MARGIN_MM * PT_PER_MM, (start_y50 - 2) * PT_PER_MM),
                    "Size preset: 50 x 50 mm (incl. 4-module quiet zone)",
                    font=font, fontsize=8.5)
        sw50.write_text(page2)
        for i, c in enumerate(group50):
            r, col_i = divmod(i, 2)
            left = MARGIN_MM + col_i * cell_w50
            top_y = start_y50 + r * (cell_h50 + 4.0)
            qr_rect = mm_rect(left + (cell_w50 - 50) / 2, top_y + 4.0, 50, 50)
            svg_bytes = qr_svg(
                c["public_id"],
                branded=c["branded"],
                size_mm=50,
                ecc=c["ecc"],
                hostname=TEST_HOSTNAME,
            )
            with pymupdf.open(stream=svg_bytes, filetype="svg") as svg_doc:
                with pymupdf.open(stream=svg_doc.convert_to_pdf(), filetype="pdf") as vec:
                    page2.show_pdf_page(qr_rect, vec, 0)
            page2.draw_rect(mm_rect(left, top_y, cell_w50, cell_h50), color=(0.6, 0.6, 0.6), width=0.3)
            center = (left + cell_w50 / 2) * PT_PER_MM
            m = c["metrics"]
            logo_lbl = "Logo ON" if c["branded"] else "Logo OFF"
            lines = [
                (c["public_id"], top_y + 59.0, 8.5),
                (f"50mm · ECC-{c['ecc']} · {logo_lbl}", top_y + 63.5, 7.5),
                (f"V{m['qr_version']} {m['modules_count']}x{m['modules_count']} · {m['module_mm']:.3f}mm/mod · QZ {m['quiet_zone_mm']:.2f}mm · {TEST_HOSTNAME}", top_y + 67.5, 6.0),
            ]
            tw = pymupdf.TextWriter(page2.rect)
            for txt, by, fsz in lines:
                tw.append((center - font.text_length(txt, fontsize=fsz) / 2, by * PT_PER_MM), txt, font=font, fontsize=fsz)
            tw.write_text(page2)
            placements.append((1, qr_rect, c["public_id"]))

        # Footer note on page 1 (two short lines so nothing clips at the right margin)
        page1 = doc[0]
        fw = pymupdf.TextWriter(page1.rect)
        fw.append((MARGIN_MM * PT_PER_MM, 278 * PT_PER_MM),
                  "Instructions: Print on A4 at 100% scale (turn off Fit to Page). Verify the 100 mm ruler above.",
                  font=font, fontsize=7)
        fw.append((MARGIN_MM * PT_PER_MM, 282.5 * PT_PER_MM),
                  "Photograph each label with cam2 webcam and save into tests/fixtures/qr_real/ named with the test ID (e.g. PKG-TEST4A000001_front.jpg).",
                  font=font, fontsize=7)
        fw.write_text(page1)

        pdf_bytes = doc.tobytes(garbage=4, deflate=True)

    # 300 DPI PDF raster decode self-check on every single placed label
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as rendered:
        assert len(rendered) == 2
        for pno in range(2):
            assert rendered[pno].get_images() == [], f"Unexpected raster image on page {pno + 1}"
        for pno, rect, pid in placements:
            expected = canonical_payload(TEST_HOSTNAME, pid)
            got = decode_page(rendered[pno], rect, dpi=300)
            if got != expected:
                raise LabelDecodeError(f"300 DPI self-check failed for {pid}: got {got!r}")
        if preview_dir is not None:
            preview_dir.mkdir(parents=True, exist_ok=True)
            for pno in range(2):
                pix = rendered[pno].get_pixmap(dpi=150)
                pix.save(str(preview_dir / f"kilo-arm-phase4a-physical-test-sheet-p{pno + 1}.png"))

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(pdf_bytes)

    by_test_id = {}
    for c in combos:
        m = c["metrics"]
        by_test_id[c["public_id"]] = {
            "expected_status": "VALID_QR",
            "expected_payload": m["payload"],
            "hostname": TEST_HOSTNAME,
            "public_id": c["public_id"],
            "size_mm": c["size_mm"],
            "ecc": c["ecc"],
            "branded": c["branded"],
            "qr_version": m["qr_version"],
            "modules_count": m["modules_count"],
            "module_mm": m["module_mm"],
            "quiet_zone_mm": m["quiet_zone_mm"],
            "non_production": True,
        }

    labels_template = {
        "_comment": (
            "Phase 4A physical test sheet template. Save cam2 webcam photos in this directory "
            "with the test ID in the filename (e.g. PKG-TEST4A000001_640x480.jpg). "
            "tools/qr_benchmark.py matches by exact filename first, then by 'by_test_id' substring."
        ),
        "hostname": TEST_HOSTNAME,
        "non_production": True,
        "by_test_id": by_test_id,
    }
    labels_json_path.parent.mkdir(parents=True, exist_ok=True)
    labels_json_path.write_text(json.dumps(labels_template, indent=2) + "\n", encoding="utf-8")

    return {
        "pdf_path": str(pdf_path),
        "labels_json_path": str(labels_json_path),
        "pages": 2,
        "label_count": len(combos),
        "hostname": TEST_HOSTNAME,
        "ecc_candidates": list(CANDIDATE_ECCS),
        "sizes_mm": list(SIZES_MM),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Phase 4A A4 physical QR test sheet PDF and labels.json.")
    parser.add_argument("--out-pdf", type=Path, default=Path("dist/kilo-arm-phase4a-physical-test-sheet-a4.pdf"))
    parser.add_argument("--labels-json", type=Path, default=Path("tests/fixtures/qr_real/labels.json"))
    parser.add_argument("--preview-dir", type=Path, default=Path("dist"))
    args = parser.parse_args()
    info = generate_test_sheet(args.out_pdf, args.labels_json, preview_dir=args.preview_dir)
    print(json.dumps(info, indent=2))


if __name__ == "__main__":
    main()
