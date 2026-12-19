"""Print-ready PNG previews for the offline milestone."""

from io import BytesIO

from PIL import Image, ImageDraw, ImageFont
from qrcode import QRCode
from qrcode.constants import ERROR_CORRECT_H, ERROR_CORRECT_M, ERROR_CORRECT_Q

from ..qr_contract import canonical_payload

ECC_LEVELS = {
    "M": ERROR_CORRECT_M,
    "Q": ERROR_CORRECT_Q,
    "H": ERROR_CORRECT_H,
}
MIN_QUIET_ZONE_MODULES = 4
PRESET_SIZES_MM = (30, 40, 50)


def render_label(
    hostname: str,
    public_id: str,
    *,
    ecc: str | None = None,
    size_mm: int | None = None,
    border: int = MIN_QUIET_ZONE_MODULES,
    dpi: int = 300,
    branded: bool = False,
) -> bytes:
    """Render a lossless PNG QR label.

    Default arguments preserve byte-for-byte legacy output (ERROR_CORRECT_M,
    box_size=8, border=4, logo OFF). Passing size_mm (30/40/50) selects an
    exact integer box_size near the target physical size at `dpi` with zero
    interpolation or anti-aliasing artifacts.
    """
    if border < MIN_QUIET_ZONE_MODULES:
        raise ValueError(f"Quiet zone border must be >= {MIN_QUIET_ZONE_MODULES} modules, got {border!r}")
    if branded:
        raise ValueError("Use qr_print.qr_svg(..., branded=True) for vector branded labels.")
    if ecc is None:
        ecc_const = ERROR_CORRECT_M
    else:
        key = str(ecc).upper()
        if key not in ECC_LEVELS:
            raise ValueError(f"Unsupported ECC level {ecc!r}. Expected one of {tuple(ECC_LEVELS)}")
        ecc_const = ECC_LEVELS[key]

    code = QRCode(error_correction=ecc_const, box_size=8, border=border)
    code.add_data(canonical_payload(hostname, public_id))
    code.make()
    if size_mm is not None:
        if int(size_mm) not in PRESET_SIZES_MM:
            raise ValueError(f"Unsupported label size {size_mm!r} mm. Expected one of {PRESET_SIZES_MM}")
        target_px = (int(size_mm) / 25.4) * float(dpi)
        total_modules = int(code.modules_count) + 2 * int(border)
        code.box_size = max(1, int(round(target_px / total_modules)))
    matrix = code.make_image(fill_color="black", back_color="white").get_image().convert("L")

    label = Image.new("L", (matrix.width, matrix.height + 64), 255)
    label.paste(matrix, (0, 0))
    draw = ImageDraw.Draw(label)
    font = ImageFont.load_default(size=20)
    center = matrix.width // 2
    draw.text((center, matrix.height + 13), public_id, fill=0, font=font, anchor="mm")
    draw.text((center, matrix.height + 43), "OFFLINE SAMPLE", fill=0, font=font, anchor="mm")
    output = BytesIO()
    if size_mm is not None:
        label.save(output, format="PNG", dpi=(dpi, dpi))
    else:
        label.save(output, format="PNG")
    return output.getvalue()
