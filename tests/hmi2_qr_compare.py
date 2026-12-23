"""So cách đọc QR cũ và mới của HMI 2.0 trên cùng khung hình, chỉ với nhãn ngắn.

.venv\\Scripts\\python.exe tests\\hmi2_qr_compare.py            ảnh thật do hmi2_qr_webcam.py lưu
.venv\\Scripts\\python.exe tests\\hmi2_qr_compare.py --gia 7    ảnh ghép giả, hạt giống 7 (không thay được ảnh thật)
"""
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "hmi2")]

import cv2
import numpy as np

import qr_reader
from qr.staged_decoder import StagedQRDecoder

FRAMES = ROOT / "dist" / "qr-test" / "khung-hinh"


def old(frame):
    return StagedQRDecoder(hostname="kiloarm.qd.je").decode(frame).raw_text


def old_720(frame):
    return old(cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA))


def new(frame):
    return qr_reader.read(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), "kiloarm.qd.je")[0]


READERS = {"cu, 1280x720 (nhu ban truoc)": old_720, "cu, khung lon": old, "moi, khung lon": new}


def compare(frames):
    """frames: (tên, ảnh, nội dung đúng). In bảng, trả về {cách đọc: {tên: đọc đúng}}."""
    good, wrong, times = {k: {} for k in READERS}, defaultdict(int), defaultdict(list)
    for name, frame, truth in frames:
        for kind, reader in READERS.items():
            began = time.perf_counter()
            text = reader(frame)
            times[kind].append((time.perf_counter() - began) * 1000)
            good[kind][name] = text == truth
            wrong[kind] += bool(text != truth and qr_reader.SHORT.fullmatch(text))
    for kind in READERS:
        n, hits, ms = len(good[kind]), sum(good[kind].values()), times[kind]
        print(f"{kind:30} {hits}/{n} = {100 * hits / max(n, 1):.0f}%  doc sai {wrong[kind]}  "
              f"trung vi {np.median(ms):.0f} ms, p95 {np.percentile(ms, 95):.0f} ms")
    return good


# ---------- ảnh ghép giả ----------
def fake(rng, background, module, blur, motion=0, level=None):
    """Dán nhãn trắng có mã QR lên ảnh nền thật. Ô vuông rộng `module` điểm ảnh, mờ `blur` ô, rung `motion` ô."""
    text = f"P{rng.integers(1, 1000):03d}|{rng.choice(['HN', 'HCM', 'DN'])}"
    params = cv2.QRCodeEncoder_Params()
    if level is not None:
        params.correction_level = level
    code = cv2.copyMakeBorder(cv2.QRCodeEncoder_create(params).encode(text), 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
    n, big, over = code.shape[0], 12, 3
    code = cv2.resize(code, None, fx=big, fy=big, interpolation=cv2.INTER_NEAREST)
    side, angle = n * module, np.deg2rad(rng.uniform(-30, 30))
    square = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * side / 2 * (1 + rng.uniform(-0.05, 0.05, (4, 2)))
    patch = int(side * 1.7) + 20
    square = square @ np.array([[np.cos(angle), np.sin(angle)], [-np.sin(angle), np.cos(angle)]]) + patch / 2 + rng.uniform(0, 1, 2)
    turn = cv2.getPerspectiveTransform(np.array([[0, 0], [1, 0], [1, 1], [0, 1]], np.float32) * n * big, (square * over).astype(np.float32))
    # Vẽ to gấp 3 rồi thu lại để cạnh không răng cưa.
    ink, mask = (cv2.resize(cv2.warpPerspective(i, turn, (patch * over, patch * over)), (patch, patch), interpolation=cv2.INTER_AREA)
                 .astype(np.float32)[..., None] / 255 for i in (code, np.full_like(code, 255)))
    frame = background.copy()
    x, y = rng.integers(0, frame.shape[1] - patch), rng.integers(0, frame.shape[0] - patch)
    view = frame[y:y + patch, x:x + patch].astype(np.float32)
    dark, light = rng.uniform(30, 70), rng.uniform(150, 230)
    view = view * (1 - mask) + dark * mask + (light - dark) * ink * mask
    view = cv2.GaussianBlur(view, (0, 0), blur * module)
    if motion:
        kernel, a = np.zeros((31, 31), np.float32), rng.uniform(0, np.pi)
        d = np.array([np.cos(a), np.sin(a)]) * motion * module / 2
        cv2.line(kernel, tuple(int(v) for v in np.rint(15 - d)), tuple(int(v) for v in np.rint(15 + d)), 1.0)
        view = cv2.filter2D(view, -1, kernel / kernel.sum())
    frame[y:y + patch, x:x + patch] = np.clip(view + rng.normal(0, 4, view.shape), 0, 255)
    fake.box = (int(x), int(y), int(x + patch), int(y + patch))  # vị trí thật, để kiểm tra bước tìm vùng
    return cv2.imdecode(cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], 1), text


def fakes(seed, each=2, size=(2560, 1440)):
    rng = np.random.default_rng(seed)
    paths = sorted((ROOT / "dataset" / "raw" / "box").glob("*.jpg"))
    pictures = (cv2.resize(cv2.imread(str(p)), size, interpolation=cv2.INTER_CUBIC) for p in rng.permutation(paths))
    clean = (p for p in pictures if not any(text for text, _ in qr_reader.find(p)))  # nền có mã khác làm sai phép đo
    backgrounds = [next(clean) for _ in range(6)]
    for module in (2, 3, 5, 8):
        for blur, motion in ((0.3, 0), (0.45, 0), (0.6, 0), (0.75, 0), (0.3, 1), (0.45, 1.5)):
            for k in range(each):
                yield (f"o {module} px, mo {blur}, rung {motion} #{k}", *fake(rng, backgrounds[rng.integers(6)], module, blur, motion))


def main(args):
    if args[:1] == ["--gia"]:
        good = compare(fakes(int(args[1])))
        groups = defaultdict(lambda: [0] * len(READERS))
        for column, results in enumerate(good.values()):
            for name, ok in results.items():
                groups[name.split(" #")[0]][column] += ok
        for name, row in groups.items():
            print(f"  {name:28} {row}")
        return
    rows = json.loads((FRAMES / "nhan.json").read_text(encoding="utf-8"))
    print("Anh that:", len(rows))
    good = compare((name, cv2.imread(str(FRAMES / name)), truth) for name, truth in rows.items())
    failed = [name for name, ok in good["moi, khung lon"].items() if not ok]
    (FRAMES / "loi.json").write_text(json.dumps(failed, indent=1), encoding="utf-8")
    for name, truth in rows.items():
        text, corners, how = qr_reader.read(cv2.imread(str(FRAMES / name), cv2.IMREAD_GRAYSCALE), "kiloarm.qd.je")
        size = "khong thay ma" if corners is None else f"o vuong rong {np.linalg.norm(corners[0] - corners[1]) / qr_reader.MODULES:.1f} px"
        print(f"  {name} {truth}: {'DOC DUOC ' + how if text == truth else 'chua doc duoc'}, {size}")
    print(f"Khung hinh cach moi chua doc duoc: {len(failed)}, ten o {FRAMES / 'loi.json'}")


if __name__ == "__main__":
    main(sys.argv[1:])
