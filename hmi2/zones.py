"""Tính toán thuần cho luồng tự động: Zone băng, hình dạng kiện, và bài nào được phép chạy.

Zone băng là vùng trên băng tải trong hình camera YOLO, dùng để chọn bài gắp. Bãi (A, B, C) là nơi thả, chọn theo khối lượng.
Mọi điểm của zone tính theo phần của hình (0 đến 1), nên đổi độ phân giải không phải vẽ lại.
"""
SHAPES = {"vuong": "hộp vuông", "doc": "chữ nhật dọc băng", "ngang": "chữ nhật ngang băng"}
GRIP_STEP = 5    # kẹp đổi ít nhất chừng này độ mới tính là đóng hoặc mở
LIFT = 10        # bước nhấc phải đổi Vai, Khuỷu hoặc Cổ tay ít nhất chừng này độ
SAME_BASE = 5    # khi nhấc, Đế không được xoay quá chừng này độ
SAME_POSE = 2
ON_BELT = 20     # khung có ít nhất chừng này % nằm trên mặt băng mới tính; kiện cao ở sát mép vẫn đạt
NESTED = 80      # khung nhỏ có ít nhất chừng này % nằm trong khung lớn hơn là cùng một kiện


def area(points):
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]))) / 2


def _turns(points):
    """Dấu của từng góc rẽ khi đi theo cạnh."""
    n = len(points)
    return [(bx - ax) * (cy - by) - (by - ay) * (cx - bx)
            for (ax, ay), (bx, by), (cx, cy) in ((points[i], points[(i + 1) % n], points[(i + 2) % n]) for i in range(n))]


def convex(points):
    turns = _turns(points)
    return all(t > 1e-9 for t in turns) or all(t < -1e-9 for t in turns)


def clip(subject, window):
    """Phần của đa giác subject nằm trong đa giác lồi window (Sutherland-Hodgman)."""
    if _turns(window)[0] < 0:
        window = window[::-1]
    result = list(subject)
    for (ax, ay), (bx, by) in zip(window, window[1:] + window[:1]):
        def inside(p):
            return (bx - ax) * (p[1] - ay) - (by - ay) * (p[0] - ax)
        points, result = result, []
        for p, q in zip(points, points[1:] + points[:1]):
            dp, dq = inside(p), inside(q)
            if dp >= 0:
                result.append(p)
            if dp * dq < 0:
                t = dp / (dp - dq)
                result.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
        if not result:
            return []
    return result


def overlap(one, two):
    common = clip([tuple(p) for p in one], [tuple(p) for p in two])
    return area(common) if len(common) > 2 else 0.0


def corners(box, size):
    """box: [tâm x, tâm y, rộng, cao] theo pixel -> bốn góc theo phần của hình."""
    (cx, cy, w, h), (width, height) = box[:4], size
    left, right, top, bottom = (cx - w / 2) / width, (cx + w / 2) / width, (cy - h / 2) / height, (cy + h / 2) / height
    return [(left, top), (right, top), (right, bottom), (left, bottom)]


def shares(box, size, zones):
    """{tên zone: phần trăm diện tích khung kiện nằm trong zone}."""
    frame = corners(box, size)
    whole = area(frame)
    return {zone["name"]: round(100 * overlap(frame, zone["points"]) / whole, 1) if whole else 0.0 for zone in zones}


def real_boxes(boxes, size, belt, sure):
    """Bỏ khung ngoài mặt băng, và khung nhỏ nằm trong khung lớn. belt rỗng là chưa đặt vùng băng.

    Khung nhỏ có độ tin từ sure trở lên thì giữ, vì có thể là kiện thật thứ hai.
    """
    def inside(box, points):
        return shares(box, size, [{"name": "", "points": points}])[""]
    kept = []
    for box in sorted(boxes, key=lambda b: b[2] * b[3], reverse=True):
        if belt and inside(box, belt) < ON_BELT:
            continue
        if box[4] >= sure or all(inside(box, corners(big, size)) < NESTED for big in kept):
            kept.append(box)
    return kept


def shape_of(box, belt_axis, square_max, rect_min):
    """vuong, doc, ngang; rỗng là chưa chắc. belt_axis: băng chạy theo chiều "x" hay "y" của hình."""
    w, h = box[2:4]
    if min(w, h) <= 0:
        return ""
    ratio = max(w, h) / min(w, h)
    if ratio <= square_max:
        return "vuong"
    if ratio < rect_min:
        return ""
    return "doc" if (w > h) == (belt_axis == "x") else "ngang"


