"""Chụp và đọc mã có sẵn trên hộp thật bằng webcam thật. Không cần biết trước nội dung mã.

.venv\\Scripts\\python.exe tests\\hmi2_qr_boxes.py         chụp: đặt hộp, bấm PHÍM CÁCH, đợi "XONG", đổi hộp. X xóa hộp vừa chụp, Q thoát.
.venv\\Scripts\\python.exe tests\\hmi2_qr_boxes.py --xem   đọc lại các khung hình đã lưu

Khung hình và nội dung mã có thể là dữ liệu cá nhân: chỉ nằm trong dist\\qr-hop trên máy này (git bỏ qua).
Màn hình lệnh chỉ in nội dung đã che; nội dung đầy đủ ở cửa sổ chụp và trong dist\\qr-hop\\ket-qua.txt.
"""
import hashlib
import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "hmi2")]

import cv2
import numpy as np
import zxingcpp

import camera_worker

OUT = ROOT / "dist" / "qr-hop"
FRAMES = 10
STEPS = (None, -4, -5, -6, -7)  # chụp thêm ở các mức phơi sáng này; None là tự động
PER_STEP = 2
SETTLE = 8                      # số hình bỏ đi sau khi đổi phơi sáng
SIZE = 8                        # số điểm ảnh mỗi ô khi nắn thẳng mã


def mask(text):
    """Đủ để biết kiểu nội dung và so hai lần đọc, không lộ nội dung."""
    shape = re.sub(r"[^\W\d_]+", "a", re.sub(r"\d+", "9", text))[:24]
    return f"[{len(text)} ky tu, dang {ascii(shape)}, #{hashlib.sha256(text.encode()).hexdigest()[:6]}]"


def pattern(n):
    """Phần cố định của mã n x n ô: 3 ô định vị, viền trắng và hai hàng nhịp. 1 đen, -1 trắng, 0 không biết."""
    grid = np.zeros((n, n), np.float32)
    grid[6, 8:n - 8] = grid[8:n - 8, 6] = np.where(np.arange(8, n - 8) % 2 == 0, 1, -1)
    eye = -np.ones((8, 8), np.float32)
    eye[:7, :7] = 1
    eye[1:6, 1:6] = -1
    eye[2:5, 2:5] = 1
    grid[:8, :8], grid[:8, -8:], grid[-8:, :8] = eye, eye[:, ::-1], eye[::-1]
    return grid


def modules(gray, corners):
    """(số ô mỗi cạnh, độ khớp 0..1) khi mã chưa đọc được; số ô là 0 nếu không chắc."""
    scores = []
    for n in range(21, 78, 4):
        side = n * SIZE
        turn = cv2.getPerspectiveTransform(corners.astype(np.float32), np.array([[0, 0], [side, 0], [side, side], [0, side]], np.float32))
        flat = cv2.resize(cv2.warpPerspective(gray, turn, (side, side)), (n, n), interpolation=cv2.INTER_AREA).astype(np.float32)
        best = 0
        for turned in range(4):
            known = np.rot90(pattern(n), turned)
            seen = known != 0
            best = max(best, -np.corrcoef(flat[seen], known[seen])[0, 1])
        scores.append((float(np.nan_to_num(best)), n))
    (first, n), (second, _) = sorted(scores, reverse=True)[:2]
    return (n if first > 0.6 and first - second > 0.05 else 0), first


def look(gray, **options):
    """Mọi mã trong hình, mọi loại: [{kind, text, error, corners, n, px, sure}]. text rỗng là thấy mà chưa đọc được."""
    codes = []
    for code in zxingcpp.read_barcodes(gray, return_errors=True, **options):
        p = code.position
        corners = np.array([[q.x, q.y] for q in (p.top_left, p.top_right, p.bottom_right, p.bottom_left)], np.float32)
        side = float(np.mean(np.linalg.norm(corners - np.roll(corners, 1, axis=0), axis=1)))
        n, sure = 0, 0.0
        if code.symbology == zxingcpp.BarcodeFormat.QRCode and side > 20:
            if code.valid and str(code.extra.get("Version", "")).isdigit():
                n, sure = 17 + 4 * int(code.extra["Version"]), 1.0
            else:
                n, sure = modules(gray, corners)
        codes.append({"kind": str(code.format), "text": code.text if code.valid else "", "error": str(code.error or ""),
                      "corners": corners, "n": n, "px": side / n if n else 0.0, "side": side, "sure": sure})
    return codes


def describe(code, full=False):
    text = (code["text"] if full else mask(code["text"])) if code["text"] else f"THAY MA NHUNG CHUA DOC DUOC ({code['error'][:40]})"
    size = f", ban {(code['n'] - 17) // 4}, {code['n']}x{code['n']} o, {code['px']:.2f} px/o" if code["n"] else f", canh {code['side']:.0f} px"
    return f"{code['kind']}: {text}{size}"


def boxes():
    return sorted(p for p in OUT.glob("hop-*") if (p / "thong-tin.json").exists())


