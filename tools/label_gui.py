"""Ứng dụng gán nhãn YOLO offline (Tkinter + Pillow).

Chạy: python -m tools.label_gui   (hoặc python tools/label_gui.py)
Logic nằm trong tools/label_core.py; file này chỉ lo giao diện.
Ảnh dataset/raw/<lớp>/x.jpg -> nhãn dataset/labeled/<lớp>/x.txt (file rỗng = đã xác nhận không có vật).
"""
import importlib.util
import logging
import os
import sys
import threading
import tkinter as tk
from dataclasses import replace
from tkinter import filedialog, messagebox, ttk

import cv2
from PIL import Image, ImageTk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools import label_core as lc  # noqa: E402

log = logging.getLogger("label_gui")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "dataset", "raw")
LABELED = os.path.join(ROOT, "dataset", "labeled")
DATA_DIR = os.path.join(ROOT, "dataset")
DATA_YAML = os.path.join(DATA_DIR, "data.yaml")
MODEL = os.path.join(ROOT, "models", "best.pt")
SETTINGS = os.path.join(ROOT, "tools", "label_settings.json")
COLORS = ["#ff4040", "#40c040", "#4080ff", "#ffb000", "#c040ff", "#00c8c8", "#ff80c0", "#a0a0a0"]
ICON = {"unlabeled": "○", "labeled": "✓", "empty": "∅"}
HANDLE = 6          # nửa cạnh ô điều khiển góc (px màn hình)
INPUT_WIDGETS = ("Entry", "TEntry", "Spinbox", "TSpinbox", "TCombobox", "Text")