def look(boxes, size, config):
    """Một khung hình cho kết luận gì. "why" rỗng là chọn được bài gắp."""
    seen = {"boxes": boxes, "size": size, "shares": {}, "shape": "", "zone": "", "pick": "", "why": ""}
    if not boxes:
        return {**seen, "why": "Không thấy kiện nào."}
    if len(boxes) > 1:
        return {**seen, "why": f"Thấy {len(boxes)} kiện. Chỉ để lại một kiện."}
    seen["shares"] = shares(boxes[0], size, config["zones"])
    read, only = shape_of(boxes[0], config["belt_axis"], config["square_max"], config["rect_min"]), config["only_shape"]
    if {read, only} == {"doc", "ngang"}:  # có thể kiện bị đặt sai hướng: không gắp
        return {**seen, "why": f"Camera thấy {SHAPES[read]}, nhưng hôm nay chỉ chạy {SHAPES[only]}. Xoay lại kiện."}
    seen["shape"] = only or read
    if not seen["shape"]:
        return {**seen, "why": "Chưa chắc kiện vuông hay chữ nhật. Đặt kiện thẳng theo băng."}
    if not seen["shares"]:
        return {**seen, "why": "Chưa vẽ Zone băng nào."}
    zone, share = max(seen["shares"].items(), key=lambda item: item[1])
    if share < config["min_share"]:
        return {**seen, "why": f"Kiện nằm trong {zone} nhiều nhất nhưng chỉ {share:g}%, cần {config['min_share']}%."}
    seen["zone"], seen["pick"] = zone, config["pick"].get(zone, {}).get(seen["shape"], "")
    if not seen["pick"]:
        return {**seen, "why": f"Chưa gán bài gắp cho {SHAPES[seen['shape']]} ở {zone}."}
    return seen


class Agreement:
    """Cần nhiều khung hình liền nhau cho cùng một kết luận."""

    def __init__(self, need):
        self.need, self.last, self.count = need, None, 0

    def add(self, key):
        """key là None khi khung hình không dùng được. Trả về True khi đã đủ."""
        self.count = 0 if key is None else self.count + 1 if key == self.last else 1
        self.last = key
        return self.count >= self.need


def same_spot(one, two):
    """Hai khung [tâm x, tâm y, rộng, cao] có chồng nhau đủ để coi là cùng một chỗ (IoU từ 0,3)."""
    width = min(one[0] + one[2] / 2, two[0] + two[2] / 2) - max(one[0] - one[2] / 2, two[0] - two[2] / 2)
    height = min(one[1] + one[3] / 2, two[1] + two[3] / 2) - max(one[1] - one[3] / 2, two[1] - two[3] / 2)
    both = max(width, 0) * max(height, 0)
    return both >= 0.3 * (one[2] * one[3] + two[2] * two[3] - both)


# ---------- bài nào được chạy ----------
def _lifts(steps, act):
    """Sau bước act (vừa đóng hoặc mở kẹp), lần đổi tư thế đầu tiên có phải là nhấc lên không.

    Không biết chiều cao thật nên so với bước tiếp cận: bước gần nhất trước đó, cùng hướng Đế, ở tư thế khác. Nhấc là quay về phía đó.
    """
    here = steps[act]
    away = [s for s in steps[:act] if abs(s[0] - here[0]) <= SAME_BASE and max(abs(a - b) for a, b in zip(s[1:4], here[1:4])) >= LIFT]
    later = [s for s in steps[act + 1:] if max(abs(a - b) for a, b in zip(s[:5], here[:5])) > SAME_POSE]
    if not away or not later:
        return False
    first, approach = later[0], away[-1]
    moved = [a - b for a, b in zip(first[1:4], here[1:4])]
    toward = sum(m * (a - b) for m, a, b in zip(moved, approach[1:4], here[1:4])) > 0
    return abs(first[0] - here[0]) <= SAME_BASE and max(map(abs, moved)) >= LIFT and toward


def _grip_step(steps, kind, cal, names):
    """(bước đóng kẹp của bài gắp hoặc bước mở của bài thả, chiều đóng)."""
    grip = len(names) - 1
    closing = -1 if cal["done"][grip] == 2 else 1  # 2 nghĩa là góc lớn là mở
    want = closing if kind == "pick" else -closing
    return next((i for i in range(1, len(steps)) if (steps[i][grip] - steps[i - 1][grip]) * want >= GRIP_STEP), None), closing


def refuse_sequence(steps, kind, cal, names):
    """Các lý do không cho chạy bài này; danh sách rỗng là chạy được. kind: "pick" hoặc "drop"."""
    if not steps:
        return ["Bài chưa có bước nào."]
    problems = []
    for joint, name in enumerate(names):
        low, high = cal["min"][joint], cal["max"][joint]
        wrong = [(number, step[joint]) for number, step in enumerate(steps, 1) if not low <= step[joint] <= high]
        if wrong:
            problems.append(f"{name} vượt giới hạn {low}-{high}: " + ", ".join(f"bước {n} là {a}°" for n, a in wrong) + ".")
    act, _ = _grip_step(steps, kind, cal, names)
    if act is None:
        problems.append("Không có bước đóng kẹp." if kind == "pick" else "Không có bước mở kẹp.")
    return problems


def shape_warnings(steps, kind, cal, names):
    """Dáng bài lạ (thiếu nhấc lên, mở lại kẹp). Chỉ cảnh báo, không chặn: người dạy chịu trách nhiệm."""
    act, closing = _grip_step(steps, kind, cal, names)
    if act is None:
        return []
    problems, grip = [], len(names) - 1
    if not _lifts(steps, act):
        problems.append("Thiếu bước nhấc lên sau khi đóng kẹp (cần: đứng trên kiện, hạ xuống, đóng kẹp, nhấc lên)." if kind == "pick" else
                        "Thiếu bước nhấc lên sau khi mở kẹp (cần: đứng trên bãi, hạ xuống, mở kẹp, nhấc lên).")
    if act is not None and kind == "pick" and any((steps[act][grip] - step[grip]) * closing >= GRIP_STEP for step in steps[act + 1:]):
        problems.append("Kẹp mở lại sau khi đã đóng, kiện sẽ rơi.")
    return problems
