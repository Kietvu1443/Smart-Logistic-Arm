"""Logic gán nhãn YOLO (không phụ thuộc UI để test được)."""
import json
import logging
import os
import random
import shutil
from dataclasses import dataclass, replace

import cv2
import numpy as np
import yaml

log = logging.getLogger(__name__)

DEFAULT_CLASSES = ["box", "bag", "damaged", "no_code"]
IMG_EXT = (".jpg", ".jpeg", ".png", ".bmp")
SPLITS = ("train", "val", "test")
LOW_CLASS_WARN = 50
MIN_PX = 4
DUP_THR = 5
DEFAULT_SETTINGS = {"folder": "", "filter": "all"}


@dataclass
class Box:
    cls: int
    x1: float
    y1: float
    x2: float
    y2: float
    conf: float = None
    suggested: bool = False


# ---- lớp / toạ độ ----
def load_classes(yaml_path):
    """Đọc `names` (list hoặc dict theo id) từ data.yaml; lỗi -> mặc định."""
    try:
        with open(yaml_path, encoding="utf-8") as f:
            names = (yaml.safe_load(f) or {}).get("names")
    except (OSError, yaml.YAMLError):
        names = None
    if isinstance(names, dict):
        names = [str(names[k]) for k in sorted(names, key=int)]
    elif isinstance(names, list):
        names = [str(n) for n in names]
    return names or list(DEFAULT_CLASSES)


def to_yolo(box, w, h):
    cx, cy = (box.x1 + box.x2) / 2 / w, (box.y1 + box.y2) / 2 / h
    return "%d %.6f %.6f %.6f %.6f" % (box.cls, cx, cy, (box.x2 - box.x1) / w, (box.y2 - box.y1) / h)


def from_yolo(line, w, h):
    c, cx, cy, bw, bh = line.split()[:5]
    cx, cy, bw, bh = float(cx) * w, float(cy) * h, float(bw) * w, float(bh) * h
    return Box(int(c), cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2)


def clamp_box(box, w, h):
    """Chuẩn hoá (x1<x2, y1<y2) và cắt vào khung ảnh."""
    x1, x2 = sorted((box.x1, box.x2))
    y1, y2 = sorted((box.y1, box.y2))
    return replace(box, x1=min(max(x1, 0), w), x2=min(max(x2, 0), w),
                   y1=min(max(y1, 0), h), y2=min(max(y2, 0), h))


def is_valid(box, min_px=MIN_PX):
    return abs(box.x2 - box.x1) >= min_px and abs(box.y2 - box.y1) >= min_px


# ---- file nhãn ----
def label_path(raw_root, labeled_root, img_path):
    """raw/<cls>/x.jpg -> labeled/<cls>/x.txt (giữ cấu trúc thư mục con)."""
    rel = os.path.relpath(img_path, raw_root)
    if rel.startswith(".."):  # ảnh ngoài raw_root: dùng tên thư mục cha
        rel = os.path.join(os.path.basename(os.path.dirname(img_path)), os.path.basename(img_path))
    return os.path.join(labeled_root, os.path.splitext(rel)[0] + ".txt")


def load_labels(path, w, h):
    try:
        with open(path, encoding="utf-8") as f:
            return [from_yolo(l, w, h) for l in f if l.strip()]
    except OSError:
        return []


