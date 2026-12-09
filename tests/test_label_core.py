import os

import cv2
import numpy as np
import pytest
import yaml
from tools import label_core as lc

W, H = 200, 100


def test_yolo_roundtrip():
    b = lc.Box(2, 20, 10, 120, 60)
    r = lc.from_yolo(lc.to_yolo(b, W, H), W, H)
    assert r.cls == 2
    assert (r.x1, r.y1, r.x2, r.y2) == pytest.approx((20, 10, 120, 60), abs=1e-3)


def test_save_load_and_empty(tmp_path):
    p = str(tmp_path / "a" / "x.txt")
    assert lc.status_of(p) == "unlabeled"
    lc.save_labels(p, [lc.Box(1, 10, 10, 50, 50)], W, H)
    assert lc.status_of(p) == "labeled"
    assert len(lc.load_labels(p, W, H)) == 1
    lc.save_labels(p, [], W, H)
    assert os.path.exists(p) and lc.status_of(p) == "empty"
    assert lc.load_labels(p, W, H) == []


def test_suggested_not_saved(tmp_path):
    p = str(tmp_path / "x.txt")
    lc.save_labels(p, [lc.Box(0, 10, 10, 50, 50, suggested=True)], W, H)
    assert lc.status_of(p) == "empty"   # GUI phải tự không gọi khi chỉ có gợi ý; core không ghi box gợi ý


def test_clamp_and_min_size():
    b = lc.clamp_box(lc.Box(0, 250, 90, -10, 120), W, H)
    assert (b.x1, b.y1, b.x2, b.y2) == (0, 90, 200, 100)
    assert not lc.is_valid(lc.Box(0, 0, 0, 3, 50))
    assert lc.is_valid(lc.Box(0, 0, 0, 4, 4))


def test_history_undo_redo():
    h = lc.History([])
    a, b = [lc.Box(0, 0, 0, 10, 10)], [lc.Box(0, 0, 0, 10, 10), lc.Box(1, 5, 5, 20, 20)]
    h.push(a)
    h.push(b)
    assert len(h.undo()) == 1
    assert h.undo() == []
    assert h.undo() == []          # không vượt đầu
    assert len(h.redo()) == 1
    h.push(b[:1] + [lc.Box(2, 1, 1, 9, 9)])   # push mới xoá redo
    assert len(h.redo()) == 2      # vẫn ở cuối
    assert h.redo()[1].cls == 2


def test_load_classes(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text("names:\n  1: b\n  0: a\n", encoding="utf-8")
    assert lc.load_classes(str(p)) == ["a", "b"]
    p.write_text("names: [x, y]\n", encoding="utf-8")
    assert lc.load_classes(str(p)) == ["x", "y"]
    assert lc.load_classes(str(tmp_path / "none.yaml")) == lc.DEFAULT_CLASSES


def test_split_ratios_and_groups():
    items = [(i, i // 3) for i in range(300)]      # 100 nhóm x 3
    out = lc.split_groups(items, (0.8, 0.15, 0.05), seed=1)
    n = {s: sum(v == s for v in out.values()) for s in lc.SPLITS}
    assert abs(n["train"] - 240) <= 6 and abs(n["val"] - 45) <= 6 and abs(n["test"] - 15) <= 6
    for g in range(100):
        assert len({out[i] for i in range(3 * g, 3 * g + 3)}) == 1
    assert out == lc.split_groups(items, (0.8, 0.15, 0.05), seed=1)
    assert out != lc.split_groups(items, (0.8, 0.15, 0.05), seed=2)


def test_dhash():
    rng = np.random.default_rng(0)
    a = rng.integers(0, 255, (120, 160), dtype=np.uint8)
    b = rng.integers(0, 255, (120, 160), dtype=np.uint8)
    assert lc.hamming(lc.dhash(a), lc.dhash(a.copy())) == 0
    assert lc.hamming(lc.dhash(a), lc.dhash(b)) > lc.DUP_THR
    g = lc.group_duplicates({"a": lc.dhash(a), "a2": lc.dhash(a), "b": lc.dhash(b)})
    assert sorted(map(sorted, g)) == [["a", "a2"], ["b"]]


def _mk(raw, cls, name, seed):
    d = raw / cls
    d.mkdir(parents=True, exist_ok=True)
    img = np.random.default_rng(seed).integers(0, 255, (60, 80, 3), dtype=np.uint8)
    p = d / name
    cv2.imwrite(str(p), img)
    return str(p)


def test_export(tmp_path):
    raw, lab, out = tmp_path / "raw", tmp_path / "labeled", tmp_path / "out"
    n = 0
    for cls in ("box", "bag"):
        for i in range(10):       # cùng tên file ở 2 lớp -> không được đè nhau
            p = _mk(raw, cls, "img_%02d.jpg" % i, hash((cls, i)) % 1000 + n)
            n += 1
            lc.save_labels(lc.label_path(str(raw), str(lab), p), [lc.Box(0 if cls == "box" else 1, 5, 5, 40, 40)], 80, 60)
    p_empty = _mk(raw, "box", "empty.jpg", 777)
    lc.save_labels(lc.label_path(str(raw), str(lab), p_empty), [], 80, 60)
    _mk(raw, "box", "unlabeled.jpg", 888)
    # dữ liệu cũ phải bị xoá
    (out / "images" / "train").mkdir(parents=True)
    (out / "images" / "train" / "stale.jpg").write_bytes(b"x")
    (out / "labels").mkdir(exist_ok=True)
    (out / "labels" / "train.cache").write_bytes(b"x")

    classes = ["box", "bag", "damaged", "no_code"]
    res = lc.export_dataset(str(lab), str(raw), str(out), seed=0, classes=classes)
    assert sum(res[s] for s in lc.SPLITS) == 21 and res["skipped"] == 1
    imgs = [f for s in lc.SPLITS for f in os.listdir(out / "images" / s)]
    assert len(imgs) == len(set(imgs)) == 21
    assert "box__img_00.jpg" in imgs and "bag__img_00.jpg" in imgs
    assert "stale.jpg" not in imgs and "unlabeled.jpg" not in " ".join(imgs)
    assert not (out / "labels" / "train.cache").exists()
    # ảnh rỗng xuất làm nền với .txt rỗng
    for s in lc.SPLITS:
        t = out / "labels" / s / "box__empty.txt"
        if t.exists():
            assert t.read_text() == "" and (out / "images" / s / "box__empty.jpg").exists()
            break
    else:
        pytest.fail("empty-confirmed image not exported")
    cfg = yaml.safe_load((out / "data.yaml").read_text(encoding="utf-8"))
    assert list(cfg["names"].items()) == list(enumerate(classes))
    assert cfg["path"] == "dataset" and cfg["train"] == "images/train"


def test_export_rejects_bad_class_id(tmp_path):
    raw, lab = tmp_path / "raw", tmp_path / "labeled"
    p = _mk(raw, "box", "a.jpg", 1)
    lc.save_labels(lc.label_path(str(raw), str(lab), p), [lc.Box(9, 5, 5, 40, 40)], 80, 60)
    with pytest.raises(ValueError):
        lc.export_dataset(str(lab), str(raw), str(tmp_path / "out"), classes=["box"])
