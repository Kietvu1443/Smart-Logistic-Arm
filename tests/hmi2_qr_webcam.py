"""Đo tỉ lệ đọc QR qua webcam thật, dùng đúng đường đọc của HMI 2.0.

1. .venv\\Scripts\\python.exe tests\\hmi2_qr_webcam.py --make   tạo dist\\qr-test\\ma-qr-test.pdf (12 trang, mỗi trang một mã)
2. Mở PDF trên điện thoại hoặc in ra.
3. .venv\\Scripts\\python.exe tests\\hmi2_qr_webcam.py   đưa từng mã theo số thứ tự hiện trên cửa sổ. Phím q để dừng.

Khung hình gốc được lưu ở dist\\qr-test\\khung-hinh (xóa lần đo trước), rồi hai cách đọc cũ và mới được so trên cùng khung hình.
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "hmi2")]

import cv2
import numpy as np

import hmi2_qr_compare
import scan

CODES = [f"P{n:03d}|{o}" for n, o in enumerate(("HN", "HCM", "DN") * 4, 1)]  # 6 mã đầu giống bộ PDF cũ
FRAMES = hmi2_qr_compare.FRAMES
PER_CODE_S = 10
OUT = ROOT / "dist" / "qr-test"


def make():
    from PIL import Image, ImageDraw, ImageFont
    pages, params = [], cv2.QRCodeEncoder_Params()
    params.correction_level = cv2.QRCodeEncoder_CORRECT_LEVEL_Q  # chịu mờ tốt hơn mức L, mã vẫn 21 ô
    for number, code in enumerate(CODES, 1):
        qr = cv2.QRCodeEncoder_create(params).encode(code)
        qr = cv2.copyMakeBorder(qr, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
        page = Image.new("L", (900, 1100), 255)
        page.paste(Image.fromarray(cv2.resize(qr, (760, 760), interpolation=cv2.INTER_NEAREST)), (70, 60))
        ImageDraw.Draw(page).text((450, 930), f"{number}/12   {code}", fill=0, font=ImageFont.load_default(size=52), anchor="mm")
        pages.append(page)
    OUT.mkdir(parents=True, exist_ok=True)
    pages[0].save(OUT / "ma-qr-test.pdf", save_all=True, append_images=pages[1:], resolution=300)
    print(f"Đã tạo {OUT / 'ma-qr-test.pdf'}")


class Reader(scan.Scanner):
    """Bỏ bước tra đơn để chỉ đo camera."""

    def lookup(self, text):
        return text


def measure():
    FRAMES.mkdir(parents=True, exist_ok=True)
    for path in FRAMES.glob("*.png"):
        path.unlink()
    reader, rows = Reader(scan.WORKER + ["--luu", str(FRAMES)]), []
    reader.start()
    while not reader.picture() and not reader.error:
        time.sleep(0.05)
    print("Camera:", reader.size or reader.error, flush=True)
    for number, code in enumerate(CODES, 1):
        reader.start()
        began, wrong, elapsed, clock = time.monotonic(), [], None, time.time()
        while (now := time.monotonic()) - began < PER_CODE_S and not reader.error:
            if frame := reader.picture():
                view = cv2.flip(cv2.imdecode(np.frombuffer(frame, np.uint8), cv2.IMREAD_COLOR), 1)
                cv2.putText(view, f"{number}/12  {code}  {PER_CODE_S - now + began:.0f}s", (20, 50), 0, 1.3, (0, 255, 255), 3)
                cv2.imshow("HMI 2.0 - do QR", view)
            if cv2.waitKey(15) == ord("q"):
                reader.stop()
                return report(rows)
            if reader.order:
                if reader.order == code:
                    elapsed = now - began
                    hold = now + 1.5  # giữ thêm chút để có khung hình gốc của mã này
                    while time.monotonic() < hold:
                        reader.picture()
                        cv2.waitKey(15)
                    break
                # Mã trước còn trong khung hình thì bỏ qua; mã lạ là đọc sai.
                if reader.order not in CODES:
                    wrong.append(reader.order)
                reader.start()
        if reader.error:
            return print(reader.error)
        rows.append({"code": code, "read": elapsed is not None, "seconds": elapsed and round(elapsed, 1), "wrong": wrong,
                     "from": clock, "to": time.time()})
        print("\a" + (f"{number:2}/12 {code}: ĐỌC ĐƯỢC sau {elapsed:.1f} s" if elapsed is not None else f"{number:2}/12 {code}: KHÔNG ĐỌC ĐƯỢC"), flush=True)
    reader.stop()
    report(rows)


def report(rows):
    cv2.destroyAllWindows()
    if not rows:
        return
    good = sum(r["read"] for r in rows)
    print(f"\nTỈ LỆ: {good}/{len(rows)} = {100 * good / len(rows):.0f}%   đọc sai: {sum(len(r['wrong']) for r in rows)}")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "ket-qua.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    truth = {}
    for path in sorted(FRAMES.glob("*.png")):
        for row in rows:
            # Bỏ 2 giây đầu của mã chưa đọc được, và chỉ lấy 2 giây cuối của mã đọc được: lúc đó mã chắc chắn trong hình.
            first = row["to"] - 2 if row["read"] else row["from"] + 2
            if first <= float(path.stem) <= row["to"]:
                truth[path.name] = row["code"]
    (FRAMES / "nhan.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    if truth:
        hmi2_qr_compare.main([])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    make() if "--make" in sys.argv else measure()