def save_labels(path, boxes, w, h):
    """Ghi nhãn; danh sách rỗng -> file rỗng (= đã xác nhận nền). Bỏ qua box gợi ý chưa xác nhận."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lines = [to_yolo(clamp_box(b, w, h), w, h) for b in boxes if not b.suggested and is_valid(b)]
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(l + "\n" for l in lines))


def status_of(path):
    """'unlabeled' (không có file) | 'empty' (file rỗng) | 'labeled'."""
    try:
        with open(path, encoding="utf-8") as f:
            return "labeled" if f.read().strip() else "empty"
    except OSError:
        return "unlabeled"


def list_images(folder):
    out = []
    for d, _, fs in os.walk(folder):
        out += [os.path.join(d, f) for f in fs if f.lower().endswith(IMG_EXT)]
    return sorted(out)


def class_counts(label_files, n_classes):
    """Đếm số box mỗi lớp trên danh sách file .txt."""
    counts = [0] * n_classes
    for p in label_files:
        try:
            with open(p, encoding="utf-8") as f:
                for l in f:
                    if l.strip() and 0 <= int(l.split()[0]) < n_classes:
                        counts[int(l.split()[0])] += 1
        except (OSError, ValueError):
            pass
    return counts


# ---- undo/redo ----
class History:
    """Lịch sử snapshot danh sách box của một ảnh."""

    def __init__(self, initial=()):
        self._stack = [self._copy(initial)]
        self._i = 0

    @staticmethod
    def _copy(boxes):
        return [replace(b) for b in boxes]

    def push(self, boxes):
        del self._stack[self._i + 1:]   # push mới xoá nhánh redo
        self._stack.append(self._copy(boxes))
        self._i += 1

    def undo(self):
        if self._i > 0:
            self._i -= 1
        return self._copy(self._stack[self._i])

    def redo(self):
        if self._i < len(self._stack) - 1:
            self._i += 1
        return self._copy(self._stack[self._i])


# ---- trùng lặp ----
def dhash(img):
    """dHash 64-bit (ảnh BGR/gray ndarray hoặc PIL)."""
    a = np.asarray(img.convert("L") if hasattr(img, "convert") else img)
    if a.ndim == 3:
        a = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    s = cv2.resize(a, (9, 8), interpolation=cv2.INTER_AREA).astype(np.int16)
    bits = (s[:, 1:] > s[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def hamming(a, b):
    return (int(a) ^ int(b)).bit_count()


def group_duplicates(hashes, thr=DUP_THR):
    """hashes: {id: hash}. Trả về list nhóm (list id), mọi id đều thuộc đúng 1 nhóm (union-find)."""
    ids = list(hashes)
    parent = list(range(len(ids)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    arr = np.array([hashes[i] for i in ids], dtype=np.uint64)
    for i in range(len(ids) - 1):
        x = (arr[i + 1:] ^ arr[i]).view(np.uint8).reshape(-1, 8)
        dist = np.unpackbits(x, axis=1).sum(axis=1)
        for j in np.nonzero(dist <= thr)[0]:
            parent[find(i)] = find(i + 1 + int(j))
    groups = {}
    for k, i in enumerate(ids):
        groups.setdefault(find(k), []).append(i)
    return list(groups.values())


# ---- chia tập ----
def split_groups(items, ratios=(0.8, 0.15, 0.05), seed=0):
    """items: list (id, group). Trả về {id: 'train'|'val'|'test'}; một group không bị tách qua nhiều tập."""
    by_group = {}
    for id_, g in items:
        by_group.setdefault(g, []).append(id_)
    keys = sorted(by_group, key=str)
    random.Random(seed).shuffle(keys)
    total = len(items)
    target = [r * total for r in ratios]
    count = [0] * len(SPLITS)
    out = {}
    for g in keys:
        # chọn tập còn thiếu nhiều nhất so với mục tiêu (tỉ lệ 0 không bao giờ được chọn)
        k = max(range(len(SPLITS)), key=lambda i: (target[i] - count[i]) / target[i] if target[i] > 0 else -1e9)
        count[k] += len(by_group[g])
        for id_ in by_group[g]:
            out[id_] = SPLITS[k]
    return out


# ---- xuất dataset ----
def _export_name(raw_root, img_path):
    """Tên file xuất: <thư_mục_lớp>__<tên>, tránh trùng giữa các lớp."""
    rel = os.path.relpath(img_path, raw_root)
    return rel.replace(os.sep, "__") if not rel.startswith("..") else os.path.basename(img_path)


def export_dataset(labeled_root, raw_root, out_root, ratios=(0.8, 0.15, 0.05), seed=0, classes=None,
                   path_name="dataset", images=None):
    """Xuất ảnh+nhãn sang out_root/images|labels/{train,val,test} và ghi data.yaml.

    Bỏ qua ảnh chưa gán nhãn; ảnh rỗng (đã xác nhận) xuất làm nền. Chỉ xoá thư mục đích của chính nó.
    Trả về {'train': n, 'val': n, 'test': n, 'skipped': n}.
    """
    classes = list(classes or DEFAULT_CLASSES)
    images = list_images(raw_root) if images is None else images
    items, skipped = [], 0
    for p in images:
        lp = label_path(raw_root, labeled_root, p)
        if status_of(lp) == "unlabeled":
            skipped += 1
        else:
            items.append((p, lp))
    for p, lp in items:   # kiểm tra id lớp trước khi xoá/ghi gì
        with open(lp, encoding="utf-8") as f:
            for l in f:
                if l.strip() and not 0 <= int(l.split()[0]) < len(classes):
                    raise ValueError("Class id %s out of range in %s" % (l.split()[0], lp))

    # nhóm trùng lặp tính trong từng thư mục lớp, chia tầng theo thư mục
    assign = {}
    strata = {}
    for p, _ in items:
        strata.setdefault(os.path.dirname(p), []).append(p)
    for folder, ps in strata.items():
        hs = {}
        for p in ps:
            img = cv2.imread(p, cv2.IMREAD_GRAYSCALE)
            hs[p] = dhash(img) if img is not None else hash(p) & (2 ** 64 - 1)
        gid = {i: n for n, g in enumerate(group_duplicates(hs)) for i in g}
        assign.update(split_groups([(p, (folder, gid[p])) for p in ps], ratios, seed))

    for kind in ("images", "labels"):
        for s in SPLITS:
            d = os.path.join(out_root, kind, s)
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d)
    lab_dir = os.path.join(out_root, "labels")
    for f in os.listdir(lab_dir):
        if f.endswith(".cache"):
            os.remove(os.path.join(lab_dir, f))

    result = {s: 0 for s in SPLITS}
    for p, lp in items:
        s, name = assign[p], _export_name(raw_root, p)
        stem = os.path.splitext(name)[0]
        shutil.copyfile(p, os.path.join(out_root, "images", s, name))
        shutil.copyfile(lp, os.path.join(out_root, "labels", s, stem + ".txt"))
        result[s] += 1
    result["skipped"] = skipped

    cfg = {"path": path_name, "train": "images/train", "val": "images/val"}
    if ratios[2] > 0 and result["test"]:
        cfg["test"] = "images/test"
    cfg["names"] = {i: n for i, n in enumerate(classes)}
    with open(os.path.join(out_root, "data.yaml"), "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, sort_keys=False, allow_unicode=True)
    log.info("export %s skipped=%d", result, skipped)
    return result


# ---- cài đặt ----
def load_settings(path):
    s = dict(DEFAULT_SETTINGS)
    try:
        with open(path, encoding="utf-8") as f:
            s.update({k: v for k, v in json.load(f).items() if k in s})
    except (OSError, ValueError):
        pass
    return s


def save_settings(path, settings):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
