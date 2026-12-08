"""Đổi toạ độ pixel -> mm cho cánh tay."""


def px_to_mm(cx, cy, coords):
    # shortcut: phép đổi tuyến tính; nếu camera nghiêng hãy dùng homography (cv2.findHomography)
    return (coords["origin_x"] + cx * coords["mm_per_px"],
            coords["origin_y"] + cy * coords["mm_per_px"])
