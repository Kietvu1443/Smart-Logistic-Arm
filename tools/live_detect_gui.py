"""Xem live YOLO (models/best.pt) trên webcam / video / thư mục ảnh (Tkinter + OpenCV + Pillow).

Chạy: python tools/live_detect_gui.py   (hoặc python -m tools.live_detect_gui)
Logic nằm trong tools/live_core.py; file này chỉ lo giao diện.
Phím: SPACE chụp | P tạm dừng | Q/Esc thoát
"""
import logging
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk

import cv2
from PIL import Image, ImageTk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools import live_core as lc  # noqa: E402

log = logging.getLogger("live_detect_gui")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "dataset", "raw")
SETTINGS = os.path.join(ROOT, "tools", "live_detect_settings.json")
CONFIG = os.path.join(ROOT, "config.yaml")
PREVIEW_W, PREVIEW_H = 960, 600
BG, PANEL, FG, ACCENT = "#1e1e1e", "#2b2b2b", "#e6e6e6", "#3a7bd5"


def apply_dark(root):
    root.configure(bg=BG)
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, bordercolor=PANEL,
                 lightcolor=PANEL, darkcolor=PANEL, troughcolor=PANEL)
    st.configure("TLabelframe", background=BG)
    st.configure("TLabelframe.Label", background=BG, foreground=ACCENT)
    st.configure("TButton", background=PANEL, padding=4)
    st.map("TButton", background=[("active", ACCENT)])
    st.configure("TCheckbutton", background=BG)
    st.map("TCheckbutton", background=[("active", BG)])
    st.configure("TCombobox", arrowcolor=FG, selectbackground=PANEL, selectforeground=FG)
    root.option_add("*TCombobox*Listbox.background", PANEL)
    root.option_add("*TCombobox*Listbox.foreground", FG)


