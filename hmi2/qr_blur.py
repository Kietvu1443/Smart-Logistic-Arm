"""Đọc mã QR bị mờ mà zxing thấy nhưng không giải được, ví dụ nhãn có sẵn trên hộp.

Mã QR có phần cố định đã biết trước (3 ô định vị, hàng nhịp). Tìm mã bằng phần đó, rồi học từ chính phần đó cách
khử mờ (bộ lọc tuyến tính), áp cho mọi ô, vẽ lại mã sạch và đưa cho zxing. Mã sửa lỗi của QR chặn kết quả đoán bừa.
"""
import itertools
import math
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import cv2
import numpy as np
import zxingcpp

SHRINK = 4                                 # tìm ô định vị trên hình thu nhỏ
MODULES_PX = (4.5, 5.5, 6.8, 8.3, 10.2)    # bề rộng một ô có thể gặp, trên hình gốc
ANGLES = (0, 22.5, 45, 67.5)
VERSIONS = range(21, 62, 4)                # số ô mỗi cạnh
RADII = (2, 1.5)                           # bộ lọc nhìn ra xa chừng này ô
DAMPING, ROUNDS = 3.0, 5
WORKERS = ThreadPoolExecutor(4)             # OpenCV chạy song song được giữa các luồng


@lru_cache(None)
def fixed(n):
    """Phần cố định của mã n x n ô: 1 đen, -1 trắng, 0 chưa biết."""
    grid = np.zeros((n, n), np.float32)
    grid[6, 8:n - 8] = grid[8:n - 8, 6] = np.where(np.arange(8, n - 8) % 2 == 0, 1, -1)
    eye = -np.ones((8, 8), np.float32)
    eye[:7, :7], eye[1:6, 1:6], eye[2:5, 2:5] = 1, -1, 1
    grid[:8, :8], grid[:8, -8:], grid[-8:, :8] = eye, eye[:, ::-1], eye[::-1]
    if 25 <= n <= 41:  # bản 2 tới 6 có đúng một ô canh
        k = n - 7
        grid[k - 2:k + 3, k - 2:k + 3], grid[k - 1:k + 2, k - 1:k + 2], grid[k, k] = 1, -1, 1
    grid[n - 8, 8] = 1
    return grid


@lru_cache(None)
def template(module, angle):
    """Ô định vị hơi mờ, có viền trắng, xoay sẵn, theo điểm ảnh của hình thu nhỏ."""
    eye = np.ones((9, 9), np.float32)
    eye[1:8, 1:8], eye[2:7, 2:7], eye[3:6, 3:6] = -1, 1, -1
    big = cv2.GaussianBlur(cv2.resize(eye, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST), (0, 0), 5)
    size = int(np.ceil(9 * module / SHRINK))
    turn = cv2.getRotationMatrix2D((36, 36), angle, module / SHRINK / 8)
    turn[:, 2] += size / 2 - 36
    return (128 + 100 * cv2.warpAffine(big, turn, (size, size), borderValue=1)).astype(np.uint8)


