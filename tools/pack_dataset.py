"""Đóng gói dataset đã gán nhãn thành zip YOLO (train/val) để huấn luyện trên Colab."""
import argparse
import os
import shutil
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import label_core  # noqa: E402


def check_labels(root):
    """Mỗi dòng nhãn: 5 giá trị, class 0, toạ độ trong 0..1. Trả về (số box, số ảnh nền)."""
    boxes = background = 0
    for split in ("train", "val"):
        d = os.path.join(root, "labels", split)
        for f in sorted(os.listdir(d)):
            lines = [l.split() for l in open(os.path.join(d, f), encoding="utf-8") if l.strip()]
            background += not lines
            for p in lines:
                ok = len(p) == 5 and p[0] == "0" and all(0.0 <= float(v) <= 1.0 for v in p[1:])
                if not ok:
                    raise ValueError("Bad label line in %s/%s: %s" % (split, f, " ".join(p)))
            boxes += len(lines)
    return boxes, background


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", default="dataset/raw")
    ap.add_argument("--labeled", default="dataset/labeled")
    ap.add_argument("--out", default="dist/box_yolo_dataset.zip")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()

    stage = os.path.join(os.path.dirname(os.path.abspath(a.out)), "_stage")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    res = label_core.export_dataset(a.labeled, a.raw, stage, ratios=(0.85, 0.15, 0.0), seed=a.seed,
                                    classes=["box"], path_name=".")
    for kind in ("images", "labels"):
        shutil.rmtree(os.path.join(stage, kind, "test"), ignore_errors=True)
    boxes, bg = check_labels(stage)

    with zipfile.ZipFile(a.out, "w", zipfile.ZIP_DEFLATED) as z:
        for dp, _, fs in os.walk(stage):
            for f in fs:
                full = os.path.join(dp, f)
                z.write(full, os.path.relpath(full, stage).replace(os.sep, "/"))

    print("train=%d val=%d boxes=%d background=%d skipped=%d" % (res["train"], res["val"], boxes, bg, res["skipped"]))
    print("%s  %.1f MB" % (a.out, os.path.getsize(a.out) / 1e6))


if __name__ == "__main__":
    main()