# ---------- chụp ----------
def capture():
    index = camera_worker.find_camera()
    if index is None:
        return print("Khong tim thay camera USB.")
    camera = camera_worker.open_camera(index)
    exposure = camera_worker.Exposure(camera)
    OUT.mkdir(parents=True, exist_ok=True)
    message, window = "", "Chup hop that"
    cv2.namedWindow(window, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(window, 1280, 800)

    def grab():
        for _ in range(20):
            ok, frame = camera.read()
            if ok:
                return frame
        raise SystemExit("Mat hinh tu camera.")

    def show(frame, line, color=(0, 255, 255)):
        height, width = frame.shape[:2]
        view = cv2.resize(frame, (1280, 1280 * height // width), interpolation=cv2.INTER_AREA)
        level = view[::8, ::8].mean()
        view = cv2.convertScaleAbs(view, alpha=max(1, min(3, 90 / max(level, 1))))
        view = cv2.copyMakeBorder(view, 0, 80, 0, 0, cv2.BORDER_CONSTANT)
        cv2.putText(view, line, (15, view.shape[0] - 48), 0, 0.75, color, 2)
        cv2.putText(view, message[:110], (15, view.shape[0] - 14), 0, 0.6, (255, 255, 255), 1)
        cv2.imshow(window, view)

    try:
        while True:
            frame = grab()
            exposure.look(frame[::16, ::16].mean())
            number = max((int(p.name[4:]) for p in boxes()), default=0) + 1
            show(frame, f"HOP {number}: dat hop, bam PHIM CACH.   X = xoa hop truoc   Q = xong")
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27) or cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
                break
            if key == ord("x") and number > 1:
                shutil.rmtree(OUT / f"hop-{number - 1:02d}")
                message = f"Da xoa hop {number - 1}"
            if key != ord(" "):
                continue
            show(frame, f"HOP {number}: DANG CHUP, GIU YEN...", (0, 165, 255))
            cv2.waitKey(1)
            folder = OUT / f"hop-{number:02d}"
            shutil.rmtree(folder, ignore_errors=True)  # lần chụp dở
            folder.mkdir()
            shots = {f"{k:02d}": grab() for k in range(FRAMES)}
            settings = {"main": exposure.step if exposure.manual else None}
            for step in STEPS:
                if step is None:
                    camera.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)
                else:
                    camera.set(cv2.CAP_PROP_EXPOSURE, step)
                for _ in range(SETTLE):
                    grab()
                for k in range(PER_STEP):
                    shots[f"sang{'-auto' if step is None else step}-{k}"] = grab()
            exposure.frames = 0
            if exposure.manual:
                camera.set(cv2.CAP_PROP_EXPOSURE, exposure.step)
            else:
                exposure.auto()
            show(shots["00"], f"HOP {number}: DANG LUU, co the doi hop", (0, 165, 255))
            cv2.waitKey(1)
            for name, shot in shots.items():
                if not cv2.imwrite(str(folder / f"{name}.png"), shot, [cv2.IMWRITE_PNG_COMPRESSION, 1]):
                    raise SystemExit("Khong luu duoc khung hinh.")
            codes = look(cv2.cvtColor(shots["00"], cv2.COLOR_BGR2GRAY))
            settings["size"] = [*shots["00"].shape[1::-1]]
            (folder / "thong-tin.json").write_text(json.dumps(settings), encoding="utf-8")
            message = f"XONG hop {number}. " + ("; ".join(describe(c, True) for c in codes) or "Khong thay ma nao")
            message = message.encode("ascii", "replace").decode()
            print(f"hop {number}: " + ("; ".join(describe(c) for c in codes) or "khong thay ma nao"), flush=True)
            print("\a", end="", flush=True)
    finally:
        exposure.auto()
        camera.release()
        cv2.destroyAllWindows()
    print(f"Da co {len(boxes())} hop trong {OUT}")


# ---------- đọc lại ----------
def report():
    lines = []
    for folder in boxes():
        info = json.loads((folder / "thong-tin.json").read_text(encoding="utf-8"))
        times, found = [], {}
        for path in sorted(folder.glob("[0-9][0-9].png")):
            gray = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            began = time.perf_counter()
            zxingcpp.read_barcodes(gray, return_errors=True)
            times.append((time.perf_counter() - began) * 1000)
            for code in look(gray):
                found.setdefault((code["kind"], code["text"]), []).append(code)
        print(f"\n{folder.name}  {info['size'][0]}x{info['size'][1]}  phoi sang {info['main']}  trung vi {np.median(times):.0f} ms")
        lines.append(f"\n{folder.name}")
        if not found:
            print("   khong thay ma nao")
            lines.append("   khong thay ma nao")
        for codes in sorted(found.values(), key=len, reverse=True):
            best = max(codes, key=lambda c: c["sure"])
            print(f"   {len(codes)}/{len(times)} hinh  {describe(best)}")
            lines.append(f"   {len(codes)}/{len(times)} hinh  {describe(best, True)}")
    (OUT / "ket-qua.txt").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    report() if "--xem" in sys.argv else capture()