class App:
    def __init__(self, root):
        self.root = root
        root.title("Xem live YOLO")
        apply_dark(root)
        s = lc.load_settings(SETTINGS)
        self.src = lc.FrameSource()
        from qr.decoder import decode_qr
        self.infer = lc.InferThread(self.src, decode_qr)
        self.sources = []            # [(nhãn, kind, value)]
        self.photo = None
        self.raw = None              # khung gốc đang hiển thị (để chụp)
        self.paused = False
        self.model_ready = False
        self.origin_to_zone, self._yolo = {}, {"device": "auto", "half": True}
        try:
            from config import load_config
            cfg = load_config(CONFIG)
            self.origin_to_zone = cfg.get("origin_to_zone", {})
            self._yolo.update(cfg.get("yolo", {}))
        except OSError:
            pass

        self.v_source = tk.StringVar()
        self.v_res = tk.StringVar(value=s["resolution"])
        self.v_model = tk.StringVar(value=s["model"])
        self.v_device = tk.StringVar(value="Chưa tải model")
        self.v_conf = tk.DoubleVar(value=lc.clamp_conf(s["conf"]))
        self.v_qr = tk.BooleanVar(value=s["show_qr"])
        self.v_fps = tk.BooleanVar(value=s["show_fps"])
        self.v_mirror = tk.BooleanVar(value=s["mirror"])
        self.v_actual = tk.StringVar(value="Thực tế: -")
        self.v_stats = tk.StringVar(value="FPS: -\nSuy luận: - ms\nSố box: 0")
        self.v_qrinfo = tk.StringVar(value="QR cuối: -")
        self.v_status = tk.StringVar(value="Chưa chạy")
        self._saved_source = tuple(s["source"])

        self.infer.conf, self.infer.show_qr = self.v_conf.get(), self.v_qr.get()
        self._build()
        kind, val = self._saved_source
        if kind != "cam" and os.path.exists(str(val)):
            self.sources = [("%s: %s" % ("Video" if kind == "video" else "Thư mục", os.path.basename(str(val))), kind, val)]
        self.refresh_sources(select=self._saved_source)

        def key(fn):   # bỏ qua phím khi đang gõ trong ô nhập (đường dẫn model)
            return lambda e: None if isinstance(e.widget, ttk.Entry) else (fn(), "break")[1]
        root.bind("<space>", key(self.capture))
        for k in ("<p>", "<P>"):
            root.bind(k, key(self.toggle_pause))
        for k in ("<q>", "<Q>", "<Escape>"):
            root.bind(k, key(self.close))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._tick()

    # ---- giao diện ----
    def _build(self):
        r = self.root
        r.columnconfigure(0, weight=1)
        r.rowconfigure(0, weight=1)
        self.preview = tk.Label(r, bg="black", width=PREVIEW_W // 8, height=PREVIEW_H // 16)
        self.preview.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        p = ttk.Frame(r)
        p.grid(row=0, column=1, sticky="n", padx=6, pady=6)

        def box(title):
            f = ttk.LabelFrame(p, text=title)
            f.pack(fill="x", pady=3)
            return f

        f = box("Camera / nguồn")
        self.cb_source = ttk.Combobox(f, textvariable=self.v_source, width=34, state="readonly", takefocus=0)
        self.cb_source.grid(row=0, column=0, columnspan=2, padx=3, pady=3, sticky="ew")
        self.cb_source.bind("<<ComboboxSelected>>", lambda e: self._stop_if_running())
        ttk.Button(f, text="Làm mới", command=self.refresh_sources, takefocus=0).grid(row=1, column=0, sticky="ew", padx=3)
        ttk.Button(f, text="Video…", command=self.pick_video, takefocus=0).grid(row=1, column=1, sticky="ew", padx=3)
        ttk.Button(f, text="Thư mục ảnh…", command=self.pick_folder, takefocus=0).grid(
            row=2, column=0, columnspan=2, sticky="ew", padx=3, pady=3)

        f = box("Độ phân giải")
        ttk.Combobox(f, textvariable=self.v_res, values=lc.RESOLUTIONS, width=12, state="readonly",
                     takefocus=0).pack(side="left", padx=3, pady=3)
        ttk.Label(f, textvariable=self.v_actual).pack(side="left", padx=6)

        f = box("Model")
        g = ttk.Frame(f)
        g.pack(fill="x")
        ttk.Entry(g, textvariable=self.v_model, width=26, takefocus=0).pack(side="left", padx=3, pady=3)
        ttk.Button(g, text="…", width=3, command=self.pick_model, takefocus=0).pack(side="left")
        ttk.Label(f, textvariable=self.v_device).pack(anchor="w", padx=3)

        f = box("Hiển thị")
        tk.Scale(f, from_=0.05, to=0.95, resolution=0.05, orient="horizontal", variable=self.v_conf,
                 label="Ngưỡng tin cậy (conf)", takefocus=0, bg=BG, fg=FG, troughcolor=PANEL,
                 highlightthickness=0, command=lambda v: setattr(self.infer, "conf", float(v))).pack(fill="x")
        ttk.Checkbutton(f, text="Hiện nội dung QR", variable=self.v_qr, takefocus=0,
                        command=lambda: setattr(self.infer, "show_qr", self.v_qr.get())).pack(anchor="w")
        ttk.Checkbutton(f, text="Hiện FPS", variable=self.v_fps, takefocus=0).pack(anchor="w")
        ttk.Checkbutton(f, text="Lật gương", variable=self.v_mirror, takefocus=0).pack(anchor="w")

        g = ttk.Frame(p)
        g.pack(fill="x", pady=3)
        self.btn_start = ttk.Button(g, text="Bắt đầu", command=self.toggle_run, takefocus=0)
        self.btn_start.pack(side="left", expand=True, fill="x")
        self.btn_pause = ttk.Button(g, text="Tạm dừng (P)", command=self.toggle_pause, takefocus=0)
        self.btn_pause.pack(side="left", expand=True, fill="x")
        g = ttk.Frame(p)
        g.pack(fill="x")
        ttk.Button(g, text="Chụp (SPACE)", command=self.capture, takefocus=0).pack(side="left", expand=True, fill="x")
        ttk.Button(g, text="Mở thư mục", command=self.open_folder, takefocus=0).pack(side="left", expand=True, fill="x")

        f = box("Thống kê")
        ttk.Label(f, textvariable=self.v_stats, justify="left").pack(anchor="w", padx=3)
        ttk.Label(f, textvariable=self.v_qrinfo, justify="left", wraplength=260).pack(anchor="w", padx=3, pady=2)

        ttk.Label(r, textvariable=self.v_status, relief="sunken", anchor="w").grid(
            row=1, column=0, columnspan=2, sticky="ew")

    # ---- nguồn ----
    def refresh_sources(self, select=None):
        """Dò camera 0-5 ở luồng nền (không đơ UI)."""
        self._stop_if_running()
        self.status("Đang dò camera...")
        keep = [x for x in self.sources if x[1] != "cam"]

        def work():
            cams = lc.probe_cameras()
            self.root.after(0, lambda: self._set_sources(cams, keep, select))
        threading.Thread(target=work, daemon=True).start()

    def _set_sources(self, cams, keep, select):
        self.sources = [("Camera %d (%s)" % (i, res), "cam", i) for i, res in cams] + keep
        self.cb_source.config(values=[x[0] for x in self.sources])
        pick = next((x for x in self.sources if select and (x[1], x[2]) == tuple(select)), None) \
            or (self.sources[0] if self.sources else None)
        self.v_source.set(pick[0] if pick else "")
        self.status("Tìm thấy %d camera" % len(cams))

    def _add_source(self, label, kind, value):
        self._stop_if_running()
        self.sources = [x for x in self.sources if (x[1], x[2]) != (kind, value)] + [(label, kind, value)]
        self.cb_source.config(values=[x[0] for x in self.sources])
        self.v_source.set(label)

    def pick_video(self):
        p = filedialog.askopenfilename(filetypes=[("Video", "*.mp4 *.avi *.mov *.mkv"), ("Tất cả", "*.*")])
        if p:
            self._add_source("Video: " + os.path.basename(p), "video", p)

    def pick_folder(self):
        p = filedialog.askdirectory(initialdir=RAW)
        if p:
            self._add_source("Thư mục: " + os.path.basename(p), "folder", p)

    def pick_model(self):
        p = filedialog.askopenfilename(filetypes=[("YOLO weights", "*.pt"), ("Tất cả", "*.*")])
        if p:
            self.v_model.set(p)
            self.infer.detector = None
            self.model_ready = False

    def _current_source(self):
        return next((x for x in self.sources if x[0] == self.v_source.get()), None)

    def _stop_if_running(self):
        if self.src.running():
            self.toggle_run()

    # ---- hành động ----
    def toggle_run(self):
        if self.src.running():
            self.src.stop()
            self.infer.result = None
            self.btn_start.config(text="Bắt đầu")
            self.preview.config(image="", width=PREVIEW_W // 8, height=PREVIEW_H // 16)
            self.photo = self.raw = None
            self.status("Đã dừng")
            return
        cur = self._current_source()
        if cur is None:
            self.status("Chưa chọn nguồn")
            return
        if not self.model_ready and not self._load_model():
            return
        w, h = lc.parse_resolution(self.v_res.get())
        if not self.src.start(cur[1], cur[2], w, h):
            self.status(self.src.error)
            return
        self.paused = self.infer.paused = False
        self.btn_start.config(text="Dừng")
        self.btn_pause.config(text="Tạm dừng (P)")
        self.status("Đang chạy: " + cur[0])

    def _load_model(self):
        """Tải YOLO ở luồng nền (import torch chậm); trả về False nếu thiếu file."""
        path = self.v_model.get()
        if not os.path.exists(path):
            self.status("Không thấy model: " + path)
            return False
        self.v_device.set("Đang tải model...")
        self.status("Đang tải model...")

        def work():
            try:
                from vision.detector import YoloDetector
                d = YoloDetector(path, self._yolo["device"], self._yolo["half"])
            except Exception as e:  # noqa: BLE001 - báo lỗi lên UI thay vì chết luồng
                log.exception("load model")
                self.root.after(0, lambda: (self.v_device.set("Lỗi tải model"), self.status("Lỗi model: %s" % e)))
                return
            self.infer.detector = d
            self.model_ready = True
            self.root.after(0, lambda: self.v_device.set("Thiết bị: " + d.label))
        threading.Thread(target=work, daemon=True).start()
        return True

    def toggle_pause(self):
        if not self.src.running():
            return
        self.paused = self.infer.paused = not self.paused
        self.btn_pause.config(text="Tiếp tục (P)" if self.paused else "Tạm dừng (P)")
        self.status("Tạm dừng" if self.paused else "Đang chạy")

    def capture(self):
        if self.raw is None:
            self.status("Chưa có hình để chụp")
            return
        path = lc.save_raw(self.raw, RAW)
        self.status("Đã lưu: " + os.path.relpath(path, ROOT))

    def open_folder(self):
        d = os.path.join(RAW, "box")
        os.makedirs(d, exist_ok=True)
        if os.name == "nt":
            os.startfile(d)
        else:
            import subprocess
            subprocess.Popen(["xdg-open", d])

    def status(self, msg):
        self.v_status.set(msg)

    # ---- vòng lặp UI (không chặn) ----
    def _tick(self):
        res = self.infer.result
        if res is not None and self.src.running():
            self.raw = res.frame
            self.v_actual.set("Thực tế: %dx%d" % self.src.size)
            hud = ("%.0f FPS" % res.fps) if self.v_fps.get() else None
            img = lc.draw(res.frame, res.dets, res.qrs, self.v_mirror.get(), self.v_qr.get(), hud)
            if self.paused:
                cv2.putText(img, "PAUSED", (8, img.shape[0] - 12), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)
            h, w = img.shape[:2]
            k = min(PREVIEW_W / w, PREVIEW_H / h)
            img = cv2.resize(img, (int(w * k), int(h * k)))
            self.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)))
            self.preview.config(image=self.photo, width=0, height=0)
            self.v_stats.set("FPS: %.1f\nSuy luận: %.1f ms\nSố box: %d" % (res.fps, res.ms, len(res.dets)))
            q = self.infer.last_qr
            z = lc.zone_text(q, self.origin_to_zone) if q else None
            self.v_qrinfo.set("QR cuối: " + (q or "-") + (
                "\n→ kiện %s, từ %s, vùng %s" % (z[0], z[1], z[2] or "?") if z else ""))
        self.root.after(33, self._tick)

    def close(self):
        lc.save_settings(SETTINGS, {
            "source": list(self._current_source()[1:]) if self._current_source() else list(self._saved_source),
            "resolution": self.v_res.get(), "model": self.v_model.get(), "conf": self.v_conf.get(),
            "show_qr": self.v_qr.get(), "show_fps": self.v_fps.get(), "mirror": self.v_mirror.get()})
        self.infer.stop()
        self.src.stop()
        self.root.destroy()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
