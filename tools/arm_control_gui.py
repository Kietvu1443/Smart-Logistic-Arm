"""Robot Arm Control (Phase 2): điều khiển TỪNG servo qua firmware/arm_control.

Chạy: python tools/arm_control_gui.py [--port COM12] [--mock]   (hoặc python -m tools.arm_control_gui)
--mock: không cần phần cứng, dùng firmware mô phỏng tools/arm_sim.py (có nút giả lập lỗi).
Logic nằm trong tools/arm_core.py; file này chỉ lo giao diện.

An toàn:
- Kết nối KHÔNG gửi lệnh chuyển động, không ARM, không heartbeat (chỉ hỏi STATUS).
- Heartbeat chỉ chạy sau khi bấm ARM; GUI treo / đóng / rút cáp -> firmware tự DISARM sau 1 s.
- INIT là chuyển động vật lý NGAY LẬP TỨC: luôn hỏi xác nhận, không có xung mặc định.
- STOP / DISARM / watchdog ngắt PWM: servo mất lực giữ, tay có thể RƠI.
- STOP phần mềm KHÔNG thay cho công tắc ngắt nguồn khẩn cấp vật lý.
"""
import argparse
import os
import queue
import sys
import time
import tkinter as tk
from tkinter import messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools import arm_core as ac  # noqa: E402
from tools.scale_monitor_gui import ACCENT, BAD, BG, FG, OK, PANEL, WARN, apply_dark  # noqa: E402

LOG_LINES = 500
GREY = "#888"
STATE_COLORS = {"DISARMED": OK, "STOPPED": OK, "ARMED": WARN, "FAULT": BAD, None: GREY}
WARNING_TEXT = ("STOP / DISARM / mất heartbeat ngắt PWM: servo MẤT LỰC GIỮ, tay có thể RƠI - đỡ tay trước.\n"
                "STOP phần mềm KHÔNG thay cho công tắc ngắt nguồn khẩn cấp vật lý.")
MOCK_ACTIONS = [("Lỗi I2C (liên tục)", "#i2c fail"), ("Lỗi I2C 1 lần", "#i2c failnext 1"),
                ("I2C bình thường", "#i2c ok"), ("Mất nguồn PCA9685", "#pca reset"), ("Reset ESP32", "#reset"),
                ("Rút cáp USB", "unplug")]


