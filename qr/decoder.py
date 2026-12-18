"""Đọc mã QR (OpenCV) và tra vùng thả. Payload: 'P001|HN' = mã kiện | nơi gửi."""
import cv2


def decode_qr_with_bounds(frame):
    text, corners, _ = cv2.QRCodeDetector().detectAndDecode(frame)
    return text, corners


def decode_qr(frame):
    """Trả về chuỗi trong QR, hoặc '' nếu không đọc được."""
    text, _ = decode_qr_with_bounds(frame)
    return text


def parse_payload(text):
    """'P001|HN' -> ('P001', 'HN'); sai định dạng -> None."""
    parts = text.strip().split("|")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    return parts[0], parts[1]


def zone_for_origin(origin, origin_to_zone):
    """Nơi gửi không có trong bảng -> None (tính là lỗi QR)."""
    return origin_to_zone.get(origin)