class App:
    def __init__(self, root):
        self.root = root
        root.title("Gán nhãn dataset YOLO")
        root.geometry("1280x760")
        s = lc.load_settings(SETTINGS)
        self.classes = lc.load_classes(DATA_YAML)   # đọc TRƯỚC khi xuất (xuất ghi đè data.yaml)
        self.folder = s["folder"] if os.path.isdir(s["folder"]) else RAW
        self.images, self.status, self.idx = [], {}, -1
        self.img = self.photo = None
        self.iw = self.ih = 1
        self.boxes, self.hist = [], lc.History()
        self.dirty = self.empty_flag = False
        self.sel = None
        self.clip = []
        self.suggest = {}          # path -> [Box gợi ý] (chỉ trong bộ nhớ, không ghi file)
        self.hashes, self.dups = {}, set()
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0
        self.drag = None
        self.space = False
        self.mouse = (0, 0)
        self.cur_cls = 0
        self.busy = self.moved = self.user_view = False
        self.pre = []

        self.v_filter = tk.StringVar(value=s["filter"])
        self.v_status = tk.StringVar(value="Chọn thư mục ảnh")
        self.v_count = tk.StringVar()
        self.ai_ok, self.ai_reason = self._probe_ai()

        self._build()
        root.bind("<Key>", self._on_key)
        for k in "zycvZYCV":
            root.bind("<Control-%s>" % k, self._on_ctrl)
        root.bind("<KeyRelease-space>", lambda e: setattr(self, "space", False))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.load_folder(self.folder)

    # ---- giao diện ----
    def _build(self):
        r = self.root
        r.columnconfigure(1, weight=1)
        r.rowconfigure(0, weight=1)
        left = ttk.Frame(r)
        left.grid(row=0, column=0, sticky="ns", padx=4, pady=4)
        ttk.Button(left, text="Chọn thư mục…", command=self.pick_folder, takefocus=0).pack(fill="x")
        cb = ttk.Combobox(left, textvariable=self.v_filter, values=["all", "unlabeled", "labeled"],
                          state="readonly", takefocus=0)
        cb.pack(fill="x", pady=3)
        cb.bind("<<ComboboxSelected>>", lambda e: self._apply_filter())
        fr = ttk.Frame(left)
        fr.pack(fill="y", expand=True)
        self.lst = tk.Listbox(fr, width=34, exportselection=False, takefocus=0, activestyle="none")
        sb = ttk.Scrollbar(fr, command=self.lst.yview)
        self.lst.config(yscrollcommand=sb.set)
        self.lst.pack(side="left", fill="y", expand=True)
        sb.pack(side="left", fill="y")
        self.lst.bind("<<ListboxSelect>>", self._on_list)
        self.bar = ttk.Progressbar(left, mode="determinate")
        self.bar.pack(fill="x", pady=2)
        ttk.Label(left, textvariable=self.v_count).pack(anchor="w")

        mid = ttk.Frame(r)
        mid.grid(row=0, column=1, sticky="nsew")
        mid.columnconfigure(0, weight=1)
        mid.rowconfigure(0, weight=1)
        self.cv = tk.Canvas(mid, bg="#202020", highlightthickness=0, cursor="crosshair", takefocus=0)
        self.cv.grid(row=0, column=0, sticky="nsew")
        ttk.Button(mid, text="Vừa khung", command=self.fit, takefocus=0).grid(row=1, column=0, sticky="e")
        cv = self.cv
        cv.bind("<ButtonPress-1>", self._press)
        cv.bind("<B1-Motion>", self._motion)
        cv.bind("<ButtonRelease-1>", self._release)
        cv.bind("<ButtonPress-3>", self._pan_start)
        cv.bind("<B3-Motion>", self._pan_move)
        cv.bind("<MouseWheel>", self._wheel)
        cv.bind("<Motion>", self._hover)
        cv.bind("<Leave>", lambda e: self.redraw(False))
        cv.bind("<Configure>", self._on_resize)

        right = ttk.Frame(r)
        right.grid(row=0, column=2, sticky="ns", padx=4, pady=4)
        ttk.Label(right, text="Lớp (phím 1-%d)" % min(9, len(self.classes))).pack(anchor="w")
        self.lst_cls = tk.Listbox(right, height=len(self.classes), exportselection=False, takefocus=0, width=26)
        self.lst_cls.pack(fill="x")
        self.lst_cls.bind("<<ListboxSelect>>", lambda e: self._set_class(self.lst_cls.curselection()[0])
                          if self.lst_cls.curselection() else None)
        ttk.Label(right, text="Box trong ảnh").pack(anchor="w", pady=(6, 0))
        self.lst_box = tk.Listbox(right, height=8, exportselection=False, takefocus=0)
        self.lst_box.pack(fill="x")
        self.lst_box.bind("<<ListboxSelect>>", self._on_box_list)
        self.lbl_counts = tk.Frame(right)
        self.lbl_counts.pack(fill="x", pady=4)
        self.lbl_counts_rows = []
        self.btn_ai = ttk.Button(right, text="Gợi ý nhãn (AI): ảnh này", command=lambda: self.auto_label(False),
                                 takefocus=0)
        self.btn_ai_all = ttk.Button(right, text="Gợi ý nhãn (AI): tất cả chưa gán",
                                     command=lambda: self.auto_label(True), takefocus=0)
        for b in (self.btn_ai, self.btn_ai_all):
            b.pack(fill="x", pady=1)
            if not self.ai_ok:
                b.state(["disabled"])
        if not self.ai_ok:
            ttk.Label(right, text="AI tắt: " + self.ai_reason, foreground="#a00", wraplength=220).pack(anchor="w")
        ttk.Button(right, text="Kiểm tra trùng lặp", command=self.check_dups, takefocus=0).pack(fill="x", pady=1)
        ttk.Button(right, text="Xuất dataset…", command=self.export_dialog, takefocus=0).pack(fill="x", pady=1)
        ttk.Label(right, text="A/D ←/→: ảnh | 1-9: lớp | Del: xoá | E: nền\nCtrl+Z/Y: hoàn tác | Ctrl+C/V: chép box\n"
                  "Enter: nhận gợi ý | chuột phải/Space+kéo: pan",
                  foreground="#555", justify="left").pack(anchor="w", pady=6)
        for i, n in enumerate(self.classes):
            self.lst_cls.insert("end", "%d  %s" % (i + 1, n))
            self.lst_cls.itemconfig(i, foreground=COLORS[i % len(COLORS)])
        self.lst_cls.selection_set(0)
        ttk.Label(r, textvariable=self.v_status, relief="sunken", anchor="w").grid(row=1, column=0, columnspan=3,
                                                                                  sticky="ew")

    @staticmethod
    def _probe_ai():
        """Kiểm tra nhẹ (không import torch); import thật nằm trong thread."""
        if importlib.util.find_spec("ultralytics") is None:
            return False, "chưa cài ultralytics"
        if not os.path.exists(MODEL):
            return False, "thiếu models/best.pt"
        return True, ""

    # ---- thư mục / danh sách ----
    def pick_folder(self):
        d = filedialog.askdirectory(initialdir=self.folder)
        if d:
            self.load_folder(d)

    def load_folder(self, folder):
        self._save_current()
        self.folder = folder
        self.images = lc.list_images(folder)
        self.status = {p: lc.status_of(self._lp(p)) for p in self.images}
        self.hashes, self.dups, self.suggest = {}, set(), {}
        self.idx, self.shown = -1, []
        self._apply_filter()
        self._refresh_stats()
        self.v_status.set("%s: %d ảnh" % (folder, len(self.images)))

    def _lp(self, p):
        return lc.label_path(RAW, LABELED, p)

    def _apply_filter(self):
        cur = self.images[self.idx] if 0 <= self.idx < len(self.images) else None
        f = self.v_filter.get()
        self.shown = [p for p in self.images if f == "all" or (f == "unlabeled") == (self.status[p] == "unlabeled")]
        self.lst.delete(0, "end")
        for p in self.shown:
            self.lst.insert("end", self._row(p))
        if cur in self.shown:
            self._select_list(self.shown.index(cur))
        elif self.shown and (cur is None or self.idx < 0):
            self.goto(self.shown[0])

    def _row(self, p):
        return "%s%s %s" % ("⚠" if p in self.dups else " ", ICON[self.status[p]], os.path.relpath(p, self.folder))

    def _update_row(self, p):
        if p in self.shown:
            i = self.shown.index(p)
            self.lst.delete(i)
            self.lst.insert(i, self._row(p))
            if self.idx >= 0 and self.images[self.idx] == p:
                self.lst.selection_set(i)

    def _select_list(self, i):
        self.lst.selection_clear(0, "end")
        self.lst.selection_set(i)
        self.lst.see(i)

    def _on_list(self, _):
        s = self.lst.curselection()
        if s:
            self.goto(self.shown[s[0]])

    def _refresh_stats(self):
        n = len(self.images)
        done = sum(v != "unlabeled" for v in self.status.values())
        self.bar.config(maximum=max(n, 1), value=done)
        self.v_count.set("Đã gán: %d / %d" % (done, n))
        files = [self._lp(p) for p in self.images if self.status[p] == "labeled"]
        counts = lc.class_counts(files, len(self.classes))
        for w in self.lbl_counts_rows:
            w.destroy()
        self.lbl_counts_rows = []
        for i, c in enumerate(counts):
            low = c < lc.LOW_CLASS_WARN
            l = tk.Label(self.lbl_counts, anchor="w", text="%s: %d%s" % (self.classes[i], c, "  ⚠ <%d" % lc.LOW_CLASS_WARN if low else ""),
                         fg="red" if low else "black")
            l.pack(anchor="w")
            self.lbl_counts_rows.append(l)

    # ---- chuyển ảnh / lưu ----
    def goto(self, path):
        if 0 <= self.idx < len(self.images) and self.images[self.idx] == path:
            return
        self._save_current()
        self.idx = self.images.index(path)
        try:
            self.img = Image.open(path).convert("RGB")
        except OSError as e:
            log.error("cannot open %s: %s", path, e)
            self.img = Image.new("RGB", (640, 480))
        self.iw, self.ih = self.img.size
        self.boxes = lc.load_labels(self._lp(path), self.iw, self.ih)
        self.boxes += [replace(b) for b in self.suggest.get(path, [])]
        self.hist = lc.History(self.boxes)
        self.dirty = self.empty_flag = False
        self.sel = None
        parent = os.path.basename(os.path.dirname(path))
        if parent in self.classes:
            self.cur_cls = self.classes.index(parent)
        self._sync_class_list()
        if path in self.shown:
            self._select_list(self.shown.index(path))
        self.fit()
        self.v_status.set("%s  (%d/%d)  %dx%d" % (os.path.relpath(path, self.folder), self.idx + 1,
                                                  len(self.images), self.iw, self.ih))

    def _save_current(self):
        """Chỉ ghi khi đã sửa. Không bao giờ tạo nhãn rỗng chỉ vì xem ảnh; box gợi ý không được ghi."""
        if not (0 <= self.idx < len(self.images)) or not self.dirty:
            return
        p = self.images[self.idx]
        confirmed = [b for b in self.boxes if not b.suggested]
        lp = self._lp(p)
        if confirmed or self.empty_flag or os.path.exists(lp):
            lc.save_labels(lp, confirmed, self.iw, self.ih)
            self.status[p] = lc.status_of(lp)
            self._update_row(p)
            self._refresh_stats()
        self.dirty = False

    def step(self, d):
        if not self.shown:
            return
        cur = self.images[self.idx] if self.idx >= 0 else None
        i = self.shown.index(cur) + d if cur in self.shown else 0
        if 0 <= i < len(self.shown):
            self.goto(self.shown[i])

    # ---- chỉnh sửa box ----
    def _commit(self, msg=None):
        self.hist.push(self.boxes)
        self.dirty = True
        self.empty_flag = self.empty_flag and not any(not b.suggested for b in self.boxes)
        self._sync_boxlist()
        self.redraw()
        if msg:
            self.v_status.set(msg)

    def _undo_redo(self, redo):
        self.boxes = self.hist.redo() if redo else self.hist.undo()
        self.sel = None
        self.dirty = True
        self._sync_boxlist()
        self.redraw()

    def delete_selected(self):
        if self.sel is not None:
            del self.boxes[self.sel]
            self.sel = None
            self._commit()

    def toggle_empty(self):
        if self.idx < 0:
            return
        if any(not b.suggested for b in self.boxes):
            self.v_status.set("Ảnh đã có box, không thể đánh dấu nền")
            return
        self.empty_flag = not self.empty_flag
        self.dirty = True
        self.v_status.set("Đánh dấu ảnh nền (∅) — sẽ lưu khi chuyển ảnh" if self.empty_flag else "Bỏ đánh dấu nền")

    def confirm_suggestions(self):
        targets = [self.sel] if self.sel is not None and self.boxes[self.sel].suggested else \
            [i for i, b in enumerate(self.boxes) if b.suggested]
        for i in targets:
            self.boxes[i].suggested = False
        if targets:
            self._commit("Đã nhận %d gợi ý" % len(targets))

    def _set_class(self, c):
        if not 0 <= c < len(self.classes):
            return
        self.cur_cls = c
        self._sync_class_list()
        if self.sel is not None:
            self.boxes[self.sel].cls = c
            self._commit()

    def _sync_class_list(self):
        self.lst_cls.selection_clear(0, "end")
        self.lst_cls.selection_set(self.cur_cls)

    def _sync_boxlist(self):
        self.lst_box.delete(0, "end")
        for b in self.boxes:
            self.lst_box.insert("end", "%s%s %dx%d" % ("? " if b.suggested else "", self.classes[b.cls] if b.cls < len(self.classes) else b.cls,
                                                       abs(b.x2 - b.x1), abs(b.y2 - b.y1)))
        if self.sel is not None:
            self.lst_box.selection_set(self.sel)

    def _on_box_list(self, _):
        s = self.lst_box.curselection()
        if s:
            self.sel = s[0]
            self.cur_cls = self.boxes[self.sel].cls
            self._sync_class_list()
            self.redraw()

    # ---- phím tắt ----
    def _typing(self, e):
        return e.widget.winfo_class() in INPUT_WIDGETS

    def _on_key(self, e):
        if self._typing(e):
            return
        k = e.keysym.lower()
        if e.state & 0x4:   # Ctrl: xử lý ở _on_ctrl
            return
        if k == "space":
            self.space = True
        elif k in ("a", "left"):
            self.step(-1)
        elif k in ("d", "right"):
            self.step(1)
        elif k.isdigit() and k != "0":
            self._set_class(int(k) - 1)
        elif k in ("delete", "backspace"):
            self.delete_selected()
        elif k == "e":
            self.toggle_empty()
        elif k in ("return", "kp_enter"):
            self.confirm_suggestions()

    def _on_ctrl(self, e):
        if self._typing(e):
            return
        k = e.keysym.lower()
        if k == "z":
            self._undo_redo(False)
        elif k == "y":
            self._undo_redo(True)
        elif k == "c":
            self.clip = [replace(b, suggested=False) for b in self.boxes]
            self.v_status.set("Đã chép %d box" % len(self.clip))
        elif k == "v" and self.idx >= 0 and self.clip:
            self.boxes += [replace(b) for b in self.clip]
            self._commit("Đã dán %d box" % len(self.clip))

    # ---- toạ độ / hiển thị ----
    def _to_scr(self, x, y):
        return x * self.scale + self.ox, y * self.scale + self.oy

    def _to_img(self, sx, sy):
        return (sx - self.ox) / self.scale, (sy - self.oy) / self.scale

    def _on_resize(self, _):
        self.fit() if not self.user_view else self.redraw()   # giữ nguyên zoom/pan của người dùng

    def fit(self):
        self.user_view = False
        cw, ch = max(self.cv.winfo_width(), 50), max(self.cv.winfo_height(), 50)
        self.scale = min(cw / self.iw, ch / self.ih)
        self.ox, self.oy = (cw - self.iw * self.scale) / 2, (ch - self.ih * self.scale) / 2
        self.redraw()

    def redraw(self, full=True):
        cv = self.cv
        cv.delete("all")
        if self.img is None:
            return
        cw, ch = cv.winfo_width(), cv.winfo_height()
        # chỉ cắt vùng nhìn thấy rồi mới resize -> không tạo bitmap khổng lồ khi zoom lớn
        x0, y0 = max(0, int((0 - self.ox) / self.scale)), max(0, int((0 - self.oy) / self.scale))
        x1 = min(self.iw, int((cw - self.ox) / self.scale) + 2)
        y1 = min(self.ih, int((ch - self.oy) / self.scale) + 2)
        if x1 > x0 and y1 > y0:
            crop = self.img.crop((x0, y0, x1, y1))
            sz = (max(1, round((x1 - x0) * self.scale)), max(1, round((y1 - y0) * self.scale)))
            self.photo = ImageTk.PhotoImage(crop.resize(sz, Image.BILINEAR if self.scale < 1 else Image.NEAREST))
            px, py = self._to_scr(x0, y0)
            cv.create_image(px, py, image=self.photo, anchor="nw")
        for i, b in enumerate(self.boxes):
            c = COLORS[b.cls % len(COLORS)]
            a, bb = self._to_scr(b.x1, b.y1), self._to_scr(b.x2, b.y2)
            cv.create_rectangle(*a, *bb, outline=c, width=3 if i == self.sel else 2, dash=(6, 4) if b.suggested else ())
            name = self.classes[b.cls] if b.cls < len(self.classes) else str(b.cls)
            if b.conf is not None:
                name += " %.2f" % b.conf
            cv.create_text(min(a[0], bb[0]) + 3, min(a[1], bb[1]) - 2, text=name, fill=c, anchor="sw",
                           font=("Segoe UI", 10, "bold"))
            if i == self.sel:
                for hx, hy in self._corners(b):
                    cv.create_rectangle(hx - HANDLE, hy - HANDLE, hx + HANDLE, hy + HANDLE, fill=c, outline="white")
        if self.drag and self.drag[0] == "draw":
            cv.create_rectangle(*self.drag[1], *self.mouse, outline=COLORS[self.cur_cls % len(COLORS)], width=2)
        if full and self.mouse and 0 <= self.mouse[0] <= cw:
            mx, my = self.mouse
            cv.create_line(mx, 0, mx, ch, fill="#ffffff", dash=(2, 4))
            cv.create_line(0, my, cw, my, fill="#ffffff", dash=(2, 4))

    def _corners(self, b):
        (ax, ay), (bx, by) = self._to_scr(b.x1, b.y1), self._to_scr(b.x2, b.y2)
        return [(ax, ay), (bx, ay), (ax, by), (bx, by)]

    def _hover(self, e):
        self.mouse = (e.x, e.y)
        self.redraw()

    # ---- chuột ----
    def _hit(self, sx, sy):
        """(chỉ số box, góc|None) tại điểm màn hình; ưu tiên ô điều khiển của box đang chọn."""
        if self.sel is not None:
            for k, (hx, hy) in enumerate(self._corners(self.boxes[self.sel])):
                if abs(sx - hx) <= HANDLE + 2 and abs(sy - hy) <= HANDLE + 2:
                    return self.sel, k
        ix, iy = self._to_img(sx, sy)
        for i in reversed(range(len(self.boxes))):
            b = self.boxes[i]
            if min(b.x1, b.x2) <= ix <= max(b.x1, b.x2) and min(b.y1, b.y2) <= iy <= max(b.y1, b.y2):
                return i, None
        return None, None

    def _press(self, e):
        if self.img is None:
            return
        self.mouse = (e.x, e.y)
        if self.space:
            return self._pan_start(e)
        i, corner = self._hit(e.x, e.y)
        if i is None:
            self.sel = None
            self.drag = ("draw", (e.x, e.y))
        else:
            self.sel = i
            self.cur_cls = self.boxes[i].cls
            self._sync_class_list()
            ix, iy = self._to_img(e.x, e.y)
            b = self.boxes[i]
            b.x1, b.x2 = sorted((b.x1, b.x2))
            b.y1, b.y2 = sorted((b.y1, b.y2))
            if corner is not None:   # giữ cố định góc đối diện
                self.drag = ("resize", b.x2 if corner % 2 == 0 else b.x1, b.y2 if corner < 2 else b.y1)
            else:
                self.drag = ("move", ix, iy)
            self.moved = False
            self.pre = [replace(x) for x in self.boxes]
        self._sync_boxlist()
        self.redraw()

    def _motion(self, e):
        self.mouse = (e.x, e.y)
        d = self.drag
        if d is None:
            return
        if d[0] == "pan":
            return self._pan_move(e)
        if d[0] in ("move", "resize"):
            b, (ix, iy) = self.boxes[self.sel], self._to_img(e.x, e.y)
            ix, iy = min(max(ix, 0), self.iw), min(max(iy, 0), self.ih)
            if d[0] == "move":
                dx, dy = ix - d[1], iy - d[2]
                dx = max(-min(b.x1, b.x2), min(self.iw - max(b.x1, b.x2), dx))
                dy = max(-min(b.y1, b.y2), min(self.ih - max(b.y1, b.y2), dy))
                b.x1, b.x2, b.y1, b.y2 = b.x1 + dx, b.x2 + dx, b.y1 + dy, b.y2 + dy
                self.drag = ("move", d[1] + dx, d[2] + dy)
            else:
                b.x1, b.x2 = sorted((d[1], ix))
                b.y1, b.y2 = sorted((d[2], iy))
            self.moved = True
        self.redraw()

    def _release(self, e):
        d, self.drag = self.drag, None
        if d is None:
            return
        if d[0] == "draw":
            a = self._to_img(*d[1])
            b = lc.clamp_box(lc.Box(self.cur_cls, *a, *self._to_img(e.x, e.y)), self.iw, self.ih)
            if lc.is_valid(b):
                self.boxes.append(b)
                self.sel = len(self.boxes) - 1
                self._commit()
            else:
                self.redraw()
        elif d[0] in ("move", "resize") and getattr(self, "moved", False):
            b = lc.clamp_box(self.boxes[self.sel], self.iw, self.ih)
            if not lc.is_valid(b):
                self.boxes = self.pre   # kích thước quá nhỏ: huỷ thao tác
                self.sel = None
                self._sync_boxlist()
                self.redraw()
                return
            b.suggested = False
            self.boxes[self.sel] = b
            self._commit()
        else:
            self.redraw()

    def _pan_start(self, e):
        self.drag = ("pan", e.x, e.y)

    def _pan_move(self, e):
        d = self.drag
        if d and d[0] == "pan":
            self.ox += e.x - d[1]
            self.oy += e.y - d[2]
            self.user_view = True
            self.drag = ("pan", e.x, e.y)
            self.redraw()

    def _wheel(self, e):
        if self.img is None:
            return
        f = 1.15 if e.delta > 0 else 1 / 1.15
        new = min(max(self.scale * f, 0.05), 20)
        f = new / self.scale
        self.ox, self.oy = e.x - (e.x - self.ox) * f, e.y - (e.y - self.oy) * f
        self.scale = new
        self.user_view = True
        self.redraw()

    # ---- AI gợi ý ----
    def auto_label(self, all_unlabeled):
        if self.busy or not self.ai_ok:
            return
        self._save_current()
        paths = [p for p in self.images if self.status[p] == "unlabeled"] if all_unlabeled else \
            ([self.images[self.idx]] if self.idx >= 0 else [])
        if not paths:
            return
        self.busy = True
        self.v_status.set("Đang chạy AI…")
        threading.Thread(target=self._ai_worker, args=(paths,), daemon=True).start()

    def _ai_worker(self, paths):
        try:
            from ultralytics import YOLO   # import chậm / có thể lỗi môi trường -> bắt mọi Exception
            model = YOLO(MODEL)
            for n, p in enumerate(paths):
                r = model(p, verbose=False)[0]
                bs = [lc.Box(int(c), *map(float, xy), conf=float(cf), suggested=True)
                      for xy, c, cf in zip(r.boxes.xyxy.tolist(), r.boxes.cls.tolist(), r.boxes.conf.tolist())]
                self.root.after(0, self._ai_result, p, bs, n + 1, len(paths))
            self.root.after(0, self._ai_done, None)
        except Exception as ex:   # noqa: BLE001
            log.error("auto-label failed: %r", ex)
            self.root.after(0, self._ai_done, ex)

    def _ai_result(self, p, boxes, n, total):
        self.suggest[p] = boxes
        if 0 <= self.idx < len(self.images) and self.images[self.idx] == p:
            self.boxes = [b for b in self.boxes if not b.suggested] + [replace(b) for b in boxes]
            self.hist.push(self.boxes)
            self._sync_boxlist()
            self.redraw()
        self.v_status.set("AI: %d/%d" % (n, total))

    def _ai_done(self, err):
        self.busy = False
        if err is not None:
            self.ai_ok = False
            for b in (self.btn_ai, self.btn_ai_all):
                b.state(["disabled"])
            messagebox.showerror("AI không chạy được", "%r\n\nGợi ý nhãn bị tắt." % err)
        else:
            self.v_status.set("AI xong. Enter để nhận gợi ý (nét đứt).")

    # ---- trùng lặp ----
    def check_dups(self):
        if self.busy or not self.images:
            return
        self.busy = True
        self.v_status.set("Đang kiểm tra trùng lặp…")
        threading.Thread(target=self._dup_worker, daemon=True).start()

    def _dup_worker(self):
        try:
            for p in self.images:
                if p not in self.hashes:
                    g = cv2.imread(p, cv2.IMREAD_REDUCED_GRAYSCALE_4)
                    if g is not None:
                        self.hashes[p] = lc.dhash(g)
            groups = [g for g in lc.group_duplicates(dict(self.hashes)) if len(g) > 1]
            self.root.after(0, self._dup_done, groups)
        except Exception as ex:   # noqa: BLE001
            log.error("dup check failed: %r", ex)
            self.root.after(0, self._dup_done, [])

    def _dup_done(self, groups):
        self.busy = False
        self.dups = {p for g in groups for p in g}
        self._apply_filter()
        self.v_status.set("Trùng lặp: %d nhóm, %d ảnh (⚠)" % (len(groups), len(self.dups)))

    # ---- xuất dataset ----
    def export_dialog(self):
        self._save_current()
        w = tk.Toplevel(self.root)
        w.title("Xuất dataset")
        w.transient(self.root)
        vs = [tk.StringVar(value=v) for v in ("0.8", "0.15", "0.05", "0")]
        for i, (t, v) in enumerate(zip(("train", "val", "test", "seed"), vs)):
            ttk.Label(w, text=t).grid(row=i, column=0, padx=6, pady=2)
            ttk.Entry(w, textvariable=v, width=8).grid(row=i, column=1, padx=6)

        def go():
            try:
                ratios = tuple(float(v.get()) for v in vs[:3])
                seed = int(vs[3].get())
                assert all(r >= 0 for r in ratios) and abs(sum(ratios) - 1) < 1e-6
            except (ValueError, AssertionError):
                return messagebox.showerror("Sai tham số", "Tỉ lệ phải >= 0 và tổng = 1; seed là số nguyên.", parent=w)
            if os.path.isdir(os.path.join(DATA_DIR, "images")) and not messagebox.askyesno(
                    "Ghi đè?", "Sẽ XOÁ dataset/images|labels/{train,val,test} cũ và ghi lại data.yaml. Tiếp tục?", parent=w):
                return
            w.destroy()
            self.busy = True
            self.v_status.set("Đang xuất…")
            threading.Thread(target=self._export_worker, args=(ratios, seed), daemon=True).start()

        ttk.Button(w, text="Xuất", command=go).grid(row=4, column=0, columnspan=2, pady=6)

    def _export_worker(self, ratios, seed):
        try:
            res = lc.export_dataset(LABELED, RAW, DATA_DIR, ratios, seed, self.classes, images=lc.list_images(RAW))
            self.root.after(0, self._export_done, res, None)
        except Exception as ex:   # noqa: BLE001
            log.error("export failed: %r", ex)
            self.root.after(0, self._export_done, None, ex)

    def _export_done(self, res, err):
        self.busy = False
        if err:
            messagebox.showerror("Xuất thất bại", repr(err))
        else:
            msg = "Xuất xong: train %(train)d, val %(val)d, test %(test)d; bỏ qua %(skipped)d ảnh chưa gán" % res
            self.v_status.set(msg)
            messagebox.showinfo("Xuất dataset", msg)

    def close(self):
        self._save_current()
        lc.save_settings(SETTINGS, {"folder": self.folder, "filter": self.v_filter.get()})
        self.root.destroy()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
