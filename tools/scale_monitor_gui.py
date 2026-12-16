"""Scale Monitor cho firmware HX711 (firmware/hx711_test): xem cân, raw, tare, hiệu chuẩn, ghi CSV.

Chạy: python tools/scale_monitor_gui.py [--port COM12]   (hoặc python -m tools.scale_monitor_gui)
Logic nằm trong tools/scale_core.py; file này chỉ lo giao diện.
Không tự tare/hiệu chuẩn khi kết nối; mở cổng không reset board (DTR/RTS hạ).
"""
import argparse
import os
import queue
import sys
import time
import tkinter as tk
from tkinter import filedialog, ttk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools import scale_core as sc  # noqa: E402

BG, PANEL, FG, ACCENT = "#1e1e1e", "#2b2b2b", "#e6e6e6", "#3a7bd5"
OK, WARN, BAD = "#4caf50", "#ffb300", "#ef5350"
CHART_W, CHART_H = 640, 220
LOG_LINES = 500
STEPS = ["Bỏ trống cân, bấm Tare",
         "Đặt vật chuẩn giữa đĩa cân, nhập khối lượng (g)",
         "Chờ raw ổn định, không chạm cân",
         "Bấm Hiệu chuẩn (chỉ mở khi tín hiệu đủ lớn và ổn định)",
         "Chép hệ số vào CALIBRATION_FACTOR env esp32-s3-devkitc-1, bỏ NEEDS_RECALIBRATION, build + upload (cần duyệt)"]
FACTOR_STATES = {"unknown": ("chưa biết (firmware chưa in ra)", "#888"),
                 "provisional": ("TẠM THỜI (chưa hiệu chuẩn trên board này)", WARN),
                 "validated": ("ĐÃ XÁC NHẬN", OK),
                 "invalid": ("KHÔNG HỢP LỆ", BAD)}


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
    st.configure("TCombobox", arrowcolor=FG, selectbackground=PANEL, selectforeground=FG)
    root.option_add("*TCombobox*Listbox.background", PANEL)
    root.option_add("*TCombobox*Listbox.foreground", FG)


