"""Print-ready PNG previews for the offline milestone."""

from io import BytesIO

from PIL import Image, ImageDraw, ImageFont
from qrcode import QRCode
from qrcode.constants import ERROR_CORRECT_M

from ..qr_contract import canonical_payload


def render_label(hostname: str, public_id: str) -> bytes:
    code = QRCode(error_correction=ERROR_CORRECT_M, box_size=8, border=4)
    code.add_data(canonical_payload(hostname, public_id))
    matrix = code.make_image(fill_color="black", back_color="white").get_image().convert("L")

    label = Image.new("L", (matrix.width, matrix.height + 64), 255)
    label.paste(matrix, (0, 0))
    draw = ImageDraw.Draw(label)
    font = ImageFont.load_default(size=20)
    center = matrix.width // 2
    draw.text((center, matrix.height + 13), public_id, fill=0, font=font, anchor="mm")
    draw.text((center, matrix.height + 43), "OFFLINE SAMPLE", fill=0, font=font, anchor="mm")
    output = BytesIO()
    label.save(output, format="PNG")
    return output.getvalue()
