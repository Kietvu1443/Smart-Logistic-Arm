"""Đọc nhãn ngắn P001|HN từ khung hình lớn, hơi mờ: zxing chỉ ra vùng có mã, cắt ra, thử lần lượt rồi dừng khi đọc được."""
import re
import time
from collections import deque

import cv2
import numpy as np
import zxingcpp

from backend.app.qr_contract import extract_public_id

SHORT = re.compile(r"[A-Za-z0-9_-]{1,32}\|[A-Z]{2,5}")
QR = zxingcpp.BarcodeFormat.QRCode
MAX_REGIONS = 4
MODULES = 21        # số ô mỗi cạnh của mã ngắn
BUDGET_S = 0.2      # quá chừng này thì bỏ, đọc khung hình sau
BIG = 700           # vùng cắt đã lớn hơn chừng này thì phóng to không giúp gì
SAME_READS = 2      # cùng một nội dung phải đọc được ở chừng này khung hình
KEEP = 6            # trong chừng này khung hình gần nhất


def ours(text, hostname):
    return bool(SHORT.fullmatch(text) or extract_public_id(text, hostname))


def find(image, errors=False):
    """Các mã zxing thấy: [(nội dung, 4 góc)]. errors=True: kể cả mã thấy được nhưng chưa đọc được (nội dung rỗng)."""
    found = []
    for code in zxingcpp.read_barcodes(image, formats=QR, return_errors=errors):
        p = code.position
        corners = np.array([[q.x, q.y] for q in (p.top_left, p.top_right, p.bottom_right, p.bottom_left)], np.float32)
        found.append((code.text if code.valid else "", corners))
    return found


def uneven(corners):
    """1 là hình vuông; vùng thấy nhầm thường méo."""
    sides = np.linalg.norm(corners - np.roll(corners, 1, axis=0), axis=1)
    return sides.max() / max(sides.min(), 1.0)


def variants(crop, module):
    """Gốc, phóng 2 và 3 lần, làm nét nhẹ, ngưỡng cục bộ. module: bề rộng một ô, tính bằng điểm ảnh."""
    small = max(crop.shape) <= BIG
    zoom = 2 if small else 1
    yield "goc", crop, 1
    base = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC) if small else crop
    yield "x2", base, zoom
    x3 = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC) if small else crop
    yield "x3", x3, 3 if small else 1
    yield "net", cv2.addWeighted(base, 3.0, cv2.GaussianBlur(base, (0, 0), 0.5 * module * zoom), -2.0, 0), zoom
    yield "nguong", cv2.adaptiveThreshold(base, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY,
                                          max(3, int(7 * module * zoom) | 1), 2), zoom


def read(gray, hostname, budget=BUDGET_S):
    """Trả về (nội dung, 4 góc hoặc None, cách đọc). Nội dung rỗng là chưa đọc được.

    Nhãn của ta được ưu tiên; mã khác trong hình (nhãn vận chuyển) chỉ trả về khi không thấy nhãn của ta.
    """
    began, foreign = time.monotonic(), None
    found = find(gray, errors=True)
    for text, corners in found:
        if ours(text, hostname):
            return text, corners, "ca hinh"
        if text and not foreign:
            foreign = text, corners, "ca hinh"
    unread = sorted((c for text, c in found if not text and np.ptp(c, axis=0).max() >= MODULES), key=uneven)[:MAX_REGIONS]
    crops = []
    for corners in unread:
        side = np.ptp(corners, axis=0).max()
        x0, y0 = np.maximum(corners.min(0) - 0.3 * side - 8, 0).astype(int)
        x1, y1 = (corners.max(0) + 0.3 * side + 8).astype(int)
        crops.append((gray[y0:y1, x0:x1], np.array([x0, y0]), max(1.0, np.linalg.norm(corners[0] - corners[1]) / MODULES)))
    for step in zip(*(variants(crop, module) for crop, _, module in crops)):  # bước nhẹ của mọi vùng trước
        for (name, image, zoom), (_, corner, _) in zip(step, crops):
            if time.monotonic() - began > budget:
                break
            for text, inner in find(image):
                if ours(text, hostname):
                    return text, inner / zoom + corner, name
    for crop, corner, _ in crops:
        if max(crop.shape) > BIG or time.monotonic() - began > budget:
            continue
        try:
            text, points, _ = cv2.QRCodeDetector().detectAndDecode(crop)
        except cv2.error:
            continue
        if ours(text, hostname):
            return text, points.reshape(-1, 2) + corner, "opencv"
    return foreign or ("", unread[0] if unread else None, "")


def sharpness(gray):
    small = cv2.resize(gray, (480, 480 * gray.shape[0] // gray.shape[1]), interpolation=cv2.INTER_LINEAR)
    return float(cv2.Laplacian(small, cv2.CV_32F).var())


class Agreement:
    """Chỉ nhận một nội dung khi đọc giống nhau ở SAME_READS trong KEEP khung hình gần nhất."""

    def __init__(self):
        self.recent = deque(maxlen=KEEP)

    def add(self, text):
        self.recent.append(text)
        return bool(text) and self.recent.count(text) >= SAME_READS