def eyes(gray, most=24):
    """Chỗ giống ô định vị: [(độ giống, x, y, bề rộng một ô)], giống nhất trước."""
    small = cv2.resize(gray, None, fx=1 / SHRINK, fy=1 / SHRINK, interpolation=cv2.INTER_AREA)

    def search(kind):
        t = template(*kind)
        like = cv2.matchTemplate(small, t, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.nonzero((like > 0.5) & (like == cv2.dilate(like, np.ones((5, 5)))))
        half = t.shape[0] / 2
        return [(float(like[y, x]), float(x + half) * SHRINK, float(y + half) * SHRINK, kind[0]) for y, x in zip(ys, xs)]
    found = [eye for some in WORKERS.map(search, itertools.product(MODULES_PX, ANGLES)) for eye in some]
    kept = []
    for eye in sorted(found, reverse=True):
        if all(np.hypot(eye[1] - k[1], eye[2] - k[2]) > 3 * eye[3] for k in kept):
            kept.append(eye)
            if len(kept) == most:
                break
    return kept


def guesses(found, most=12):
    """Ba ô định vị thành góc vuông cân: [(số ô mỗi cạnh, 4 góc)]."""
    out = []
    for a in found:
        for b, c in itertools.permutations(found, 2):
            if a is b or a is c or max(a[3], b[3], c[3]) > 1.6 * min(a[3], b[3], c[3]):
                continue
            ux, uy, vx, vy = b[1] - a[1], b[2] - a[2], c[1] - a[1], c[2] - a[2]
            lu, lv = math.hypot(ux, uy), math.hypot(vx, vy)
            if ux * vy <= uy * vx or min(lu, lv) < 0.85 * max(lu, lv) or abs(ux * vx + uy * vy) > 0.2 * lu * lv:
                continue
            near = 1.5 * (lu + lv) / (a[3] + b[3] + c[3]) + 7
            for n in VERSIONS:
                off = abs(n - near) / near
                if off < 0.25:
                    x, y = np.array([ux, uy]) / (n - 7), np.array([vx, vy]) / (n - 7)
                    o = np.array(a[1:3]) - 3.5 * (x + y)
                    out.append((a[0] + b[0] + c[0] - off, n, np.array([o, o + n * x, o + n * (x + y), o + n * y])))
    out.sort(key=lambda g: -g[0])
    return [g[1:] for g in out[:most]]


def sample(image, corners, n, xy):
    """Giá trị ảnh ở các điểm xy (tính bằng ô, mảng [..., 2])."""
    turn = cv2.getPerspectiveTransform(np.array([[0, 0], [n, 0], [n, n], [0, n]], np.float32), corners.astype(np.float32))
    x, y, w = np.tensordot(turn, np.concatenate([xy, np.ones_like(xy[..., :1])], -1), axes=(1, -1))
    return cv2.remap(image, (x / w).astype(np.float32), (y / w).astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


@lru_cache(None)
def targets(n):
    """Tâm các ô cố định và độ sáng mong đợi khi mờ nửa ô."""
    grid = fixed(n)
    big = cv2.resize(-grid, None, fx=6, fy=6, interpolation=cv2.INTER_NEAREST)
    y, x = np.nonzero(grid)
    want = cv2.GaussianBlur(big, (0, 0), 3)[y * 6 + 3, x * 6 + 3]
    want = want - want.mean()
    return np.stack([x + 0.5, y + 0.5], -1)[None], want / np.linalg.norm(want)


def fit(image, corners, n, steps):
    """Dịch 4 góc tới khi phần cố định khớp nhất. Trả về (độ khớp, 4 góc)."""
    xy, want = targets(n)

    def score(c):
        got = sample(image, c, n, xy)[0]
        got = got - got.mean()
        return float(got @ want) / (np.linalg.norm(got) + 1e-6)
    moves = [np.tile(d, (4, 1)) for d in ((1., 0.), (0., 1.))]
    moves += [np.outer(np.eye(4)[k], d) for k in range(4) for d in ((1., 0.), (0., 1.))]
    best = score(corners)
    for step in steps:
        for _ in range(8):
            before = best
            for move, sign in itertools.product(moves, (step, -step)):
                got = score(corners + move * sign)
                if got > best:
                    best, corners = got, corners + move * sign
            if best - before < 1e-3:
                break
    return best, corners


def sharpen(image, corners, n):
    """Lần lượt các lưới n x n đã khử mờ, dương là đen. Vòng đầu học từ phần cố định, các vòng sau học thêm từ những ô
    mà vòng trước chắc nhất."""
    grid = fixed(n).ravel()
    known = grid != 0
    y, x = np.mgrid[:n, :n] + 0.5
    centers = np.stack([x.ravel(), y.ravel()], -1)
    for radius in RADII:
        o = np.arange(-radius, radius + 0.01, 0.5)
        around = np.stack(np.meshgrid(o, o), -1).reshape(-1, 1, 2)
        near = sample(image, corners, n, centers[None] + around).T
        near = np.c_[(near - near.mean()) / (near.std() + 1e-6), np.ones(n * n)]
        use, want = known, grid
        for _ in range(ROUNDS):
            a = near[use]
            values = near @ np.linalg.solve(a.T @ a + DAMPING * np.eye(a.shape[1]), a.T @ want[use])
            yield values.reshape(n, n)
            use = known | (abs(values) > np.quantile(abs(values[~known]), 0.4))
            want = np.where(known, grid, np.sign(values))


def read_grid(values, n):
    grid = fixed(n)
    clean = np.where(np.where(grid != 0, grid, values) > 0, 0, 255).astype(np.uint8)
    clean = cv2.copyMakeBorder(cv2.resize(clean, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST), 12, 12, 12, 12,
                               cv2.BORDER_CONSTANT, value=255)
    return next((c.text for c in zxingcpp.read_barcodes(clean, formats=zxingcpp.BarcodeFormat.QRCode, is_pure=True) if c.text), "")


def read(gray, budget=1.0):
    """(nội dung, 4 góc hoặc None, số ô mỗi cạnh, độ khớp). Nội dung rỗng là chưa đọc được."""
    began = time.monotonic()
    image = gray.astype(np.float32)
    fits = []
    for n, corners in guesses(eyes(gray)):
        fits.append((*fit(image, corners, n, (4, 2)), n))
    fits.sort(key=lambda f: -f[0])
    best = None
    for score, corners, n in fits[:3]:
        if score < 0.45 or best and time.monotonic() - began > budget:  # chỗ giống nhất luôn được thử
            break
        score, corners = fit(image, corners, n, (1, 0.5, 0.25))
        best = best or (corners, n, score)
        for values in sharpen(image, corners, n):
            if text := read_grid(values, n):
                return text, corners, n, score
    return ("", *best) if best else ("", None, 0, 0.0)
