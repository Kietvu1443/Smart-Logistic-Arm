"""Ứng dụng chụp ảnh dataset YOLO (Tkinter + OpenCV + Pillow).

Chạy: python tools/capture_gui.py   (hoặc python -m tools.capture_gui)
Logic nằm trong tools/capture_core.py; file này chỉ lo giao diện.
"""
import logging
import os
import sys
import time
import tkinter as tk
from tkinter import ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools import capture_core as cc  # noqa: E402

log = logging.getLogger("capture_gui")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "dataset", "raw")
SETTINGS = os.path.join(ROOT, "tools", "capture_settings.json")
RESOLUTIONS = ["640x480", "1280x720", "1920x1080"]
PREVIEW_W = 640
FLASH_S = 0.15


class App:
    def __init__(self, root):
        self.root = root
        root.title("Chụp ảnh dataset YOLO")
        s = cc.load_settings(SETTINGS)
        self.cam = cc.CameraThread()
        self.saver = cc.Saver(RAW)
        self.prev = self.prev_t = None
        self.last_auto = self.flash_until = 0.0
        self.photo = None
        self.blur = 0.0

        self.v_cam = tk.IntVar(value=s["camera"])
        self.v_res = tk.StringVar(value=s["resolution"])
        self.v_label = tk.StringVar(value=s["label"])
        self.v_auto = tk.BooleanVar(value=s["auto"])
        self.v_interval = tk.DoubleVar(value=s["interval"])
        self.v_motion = tk.BooleanVar(value=s["motion_only"])
        self.motion_thr = s["motion_thr"]
        self.v_blur_on = tk.BooleanVar(value=s["blur_filter"])
        self.v_blur_thr = tk.DoubleVar(value=s["blur_thr"])
        self.v_target = tk.StringVar(value=str(s["target"]))
        self.v_crop = tk.BooleanVar(value=s["square_crop"])
        self.v_skip_blur = tk.BooleanVar(value=s["manual_skip_blur"])
        self.v_status = tk.StringVar(value="Chưa kết nối camera")
        self.v_counts = tk.StringVar()

        self._build()
        self._refresh_counts()
        root.bind("<space>", lambda e: (self.capture(), "break")[1])
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._tick()

    # ---- giao diện ----
    def _build(self):
        self.preview = tk.Label(self.root, bg="black", width=PREVIEW_W // 8, height=20)
        self.preview.grid(row=0, column=0, rowspan=2, padx=6, pady=6)
        p = ttk.Frame(self.root)
        p.grid(row=0, column=1, sticky="n", padx=6, pady=6)

        def box(title):
            f = ttk.LabelFrame(p, text=title)
            f.pack(fill="x", pady=3)
            return f

        f = box("Camera")
        ttk.Combobox(f, textvariable=self.v_cam, values=[0, 1, 2, 3], width=4, state="readonly",
                     takefocus=0).grid(row=0, column=0, padx=3, pady=3)
        ttk.Combobox(f, textvariable=self.v_res, values=RESOLUTIONS, width=10, state="readonly",
                     takefocus=0).grid(row=0, column=1, padx=3)
        ttk.Button(f, text="Kết nối", command=self.connect, takefocus=0).grid(row=0, column=2, padx=3)

        f = box("Nhãn")
        for i, l in enumerate(cc.LABELS):
            ttk.Radiobutton(f, text=l, value=l, variable=self.v_label, takefocus=0,
                            command=self._refresh_counts).grid(row=i // 2, column=i % 2, sticky="w", padx=6)

        ttk.Checkbutton(p, text="Cắt vuông giữa", variable=self.v_crop, takefocus=0).pack(anchor="w")
        ttk.Button(p, text="Chụp (SPACE)", command=self.capture, takefocus=0).pack(fill="x", pady=3)

        f = box("Tự động")
        ttk.Checkbutton(f, text="Chế độ tự động", variable=self.v_auto, takefocus=0).pack(anchor="w")
        tk.Scale(f, from_=0.5, to=5, resolution=0.5, orient="horizontal", variable=self.v_interval,
                 label="Khoảng cách (giây)", takefocus=0).pack(fill="x")
        ttk.Checkbutton(f, text="Chỉ chụp khi có chuyển động", variable=self.v_motion,
                        takefocus=0).pack(anchor="w")
        g = ttk.Frame(f)
        g.pack(fill="x")
        ttk.Label(g, text="Số ảnh mục tiêu (0 = không giới hạn)").pack(side="left")
        ttk.Spinbox(g, from_=0, to=100000, width=6, textvariable=self.v_target, takefocus=0,
                    command=self._refresh_counts).pack(side="left", padx=4)
        self.bar = ttk.Progressbar(f, mode="determinate")
        self.bar.pack(fill="x", pady=2)
        self.lbl_progress = ttk.Label(f, text="")
        self.lbl_progress.pack(anchor="w")

        f = box("Lọc ảnh mờ")
        ttk.Checkbutton(f, text="Bỏ ảnh mờ", variable=self.v_blur_on, takefocus=0).pack(anchor="w")
        ttk.Checkbutton(f, text="Bỏ qua lọc mờ khi chụp tay", variable=self.v_skip_blur,
                        takefocus=0).pack(anchor="w")
        tk.Scale(f, from_=0, to=500, orient="horizontal", variable=self.v_blur_thr,
                 label="Ngưỡng (Laplacian)", takefocus=0).pack(fill="x")
        self.lbl_blur = ttk.Label(f, text="Độ nét: -")
        self.lbl_blur.pack(anchor="w")

        f = box("Số lượng ảnh")
        ttk.Label(f, textvariable=self.v_counts, justify="left").pack(anchor="w")

        f = ttk.Frame(p)
        f.pack(fill="x", pady=3)
        ttk.Button(f, text="Mở thư mục", command=self.open_folder, takefocus=0).pack(side="left", expand=True, fill="x")
        ttk.Button(f, text="Xoá ảnh vừa chụp", command=self.undo, takefocus=0).pack(side="left", expand=True, fill="x")

        ttk.Label(self.root, textvariable=self.v_status, relief="sunken", anchor="w").grid(
            row=2, column=0, columnspan=2, sticky="ew")

    # ---- hành động ----
    def connect(self):
        w, h = map(int, self.v_res.get().split("x"))
        ok = self.cam.start(self.v_cam.get(), w, h)
        self.cam_state = "Camera %d đang chạy" % self.v_cam.get() if ok else "Không mở được camera"
        log.info("connect camera %s %s -> %s", self.v_cam.get(), self.v_res.get(), ok)
        self.msg = self.cam_state

    def _saved_region(self, frame):
        """Vùng sẽ được lưu: cả khung hình hoặc ô vuông giữa."""
        return cc.center_crop(frame) if self.v_crop.get() else frame

    def capture(self, auto=False):
        frame = self.cam.latest()
        if frame is None:
            self.msg = "Chưa có hình từ camera"
            return False
        score = cc.blur_score(self._saved_region(frame))
        skip_filter = not auto and self.v_skip_blur.get()   # SPACE/nút Chụp bỏ qua lọc mờ nếu bật
        if self.v_blur_on.get() and not skip_filter and score < self.v_blur_thr.get():
            self.msg = "Bỏ qua: ảnh mờ (%.0f)" % score
            return False
        path = self.saver.save(frame, self.v_label.get(), crop=self.v_crop.get())
        self.flash_until = time.monotonic() + FLASH_S
        self.msg = "Đã lưu: " + os.path.basename(path)
        self._refresh_counts()
        return True

    def undo(self):
        p = self.saver.undo_last()
        self.msg = "Đã xoá: " + os.path.basename(p) if p else "Không còn ảnh để xoá"
        self._refresh_counts()

    def open_folder(self):
        os.makedirs(RAW, exist_ok=True)
        if os.name == "nt":
            os.startfile(RAW)
        else:
            import subprocess
            subprocess.Popen(["xdg-open", RAW])

    def _refresh_counts(self):
        c = self.counts = cc.count_images(RAW)
        self._update_progress()
        self.v_counts.set("Tổng: %d\n" % sum(c.values()) + "\n".join(
            ("▶ " if l == self.v_label.get() else "   ") + "%s: %d" % (l, n) for l, n in c.items()))

    def _target(self):
        return cc.parse_target(self.v_target.get())

    def _update_progress(self):
        n, t = self.counts[self.v_label.get()], self._target()
        self.bar.config(maximum=t or 1, value=min(n, t) if t else 0)
        self.lbl_progress.config(text="%s: %d / %s" % (self.v_label.get(), n, t if t else "∞"))

    def _stop_if_done(self):
        """Tự động dừng + báo khi nhãn hiện tại đủ mục tiêu. Trả về True nếu đã dừng."""
        t = self._target()
        if self.v_auto.get() and cc.target_reached(self.counts[self.v_label.get()], t):
            self.v_auto.set(False)
            self.msg = "Hoàn thành: đủ %d ảnh cho '%s'" % (t, self.v_label.get())
            log.info("target reached: %s %d", self.v_label.get(), t)
            self.root.bell()
            return True
        return False

    # ---- vòng lặp UI (không chặn) ----
    msg = "Chưa kết nối camera"
    cam_state = "Chưa kết nối camera"

    def _tick(self):
        frame = self.cam.latest()
        now = time.monotonic()
        if frame is not None:
            self._auto(frame, now)
            self._show(frame, now)
        self.v_status.set("FPS: %.0f | %s | %s" % (self.cam.fps, self.cam_state, self.msg))
        self.root.after(33, self._tick)

    def _auto(self, frame, now):
        if self.prev is None or now - self.prev_t >= 0.3:   # khung so sánh chuyển động, cập nhật 0.3 s/lần
            moved = cc.has_motion(self.prev, frame, self.motion_thr)
            self.prev, self.prev_t = frame, now
            self.moved = moved
        if self._stop_if_done():
            return
        if self.v_auto.get() and now - self.last_auto >= self.v_interval.get():
            if self.v_motion.get() and not getattr(self, "moved", False):
                self.msg = "Bỏ qua: không có chuyển động"
            else:
                self.capture(auto=True)
                self._stop_if_done()
            self.last_auto = now

    def _show(self, frame, now):
        self.blur = cc.blur_score(self._saved_region(frame))
        ok = self.blur >= self.v_blur_thr.get()
        self.lbl_blur.config(text="Độ nét: %.0f (%s)" % (self.blur, "nét" if ok else "mờ"))
        h, w = frame.shape[:2]
        x0, y0, x1, y1 = cc.crop_box(w, h)
        img = frame.copy()
        flashing = now < self.flash_until
        cv2.rectangle(img, (x0, y0), (x1, y1), (255, 255, 255) if flashing else (0, 255, 0), max(2, w // 320))
        if flashing:
            img = cv2.addWeighted(img, 0.4, np.full_like(img, 255), 0.6, 0)  # hiệu ứng nháy trắng
        img = cv2.resize(img, (PREVIEW_W, int(h * PREVIEW_W / w)))
        self.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)))
        self.preview.config(image=self.photo, width=0, height=0)

    def close(self):
        cc.save_settings(SETTINGS, {
            "camera": self.v_cam.get(), "resolution": self.v_res.get(), "label": self.v_label.get(),
            "auto": self.v_auto.get(), "interval": self.v_interval.get(),
            "motion_only": self.v_motion.get(), "motion_thr": self.motion_thr,
            "blur_filter": self.v_blur_on.get(), "blur_thr": self.v_blur_thr.get(),
            "target": self._target(), "square_crop": self.v_crop.get(), "manual_skip_blur": self.v_skip_blur.get()})
        self.cam.stop()
        self.root.destroy()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