class App:
    def __init__(self, root, port=None, mock=False):
        self.root = root
        root.title("Robot Arm Control - Phase 2 (1 servo)" + (" [MÔ PHỎNG]" if mock else ""))
        apply_dark(root)
        self.mock = mock
        self.link = None
        self.closed = False
        self.sim_fw = None
        self.model = ac.ArmModel()
        self.hb_on = False
        self.arm_pending_until = 0
        self.last_st_text = None
        self.ports = []

        self.v_port = tk.StringVar()
        self.v_conn = tk.StringVar(value="Chưa kết nối")
        self.v_state = tk.StringVar(value="-")
        self.v_safety = tk.StringVar(value="")
        self.v_sel = tk.IntVar(value=-1)
        self.v_lim = [tk.StringVar() for _ in range(4)]
        self.v_init_us = tk.StringVar()
        self.v_init_hint = tk.StringVar()
        self.v_status = tk.StringVar(value="Sẵn sàng")

        self._build()
        self.refresh_ports(select=port)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind_all("<Escape>", lambda e: self.stop())
        self.v_init_us.trace_add("write", lambda *a: self._init_hint())
        if port:
            root.after(200, self.toggle_connect)
        self._tick()
        self._hb_tick()

    # ---- giao diện ----
    def _build(self):
        r = self.root
        r.columnconfigure(1, weight=1)
        r.rowconfigure(0, weight=1)

        p = ttk.Frame(r)
        p.grid(row=0, column=0, sticky="ns", padx=6, pady=6)

        def box(parent, title):
            f = ttk.LabelFrame(parent, text=title)
            f.pack(fill="x", pady=3)
            return f

        f = box(p, "Kết nối (%d baud)" % ac.BAUD)
        self.cb_port = ttk.Combobox(f, textvariable=self.v_port, width=34, state="readonly", takefocus=0)
        self.cb_port.grid(row=0, column=0, columnspan=2, padx=3, pady=3, sticky="ew")
        ttk.Button(f, text="Làm mới", command=self.refresh_ports, takefocus=0).grid(row=1, column=0, sticky="ew", padx=3)
        self.btn_conn = ttk.Button(f, text="Kết nối", command=self.toggle_connect, takefocus=0)
        self.btn_conn.grid(row=1, column=1, sticky="ew", padx=3)
        self.lbl_conn = ttk.Label(f, textvariable=self.v_conn, wraplength=280)
        self.lbl_conn.grid(row=2, column=0, columnspan=2, sticky="w", padx=3, pady=2)

        f = box(p, "An toàn")
        self.lbl_state = tk.Label(f, textvariable=self.v_state, font=("Segoe UI", 20, "bold"), bg=BG, fg=GREY)
        self.lbl_state.pack(fill="x")
        self.lbl_safety = ttk.Label(f, textvariable=self.v_safety, justify="left", font=("Consolas", 9))
        self.lbl_safety.pack(anchor="w", padx=3)
        self.btn_stop = tk.Button(f, text="STOP  (Esc)", command=self.stop, bg="#c62828", fg="white",
                                  activebackground="#e53935", font=("Segoe UI", 18, "bold"), height=2, takefocus=0)
        self.btn_stop.pack(fill="x", padx=3, pady=4)
        g = ttk.Frame(f)
        g.pack(fill="x")
        self.btn_arm = tk.Button(g, text="ARM", command=self.arm, bg="#2e7d32", fg="white",
                                 font=("Segoe UI", 13, "bold"), takefocus=0)
        self.btn_arm.pack(side="left", expand=True, fill="x", padx=3)
        self.btn_disarm = tk.Button(g, text="DISARM", command=self.disarm, bg="#ef6c00", fg="white",
                                    font=("Segoe UI", 13, "bold"), takefocus=0)
        self.btn_disarm.pack(side="left", expand=True, fill="x", padx=3)
        self.btn_clear = ttk.Button(f, text="Xóa lỗi (CLEAR, kiểm tra lại PCA9685)", command=self.clear, takefocus=0)
        self.btn_clear.pack(fill="x", padx=3, pady=3)
        tk.Label(f, text=WARNING_TEXT, bg=BG, fg=WARN, wraplength=290, justify="left",
                 font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=3, pady=2)

        if self.mock:
            f = box(p, "Mô phỏng lỗi (chỉ --mock)")
            for i, (text, line) in enumerate(MOCK_ACTIONS):
                ttk.Button(f, text=text, takefocus=0, command=lambda ln=line: self._inject(ln)).grid(
                    row=i // 2, column=i % 2, sticky="ew", padx=3, pady=1)

        m = ttk.Frame(r)
        m.grid(row=0, column=1, sticky="nsew", padx=6, pady=6)
        m.columnconfigure(0, weight=1)
        m.rowconfigure(4, weight=1)

        f = ttk.LabelFrame(m, text="Khớp - chọn 1 khớp (chỉ 1 kênh PWM được bật cùng lúc)")
        f.grid(row=0, column=0, sticky="ew")
        heads = ["", "Khớp", "Kênh", "Giới hạn (µs / °)", "Khởi tạo", "Góc LỆNH", "Vị trí THỰC",
                 "Home tham chiếu (chưa kiểm chứng)"]
        for c, h in enumerate(heads):
            ttk.Label(f, text=h, font=("Segoe UI", 9, "bold")).grid(row=0, column=c, sticky="w", padx=4)
        self.rows = []
        for j in range(ac.NJ):
            rb = ttk.Radiobutton(f, variable=self.v_sel, value=j, command=lambda j=j: self.select(j), takefocus=0)
            rb.grid(row=1 + j, column=0)
            ttk.Label(f, text=ac.JOINT_NAMES[j]).grid(row=1 + j, column=1, sticky="w", padx=4)
            ttk.Label(f, text="CH%d" % ac.CHANNELS[j]).grid(row=1 + j, column=2, sticky="w", padx=4)
            lim, ini = ttk.Label(f, font=("Consolas", 9)), ttk.Label(f)
            cmd = tk.Label(f, font=("Consolas", 12, "bold"), bg=BG, fg=FG, width=18, anchor="w")
            lim.grid(row=1 + j, column=3, sticky="w", padx=4)
            ini.grid(row=1 + j, column=4, sticky="w", padx=4)
            cmd.grid(row=1 + j, column=5, sticky="w", padx=4)
            tk.Label(f, text="không đo (không có phản hồi)", bg=BG, fg=GREY).grid(row=1 + j, column=6, sticky="w",
                                                                                  padx=4)
            tk.Label(f, text="%d° / %d µs" % (ac.REF_HOME_DEG[j], ac.REF_HOME_US[j]), bg=BG, fg=GREY).grid(
                row=1 + j, column=7, sticky="w", padx=4)
            self.rows.append({"rb": rb, "lim": lim, "init": ini, "cmd": cmd})

        f = ttk.LabelFrame(m, text="1. Giới hạn khớp đang chọn (chỉ khi DISARMED/STOPPED; vượt giới hạn = bị TỪ CHỐI)")
        f.grid(row=1, column=0, sticky="ew", pady=3)
        for i, name in enumerate(("min µs", "max µs", "min °", "max °")):
            ttk.Label(f, text=name).grid(row=0, column=2 * i, padx=3)
            ttk.Entry(f, textvariable=self.v_lim[i], width=7).grid(row=0, column=2 * i + 1, padx=3)
        self.btn_lim = ttk.Button(f, text="Xác nhận giới hạn (LIM)", command=self.confirm_limits, takefocus=0)
        self.btn_lim.grid(row=0, column=8, padx=6, pady=3)

        f = ttk.LabelFrame(m, text="2. Xung ban đầu - INIT là CHUYỂN ĐỘNG NGAY (không có giá trị mặc định nào an toàn)")
        f.grid(row=2, column=0, sticky="ew", pady=3)
        ttk.Label(f, text="Xung (µs):").grid(row=0, column=0, padx=3)
        ttk.Entry(f, textvariable=self.v_init_us, width=7).grid(row=0, column=1, padx=3)
        ttk.Label(f, textvariable=self.v_init_hint, width=26).grid(row=0, column=2, padx=3)
        self.btn_init = tk.Button(f, text="INIT - servo sẽ chuyển động", command=self.init_joint, bg="#6a1b9a",
                                  fg="white", font=("Segoe UI", 10, "bold"), takefocus=0)
        self.btn_init.grid(row=0, column=3, padx=6, pady=3)
        ttk.Button(f, text="Điền xung home tham chiếu", command=self.fill_reference, takefocus=0).grid(
            row=1, column=0, columnspan=3, sticky="w", padx=3, pady=2)
        self.btn_rel = ttk.Button(f, text="Nhả khớp (REL - mất lực giữ)", command=self.release, takefocus=0)
        self.btn_rel.grid(row=0, column=4, padx=6)

        f = ttk.LabelFrame(m, text="3. Di chuyển từng bước (độ, góc LỆNH)")
        f.grid(row=3, column=0, sticky="ew", pady=3)
        self.step_btns = []
        for i, d in enumerate(ac.STEPS):
            b = ttk.Button(f, text="%+d°" % d, width=6, takefocus=0, command=lambda d=d: self.step(d))
            b.grid(row=0, column=i, padx=4, pady=4)
            self.step_btns.append(b)
        ttk.Label(f, text="Tốc độ (°/s):").grid(row=1, column=0, columnspan=2, sticky="e")
        self.v_spd = tk.IntVar(value=ac.SPD_DEFAULT)
        self.sc_spd = tk.Scale(f, from_=ac.SPD_MIN, to=ac.SPD_MAX, orient="horizontal", variable=self.v_spd,
                               length=220, bg=BG, fg=FG, highlightthickness=0, troughcolor=PANEL, takefocus=0)
        self.sc_spd.grid(row=1, column=2, columnspan=4, sticky="w")
        self.spd_drag = False
        self.sc_spd.bind("<ButtonPress-1>", lambda e: setattr(self, "spd_drag", True))
        self.sc_spd.bind("<ButtonRelease-1>", lambda e: self.set_speed())
        ttk.Label(f, text="(chỉ áp cho STEP; INIT là bước nhảy, không giới hạn tốc độ được)", foreground=GREY).grid(
            row=1, column=6, columnspan=4, sticky="w")
        ttk.Label(f, text="   Pose (Phase 3):").grid(row=0, column=7)
        self.btn_rec = ttk.Button(f, text="Ghi pose", state="disabled", takefocus=0)
        self.btn_rec.grid(row=0, column=8, padx=3)
        self.btn_play = ttk.Button(f, text="Phát lại", state="disabled", takefocus=0)
        self.btn_play.grid(row=0, column=9, padx=3)

        lf = ttk.LabelFrame(m, text="Serial log (không ghi HB; ST chỉ ghi khi đổi)")
        lf.grid(row=4, column=0, sticky="nsew")
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(0, weight=1)
        self.log = tk.Text(lf, height=12, bg=PANEL, fg=FG, insertbackground=FG, font=("Consolas", 9),
                           state="disabled", wrap="none")
        self.log.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(lf, command=self.log.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.log.config(yscrollcommand=sb.set)

        ttk.Label(r, textvariable=self.v_status, relief="sunken", anchor="w").grid(
            row=1, column=0, columnspan=2, sticky="ew")

    # ---- kết nối ----
    def refresh_ports(self, select=None):
        try:
            self.ports = ac.list_ports()
        except Exception:  # noqa: BLE001 - thiếu pyserial vẫn cho chạy --mock
            self.ports = []
        if self.mock:
            self.ports = [(ac.SimLink.PORT, "firmware mô phỏng")] + self.ports
        self.cb_port.config(values=["%s - %s" % p for p in self.ports])
        want = select or (self.v_port.get().split(" - ")[0] if self.v_port.get() else None)
        pick = next((p for p in self.ports if p[0] == want), None) \
            or next((p for p in self.ports if "Bluetooth" not in p[1]), None) \
            or (self.ports[0] if self.ports else None)
        self.v_port.set("%s - %s" % pick if pick else "")
        self.status("Tìm thấy %d cổng" % len(self.ports))

    def connected(self):
        return self.link is not None and self.link.is_open()

    def toggle_connect(self):
        if self.connected():
            if self._confirm_torque_loss("Ngắt kết nối"):
                self._disconnect("Đã ngắt kết nối")
            return
        port = self.v_port.get().split(" - ")[0]
        if not port:
            self.status("Chưa chọn cổng")
            return
        self.link = ac.SimLink(self.sim_fw) if port == ac.SimLink.PORT else ac.SerialLink()
        try:
            self.link.open(port)
        except Exception as e:  # noqa: BLE001 - cổng bận / không tồn tại: báo lên UI
            self.link = None
            self._set(self.v_conn, self.lbl_conn, "Không mở được %s (Scale Monitor hoặc chương trình khác đang "
                      "giữ cổng?)" % port, BAD)
            self.status(str(e))
            return
        if isinstance(self.link, ac.SimLink):
            self.sim_fw = self.link.fw     # nối lại MOCK = cùng board (như cắm lại cáp)
        self.model.reset()
        self.hb_on = False
        self.last_st_text = None
        self._set(self.v_conn, self.lbl_conn, "Đã kết nối %s - chờ firmware..." % port, OK)
        self.btn_conn.config(text="Ngắt kết nối")
        self.cb_port.config(state="disabled")
        self._log("--- mở %s (không ARM, không heartbeat, không chuyển động)" % port)
        self._send("STATUS")   # chỉ hỏi trạng thái
        self.status("Đã kết nối. Firmware không tự ARM lại; mọi khớp phải INIT lại sau reset/STOP/DISARM.")

    def _disconnect(self, msg, color=FG, send_disarm=True):
        self.hb_on = False
        if send_disarm and self.connected() and self.model.state == "ARMED":
            self._send("DISARM")
        if self.link:
            self.link.close()
        self.link = None
        self.btn_conn.config(text="Kết nối")
        self.cb_port.config(state="readonly")
        self._set(self.v_conn, self.lbl_conn, msg, color)
        self._log("--- " + msg)

    def _confirm_torque_loss(self, action):
        if self.model.state != "ARMED" or not self.connected():
            return True
        return messagebox.askyesno(action, "%s sẽ DISARM: PWM bị ngắt, servo mất lực giữ, tay có thể RƠI.\n"
                                           "Đỡ tay trước. Tiếp tục?" % action, icon="warning", default="no")

    # ---- lệnh ----
    def _send(self, cmd, log=True):
        if not self.connected():
            self.status("Chưa kết nối")
            return False
        try:
            self.link.send(cmd)
        except Exception as e:  # noqa: BLE001
            self._disconnect("Lỗi gửi: %s" % e, BAD)
            return False
        if log:
            self._log(">> " + cmd)
        return True

    def _inject(self, line):
        if line == "unplug":   # rút cáp: không gửi DISARM, firmware tự DISARM nhờ watchdog
            if self.connected():
                self._disconnect("[mô phỏng] rút cáp (không gửi DISARM)", WARN, send_disarm=False)
            return
        if self.connected() and hasattr(self.link, "inject"):
            self.link.inject(line)
            self._log("[mô phỏng] " + line)

    def stop(self):
        self.hb_on = False
        if self._send("STOP"):
            self.status("STOP đã gửi: chờ firmware xác nhận đầu ra OFF")

    def disarm(self):
        self.hb_on = False
        self._send("DISARM")

    def arm(self):
        if not gates_ok(self, "arm"):
            return
        self.hb_on = True
        self.arm_pending_until = time.time() + 2
        self._send("HB", log=False)
        self._send("ARM")

    def clear(self):
        self._send("CLEAR")

    def select(self, j):
        self.v_sel.set(self.model.sel)   # radio chỉ đổi khi firmware xác nhận
        try:
            self._send(ac.cmd_sel(j))
        except ValueError as e:
            self.status(str(e))

    def confirm_limits(self):
        j = self.model.sel
        try:
            cmd = ac.cmd_lim(j, *[v.get() for v in self.v_lim])
        except ValueError as e:
            self.status(str(e))
            return
        if messagebox.askyesno("Xác nhận giới hạn", "Khớp %s (CH%d): %s\n\nGiới hạn này đã được kiểm tra trên cơ khí "
                               "thật? Firmware TỪ CHỐI mọi lệnh ngoài giới hạn (không kẹp)." % (
                                   ac.JOINT_NAMES[j], ac.CHANNELS[j], cmd), default="no"):
            self._send(cmd)

    def _init_hint(self):
        try:
            us = int(self.v_init_us.get())
            self.v_init_hint.set("= %.1f° (ánh xạ danh định)" % ac.deg_from_us(us))
        except ValueError:
            self.v_init_hint.set("nhập xung đã đo là an toàn")

    def fill_reference(self):
        """Chỉ điền ô nhập; không gửi gì. INIT vẫn cần giới hạn đã xác nhận + hộp thoại."""
        j = self.model.sel
        if not 0 <= j < ac.NJ:
            self.status("Chưa chọn khớp")
            return
        self.v_init_us.set(str(ac.REF_HOME_US[j]))
        self.status("Đã điền %d µs (tham chiếu firmware gốc, CHƯA kiểm chứng trên cơ khí này)" % ac.REF_HOME_US[j])

    def init_joint(self):
        j = self.model.sel
        if not gates_ok(self, "init"):
            return
        try:
            cmd = ac.cmd_init(j, self.v_init_us.get(), self.model.joints[j])
        except ValueError as e:
            self.status(str(e))
            return
        us = int(cmd.split()[2])
        msg = ("INIT xuất xung %d µs (≈%.1f° danh định) lên %s (CH%d) NGAY LẬP TỨC.\n\n"
               "Servo đang ở vị trí KHÔNG BIẾT: nó có thể NHẢY NHANH tới vị trí này.\n"
               "Thanh tốc độ KHÔNG áp dụng cho lệnh PWM đầu tiên: không có phản hồi vị trí nên không thể\n"
               "nội suy từ vị trí thật; chỉ các STEP sau INIT mới được giới hạn tốc độ.\n"
               "1500 µs hay mọi góc 'home' trong tài liệu KHÔNG được coi là an toàn.\n\n"
               "- Vùng làm việc trống, tay người ra ngoài\n"
               "- Công tắc ngắt nguồn servo vật lý trong tầm tay\n\nGửi INIT?") % (
            us, ac.deg_from_us(us), ac.JOINT_NAMES[j], ac.CHANNELS[j])
        if messagebox.askyesno("INIT = CHUYỂN ĐỘNG VẬT LÝ", msg, icon="warning", default="no"):
            self._send(cmd)

    def step(self, d):
        j = self.model.sel
        if not gates_ok(self, "step"):
            return
        try:
            self._send(ac.cmd_step(j, d))
        except ValueError as e:
            self.status(str(e))

    def set_speed(self):
        self.spd_drag = False
        try:
            self._send(ac.cmd_spd(self.v_spd.get()))
        except ValueError as e:
            self.status(str(e))

    def release(self):
        if messagebox.askyesno("Nhả khớp", "REL ngắt PWM khớp đang bật: mất lực giữ, khớp có thể RƠI. Tiếp tục?",
                               icon="warning", default="no"):
            self._send("REL")

    # ---- xử lý dữ liệu (luồng UI) ----
    def _handle(self, t, m):
        if m.kind == "error":
            self._disconnect("Mất kết nối: " + m.text, BAD)
            return
        if m.kind == "st":
            key = m.text.split(" hb_age=")[0]
            if key != self.last_st_text:
                self._log(m.text)
            self.last_st_text = key
        else:
            self._log(m.text)
        self.model.apply(m, t)
        if m.kind == "boot":
            self.hb_on = False
            self.status("Board vừa khởi động lại: giới hạn và khởi tạo đã mất, cần làm lại từ bước 1")
        elif m.kind == "evt":
            self.hb_on = False
            self.status("Đã về trạng thái an toàn (%s). Mọi khớp phải INIT lại." % m.text)
        elif m.kind == "err":
            if m.cmd == "ARM":
                self.hb_on = False
            self.status("Firmware từ chối %s: %s" % (m.cmd, m.code))
        elif m.kind == "st" and self.hb_on and m.kv.get("state") != "ARMED" and time.time() > self.arm_pending_until:
            self.hb_on = False

    def _refresh(self):
        md, live = self.model, self.connected()
        g = ac.gates(md, live)
        stale = live and md.link_stale()
        st = md.state if live else None
        self.v_state.set((st or "-") + ("  (MẤT LIÊN LẠC)" if stale else ""))
        self.lbl_state.config(fg=BAD if stale else STATE_COLORS.get(st, GREY))
        out = {"OFF": "OFF (đã xác nhận)", "ON": "ON kênh CH%d" % ac.CHANNELS[md.active] if md.active >= 0 else "ON",
               "UNCONFIRMED": "CHƯA XÁC NHẬN TẮT!"}.get(md.out, "-")
        self.v_safety.set("Lý do:      %s\nĐầu ra PWM: %s\nLỗi:        %s\nHeartbeat:  %s (fw: %s ms)\nKhớp chọn:  %s" % (
            md.reason or "-", out if live else "-", md.fault or "-", "ĐANG GỬI" if self.hb_on else "tắt",
            "-" if md.hb_age is None or md.hb_age < 0 else md.hb_age,
            ac.JOINT_NAMES[md.sel] if 0 <= md.sel < ac.NJ else "chưa chọn"))
        self.lbl_safety.config(foreground=BAD if md.out == "UNCONFIRMED" or st == "FAULT" else FG)
        self.btn_stop.config(state="normal" if g["stop"] else "disabled")
        self.btn_arm.config(state="normal" if g["arm"] and not stale else "disabled")
        self.btn_disarm.config(state="normal" if g["disarm"] else "disabled")
        self.btn_clear.config(state="normal" if g["clear"] else "disabled")
        self.btn_lim.config(state="normal" if g["lim"] else "disabled")
        self.btn_init.config(state="normal" if g["init"] and not stale else "disabled")
        self.btn_rel.config(state="normal" if g["rel"] else "disabled")
        for b in self.step_btns:
            b.config(state="normal" if g["step"] and not stale else "disabled")
        self.v_sel.set(md.sel)
        if live and md.spd is not None and self.v_spd.get() != md.spd and not self.spd_drag:
            self.v_spd.set(md.spd)   # hiển thị tốc độ firmware đang dùng (vd về 5 sau reset)
        for j, row in enumerate(self.rows):
            J = md.joints[j]
            row["rb"].config(state="normal" if g["sel"] else "disabled")
            if J["min_us"] is None:
                row["lim"].config(text="?", foreground=GREY)
            else:
                row["lim"].config(text="%s %d-%d / %d-%d" % ("✓" if J["lim"] else "✗ chưa xác nhận", J["min_us"],
                                                             J["max_us"], J["min_deg"], J["max_deg"]),
                                  foreground=OK if J["lim"] else WARN)
            row["init"].config(text="có (PWM bật)" if J["init"] else "không", foreground=WARN if J["init"] else GREY)
            moving = J["init"] and J["tgt"] is not None and J["tgt"] != J["deg"]
            row["cmd"].config(text=("%.1f° (%d µs)" % (J["deg"], J["us"]) + (" → %.1f°" % J["tgt"] if moving else ""))
                              if J["init"] else "-",
                              fg=ACCENT if J["init"] else GREY)

    def _tick(self):
        if self.closed:
            return
        if self.link is not None:
            try:
                while True:
                    t, m = self.link.q.get_nowait()
                    self._handle(t, m)
                    if self.link is None:
                        break
            except queue.Empty:
                pass
        self._refresh()
        self.root.after(50, self._tick)

    def _hb_tick(self):
        # Chạy trên luồng Tk: GUI treo -> không còn HB -> firmware DISARM sau 1 s.
        if self.closed:
            return
        if self.hb_on and self.connected():
            self._send("HB", log=False)
        self.root.after(ac.HB_PERIOD_MS, self._hb_tick)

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
        if not self._confirm_torque_loss("Đóng chương trình"):
            return
        self._disconnect("Đóng")
        self.closed = True
        self.root.destroy()


def gates_ok(app, name):
    if ac.gates(app.model, app.connected())[name]:
        return True
    app.status("Chưa đủ điều kiện cho thao tác này (xem trạng thái an toàn)")
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", help="chọn sẵn cổng và kết nối, vd COM12 (hoặc MOCK với --mock)")
    ap.add_argument("--mock", action="store_true", help="thêm cổng MOCK: firmware mô phỏng, không cần phần cứng")
    a = ap.parse_args()
    root = tk.Tk()
    App(root, a.port, a.mock)
    root.mainloop()


if __name__ == "__main__":
    main()