class App:
    def __init__(self, root, port=None):
        self.root = root
        root.title("Scale Monitor HX711")
        apply_dark(root)
        self.link = sc.SerialLink()
        self.win = sc.RollingWindow()
        self.rec = sc.Recorder()
        self.ports = []
        self.offset = None        # offset tare đã biết trong phiên này
        self.factor = None        # hệ số đang dùng trên board (biết khi firmware in ra)
        self.factor_state = "unknown"  # unknown | provisional | validated | invalid
        self.pending_delta = None  # lệch raw lúc gửi c, để đánh giá kết quả
        self.cal_wait_until = 0   # đang chờ firmware trả lời c (khóa nút)
        self.cal_done = False     # đã hiệu chuẩn hợp lệ kể từ lần tare gần nhất
        self.last = None          # Msg raw cuối

        self.v_port = tk.StringVar()
        self.v_conn = tk.StringVar(value="Chưa kết nối")
        self.v_cal = tk.StringVar(value="")
        self.v_factor = tk.StringVar(value="Hệ số: chưa biết")
        self.v_check = tk.StringVar(value="")
        self.v_hx = tk.StringVar(value="HX711: -")
        self.v_g = tk.StringVar(value="--- g")
        self.v_kg = tk.StringVar(value="--- kg")
        self.v_raw = tk.StringVar(value="raw: -")
        self.v_stats = tk.StringVar(value=self._stats_text(None))
        self.v_ref = tk.StringVar(value="223")
        self.v_rec = tk.StringVar(value="Chưa ghi")
        self.v_status = tk.StringVar(value="Sẵn sàng")

        self._build()
        self.refresh_ports(select=port)
        root.protocol("WM_DELETE_WINDOW", self.close)
        if port:
            root.after(200, self.toggle_connect)
        self._tick()

    # ---- giao diện ----
    def _build(self):
        r = self.root
        r.columnconfigure(0, weight=1)
        r.rowconfigure(0, weight=1)
        left = ttk.Frame(r)
        left.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(3, weight=1)

        d = ttk.Frame(left)
        d.grid(row=0, column=0, sticky="ew")
        self.lbl_g = tk.Label(d, textvariable=self.v_g, font=("Segoe UI", 44, "bold"), bg=BG, fg=FG, anchor="w")
        self.lbl_g.pack(side="left")
        tk.Label(d, textvariable=self.v_kg, font=("Segoe UI", 22), bg=BG, fg=FG).pack(side="left", padx=16)
        tk.Label(left, textvariable=self.v_raw, font=("Consolas", 16), bg=BG, fg=FG, anchor="w").grid(
            row=1, column=0, sticky="ew")

        self.chart = tk.Canvas(left, width=CHART_W, height=CHART_H, bg=PANEL, highlightthickness=0)
        self.chart.grid(row=2, column=0, sticky="ew", pady=4)
        self.chart.bind("<Configure>", lambda e: self._draw_chart())

        lf = ttk.LabelFrame(left, text="Serial log")
        lf.grid(row=3, column=0, sticky="nsew")
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(0, weight=1)
        self.log = tk.Text(lf, height=10, bg=PANEL, fg=FG, insertbackground=FG, font=("Consolas", 9),
                           state="disabled", wrap="none")
        self.log.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(lf, command=self.log.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.log.config(yscrollcommand=sb.set)

        p = ttk.Frame(r)
        p.grid(row=0, column=1, sticky="n", padx=6, pady=6)

        def box(title):
            f = ttk.LabelFrame(p, text=title)
            f.pack(fill="x", pady=3)
            return f

        f = box("Kết nối (%d baud)" % sc.BAUD)
        self.cb_port = ttk.Combobox(f, textvariable=self.v_port, width=34, state="readonly", takefocus=0)
        self.cb_port.grid(row=0, column=0, columnspan=2, padx=3, pady=3, sticky="ew")
        ttk.Button(f, text="Làm mới", command=self.refresh_ports, takefocus=0).grid(row=1, column=0, sticky="ew", padx=3)
        self.btn_conn = ttk.Button(f, text="Kết nối", command=self.toggle_connect, takefocus=0)
        self.btn_conn.grid(row=1, column=1, sticky="ew", padx=3)
        self.lbl_conn = ttk.Label(f, textvariable=self.v_conn, wraplength=260)
        self.lbl_conn.grid(row=2, column=0, columnspan=2, sticky="w", padx=3, pady=2)
        self.lbl_hx = ttk.Label(f, textvariable=self.v_hx)
        self.lbl_hx.grid(row=3, column=0, columnspan=2, sticky="w", padx=3)

        f = box("Tare / hiệu chuẩn")
        self.lbl_factor = ttk.Label(f, textvariable=self.v_factor, wraplength=280, justify="left",
                                    font=("Segoe UI", 10, "bold"))
        self.lbl_factor.grid(row=0, column=0, columnspan=3, sticky="w", padx=3, pady=2)
        self.step_lbls = []
        for i, text in enumerate(STEPS):
            lb = tk.Label(f, text="%d. %s" % (i + 1, text), bg=BG, fg="#888", anchor="w", justify="left",
                          wraplength=280)
            lb.grid(row=1 + i, column=0, columnspan=3, sticky="w", padx=3)
            self.step_lbls.append(lb)
        n = 1 + len(STEPS)
        ttk.Button(f, text="Tare (t)", command=self.tare, takefocus=0).grid(
            row=n, column=0, columnspan=3, sticky="ew", padx=3, pady=2)
        ttk.Label(f, text="Vật chuẩn (g):").grid(row=n + 1, column=0, sticky="w", padx=3)
        ttk.Entry(f, textvariable=self.v_ref, width=8).grid(row=n + 1, column=1, sticky="w")
        self.btn_cal = ttk.Button(f, text="Hiệu chuẩn (c)", command=self.calibrate, takefocus=0, state="disabled")
        self.btn_cal.grid(row=n + 1, column=2, padx=3, pady=2)
        self.lbl_check = ttk.Label(f, textvariable=self.v_check, wraplength=280, justify="left",
                                   font=("Consolas", 9))
        self.lbl_check.grid(row=n + 2, column=0, columnspan=3, sticky="w", padx=3)
        self.lbl_cal = ttk.Label(f, textvariable=self.v_cal, wraplength=280, justify="left")
        self.lbl_cal.grid(row=n + 3, column=0, columnspan=3, sticky="w", padx=3, pady=2)

        f = box("Raw - %d s gần nhất" % sc.WINDOW_S)
        ttk.Label(f, textvariable=self.v_stats, justify="left", font=("Consolas", 10)).pack(anchor="w", padx=3)

        f = box("Ghi raw")
        g = ttk.Frame(f)
        g.pack(fill="x")
        self.btn_rec = ttk.Button(g, text="Bắt đầu ghi", command=self.toggle_record, takefocus=0)
        self.btn_rec.pack(side="left", expand=True, fill="x", padx=3, pady=2)
        ttk.Button(g, text="Xuất CSV…", command=self.export_csv, takefocus=0).pack(
            side="left", expand=True, fill="x", padx=3)
        ttk.Label(f, textvariable=self.v_rec).pack(anchor="w", padx=3)

        ttk.Label(r, textvariable=self.v_status, relief="sunken", anchor="w").grid(
            row=1, column=0, columnspan=2, sticky="ew")

    @staticmethod
    def _stats_text(st):
        if not st:
            return "n: -\nmin: -\nmax: -\nmean: -\np2p: -"
        return "n:    %d\nmin:  %d\nmax:  %d\nmean: %.0f\np2p:  %d" % (st["n"], st["min"], st["max"], st["mean"], st["p2p"])

    # ---- kết nối ----
    def refresh_ports(self, select=None):
        self.ports = sc.list_ports()
        self.cb_port.config(values=["%s - %s" % p for p in self.ports])
        want = select or (self.v_port.get().split(" - ")[0] if self.v_port.get() else None)
        pick = next((p for p in self.ports if p[0] == want), None) \
            or next((p for p in self.ports if "Bluetooth" not in p[1]), None) \
            or (self.ports[0] if self.ports else None)
        self.v_port.set("%s - %s" % pick if pick else "")
        self.status("Tìm thấy %d cổng" % len(self.ports))

    def toggle_connect(self):
        if self.link.is_open():
            self._disconnect("Đã ngắt kết nối")
            return
        port = self.v_port.get().split(" - ")[0]
        if not port:
            self.status("Chưa chọn cổng")
            return
        try:
            self.link.open(port)
        except Exception as e:  # noqa: BLE001 - cổng bận / không tồn tại: báo lên UI
            self._set(self.v_conn, self.lbl_conn, "Không mở được %s (đang bị chương trình khác dùng?)" % port, BAD)
            self.status(str(e))
            return
        self.win.clear()
        self.offset = self.factor = self.pending_delta = self.last = None
        self.factor_state, self.cal_done, self.cal_wait_until = "unknown", False, 0
        self._set(self.v_conn, self.lbl_conn, "Đã kết nối %s @ %d (độc quyền)" % (port, sc.BAUD), OK)
        self._set(self.v_cal, self.lbl_cal, "", FG)
        self._set(self.v_hx, self.lbl_hx, "HX711: chờ dữ liệu...", FG)
        self.btn_conn.config(text="Ngắt kết nối")
        self.cb_port.config(state="disabled")
        self._log("--- mở %s" % port)
        self._send("f")   # chỉ hỏi hệ số đang dùng (firmware cũ chỉ in help); không tare/hiệu chuẩn
        self.status("Đang nhận dữ liệu (không tự tare/hiệu chuẩn)")

    def _disconnect(self, msg, color=FG):
        self.link.close()
        self.btn_conn.config(text="Kết nối")
        self.cb_port.config(state="readonly")
        self._set(self.v_conn, self.lbl_conn, msg, color)
        self._log("--- " + msg)

    # ---- lệnh ----
    def _send(self, cmd):
        if not self.link.is_open():
            self.status("Chưa kết nối")
            return False
        self.link.send(cmd)
        self._log(">> " + cmd)
        return True

    def tare(self):
        if self._send("t"):
            self.status("Đã gửi tare, chờ firmware trả lời...")

    def _readiness(self):
        return sc.cal_readiness(self.offset, self.win.last_values(sc.STABLE_N), self.v_ref.get())

    def calibrate(self):
        ok, delta, _, why = self._readiness()
        if not ok or not self.link.is_open() or time.time() < self.cal_wait_until:
            self.status(why)   # nút đã bị khóa trong các trường hợp này; chặn thêm cho chắc
            return
        cmd = sc.cal_command(self.v_ref.get())
        self.pending_delta = delta
        if self._send(cmd):
            self.cal_wait_until = time.time() + 6   # firmware đọc 2 lần trung bình (~2 s) rồi trả lời
            self.btn_cal.config(state="disabled")
            self._set(self.v_cal, self.lbl_cal, "Đã gửi %s, chờ firmware..." % cmd, FG)

    # ---- ghi ----
    def toggle_record(self):
        if self.rec.active:
            self.rec.stop()
            self.btn_rec.config(text="Bắt đầu ghi")
            self.v_rec.set("Đã dừng: %d mẫu" % len(self.rec.rows))
        else:
            self.rec.start()
            self.btn_rec.config(text="Dừng ghi")
            self.v_rec.set("Đang ghi: 0 mẫu")

    def export_csv(self):
        if not self.rec.rows:
            self.status("Chưa có mẫu để xuất")
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                            initialfile=time.strftime("scale_raw_%Y%m%d_%H%M%S.csv"))
        if path:
            n = self.rec.export(path)
            self.status("Đã xuất %d mẫu: %s" % (n, path))

    # ---- xử lý dữ liệu (luồng UI) ----
    def _handle(self, t, m):
        self._log(m.text)
        if m.kind == "raw":
            self.last = m
            self.win.add(t, m.raw)
            self.rec.add(t, m.raw, m.grams)
            self._set(self.v_hx, self.lbl_hx, "HX711: có dữ liệu", OK)
        elif m.kind == "tare":
            self.offset, self.cal_done = m.value, False
            self.status("Tare xong" + (", offset %d" % m.value if m.value is not None else " (offset không in ra)"))
        elif m.kind == "cal_warn":
            self.factor, self.factor_state = m.value, "provisional"
        elif m.kind == "factor":
            self.factor, self.factor_state = m.value, m.state
        elif m.kind == "cal":
            self._on_cal(m.value)
        elif m.kind == "rejected":
            self.factor, self.cal_wait_until, self.pending_delta = m.value, 0, None
            self._set(self.v_cal, self.lbl_cal, "Firmware TỪ CHỐI: %s. Hệ số giữ nguyên %.4f." % (m.state, m.value), BAD)
        elif m.kind == "not_found":
            self._set(self.v_hx, self.lbl_hx, "HX711: KHÔNG THẤY - kiểm tra dây", BAD)
        elif m.kind == "error":
            self._disconnect("Mất kết nối: " + m.text, BAD)

    def _on_cal(self, f):
        """Firmware có guard chỉ in dòng này khi chấp nhận; firmware cũ in cả khi vô nghĩa nên kiểm lại ở đây."""
        d, self.pending_delta, self.cal_wait_until = self.pending_delta, None, 0
        self.factor = f
        bad = f != f or f in (float("inf"), float("-inf")) or f == 0 or d is None or abs(d) < sc.MIN_CAL_DELTA
        if bad:
            self.factor_state = "invalid"
            self._set(self.v_cal, self.lbl_cal, "Hệ số %.4f KHÔNG HỢP LỆ (gửi ngoài GUI hoặc tín hiệu yếu). "
                      "Gram vô nghĩa; tare và hiệu chuẩn lại." % f, BAD)
            return
        self.factor_state, self.cal_done = "validated", True
        self._set(self.v_cal, self.lbl_cal, "Hiệu chuẩn OK: %.4f (raw lệch %+.0f). Chỉ nằm trong RAM: "
                  "làm bước 5 để lưu." % (f, d), OK)

    def _update_readout(self):
        m = self.last
        if m is None:
            return
        self.v_raw.set("raw: %d" % m.raw + ("" if self.offset is None else "   (lệch offset: %+d)" % (m.raw - self.offset)))
        if m.grams is None:
            return
        self.v_g.set("%.1f g" % m.grams)
        self.v_kg.set("%.3f kg" % (m.grams / 1000))
        self.lbl_g.config(fg=FG if self.factor_state == "validated" else WARN)

    def _refresh_cal(self):
        """Cập nhật hệ số, các bước và nút hiệu chuẩn (gọi mỗi tick)."""
        txt, col = FACTOR_STATES[self.factor_state]
        self._set(self.v_factor, self.lbl_factor,
                  "Hệ số: " + ("%.4f" % self.factor if self.factor is not None else "?") + " - " + txt, col)
        ok, delta, spread, why = self._readiness()
        if delta is None:
            self.v_check.set(why)
        else:
            self.v_check.set("Δraw %+.0f (cần ≥%d)  dao động %d\n%s" % (delta, sc.MIN_CAL_DELTA, spread, why))
        waiting = time.time() < self.cal_wait_until
        live = self.link.is_open()
        self.lbl_check.config(foreground=OK if ok else WARN)
        self.btn_cal.config(state="normal" if ok and live and not waiting else "disabled")
        done = [self.offset is not None,
                delta is not None and abs(delta) >= sc.MIN_CAL_DELTA,
                ok,
                self.cal_done,
                False]
        if self.cal_done:   # sau khi hiệu chuẩn, bước 2-3 không còn ý nghĩa (vật có thể đã nhấc ra)
            done[1] = done[2] = True
        cur = next((i for i, d in enumerate(done) if not d), None) if live else None
        for i, lb in enumerate(self.step_lbls):
            lb.config(fg=OK if done[i] else (FG if i == cur else "#888"),
                      font=("Segoe UI", 9, "bold" if i == cur else "normal"))

    def _draw_chart(self):
        c = self.chart
        c.delete("all")
        w, h = c.winfo_width() or CHART_W, c.winfo_height() or CHART_H
        pad = 46
        data = list(self.win.data)
        if len(data) < 2:
            c.create_text(w // 2, h // 2, text="Chưa có dữ liệu raw", fill=FG)
            return
        lo, hi = min(v for _, v in data), max(v for _, v in data)
        mid, span = (lo + hi) / 2, max(hi - lo, 50) * 1.2
        lo, hi = mid - span / 2, mid + span / 2
        now = data[-1][0]

        def xy(t, v):
            return pad + (w - pad - 6) * (1 - (now - t) / sc.WINDOW_S), 8 + (h - 24) * (hi - v) / (hi - lo)
        c.create_line(*[k for t, v in data for k in xy(t, v)], fill=ACCENT, width=2)
        for v in (lo, mid, hi):
            y = xy(now, v)[1]
            c.create_line(pad, y, w - 6, y, fill="#444", dash=(2, 4))
            c.create_text(pad - 4, y, text="%.0f" % v, fill=FG, anchor="e", font=("Consolas", 8))
        c.create_text(pad, h - 6, text="-%ds" % sc.WINDOW_S, fill=FG, anchor="w", font=("Consolas", 8))
        c.create_text(w - 6, h - 6, text="bây giờ", fill=FG, anchor="e", font=("Consolas", 8))

    def _tick(self):
        got_raw = False
        try:
            while True:
                t, m = self.link.q.get_nowait()
                self._handle(t, m)
                got_raw |= m.kind == "raw"
        except queue.Empty:
            pass
        self._refresh_cal()
        if got_raw:
            self._update_readout()
            self.v_stats.set(self._stats_text(self.win.stats()))
            self._draw_chart()
            if self.rec.active:
                self.v_rec.set("Đang ghi: %d mẫu" % len(self.rec.rows))
        self.root.after(50, self._tick)

    # ---- tiện ích ----
    def _set(self, var, label, text, color):
        var.set(text)
        label.config(foreground=color)

    def _log(self, line):
        self.log.config(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S ") + line + "\n")
        n = int(self.log.index("end-1c").split(".")[0])
        if n > LOG_LINES:
            self.log.delete("1.0", "%d.0" % (n - LOG_LINES))
        self.log.see("end")
        self.log.config(state="disabled")

    def status(self, msg):
        self.v_status.set(msg)

    def close(self):
        self.link.close()
        self.root.destroy()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", help="chọn sẵn cổng và kết nối, vd COM12")
    a = ap.parse_args()
    root = tk.Tk()
    App(root, a.port)
    root.mainloop()


if __name__ == "__main__":
    main()
