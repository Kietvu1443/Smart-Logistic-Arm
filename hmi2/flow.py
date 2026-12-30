"""Luồng tự động: cân -> băng tới IR 1 -> quét QR -> băng tới IR 2 -> YOLO chọn bài gắp -> tay 1 gắp, thả -> về nghỉ. Mỗi lần một kiện.

Chạy trong một luồng riêng. DỪNG và CẮT XUNG tăng off_gen của Hmi, nên mọi lệnh sau đó của luồng bị từ chối và luồng kết thúc.
Bo mạch tự dừng băng tải ở cảm biến và khi quá hạn, và tự khóa để băng tải với tay máy không chạy cùng lúc.
"""
import json
import os
import threading
import time
from pathlib import Path

import zones

AREAS = ("A", "B", "C")
TICK = 0.05
COAST_S = 1.0       # chờ băng tải hết trôi (bo mạch khóa tay máy 0,8 giây)
CAMERA_LAG_S = 0.3  # khung hình chụp trước khi mọi thứ đứng yên thì bỏ
MIN_CONF = 0.5
HISTORY = 500       # số lần chạy gần nhất gửi cho trang kết quả
LIGHTEST = 5        # gam; nhẹ hơn thì coi như cân trống

DEFAULTS = {
    "areas": {"A": [70, 130], "B": [170, 230], "C": [270, 330]}, "tolerance_g": 20,
    "min_share": 60, "frames": 5, "square_max": 1.15, "rect_min": 1.35, "belt_axis": "x",
    "only_shape": "",  # hôm nay chỉ có một loại kiện: khóa trong zones.SHAPES; rỗng là chọn theo hình YOLO
    "belt_speed": 40, "belt_limit_s": 15, "qr_limit_s": 15, "look_limit_s": 8,
    "return": "person", "back_limit_s": 15, "back_tail_ds": 20,
    "ir_high": [0, 0], "ir_ms": 80, "belt": [], "zones": [], "pick": {}, "drop": {},
}
# (nhỏ nhất, lớn nhất, chỉ nhận số nguyên)
NUMBERS = {
    "tolerance_g": (1, 500, False), "min_share": (51, 100, True), "frames": (2, 30, True), "square_max": (1, 2, False), "rect_min": (1, 3, False),
    "belt_speed": (5, 100, True), "belt_limit_s": (1, 60, True), "qr_limit_s": (3, 60, True), "look_limit_s": (2, 60, True),
    "back_limit_s": (1, 60, True), "back_tail_ds": (0, 100, True), "ir_ms": (10, 500, True),
}
STATES = {
    "": "Chưa chạy", "weigh": "Cân kiện", "place": "Chờ đặt lên băng", "belt1": "Băng chạy tới IR 1", "qr": "Quét QR", "decide": "Kiểm tra khối lượng",
    "belt2": "Băng chạy tới IR 2", "look": "Nhận dạng ở chỗ gắp", "pick": "Tay 1 gắp", "check": "Kiểm tra đã gắp được chưa",
    "drop": "Tay 1 thả", "home": "Về tư thế nghỉ", "return": "Trả hàng", "done": "Xong", "stopped": "Đã dừng",
}
CHOICES = {
    "next": "Tiếp", "placed": "Đã đặt lên băng", "reweigh": "Cân lại", "retry": "Kiểm tra lại", "reuse": "Vẫn dùng nhãn này",
    "code": "Dùng mã này", "weight": "Lưu khối lượng đúng", "removed": "Đã lấy kiện ra", "back": "Lùi băng trả hàng", "end": "Kết thúc",
}
BELT_WHY = {
    "TIME": "Băng tải chạy quá {limit} giây mà {eye} chưa thấy kiện. Kiểm tra kiện và cảm biến.",
    "STALL": "Băng tải bị kẹt nên đã dừng. Gỡ vật kẹt.",
    "SILENT": "Bo mạch không nhận được tín hiệu từ máy tính nên đã dừng băng tải. Kiểm tra cáp USB.",
    "IR2": "IR 1 không thấy kiện nhưng IR 2 lại thấy. Kiểm tra IR 1, rồi đặt kiện lại trước IR 1.",
}


class Stop(Exception):
    """Dừng hẳn lần chạy này; người dùng xử lý rồi chạy lại từ đầu."""


class Ended(Exception):
    """Người dùng bấm Kết thúc."""


class Returned(Exception):
    """Phải trả hàng; nội dung là lý do."""


def check_config(new, refuse):
    """Kiểm tra cài đặt từ trang hoặc từ file. refuse(câu) phải ném lỗi."""
    number = lambda v: type(v) in (int, float) and v == v
    for key, (low, high, whole) in NUMBERS.items():
        if not number(new[key]) or whole and type(new[key]) is not int or not low <= new[key] <= high:
            refuse(f"Giá trị {key} phải từ {low} đến {high}.")
    if new["square_max"] >= new["rect_min"]:
        refuse("Tỉ lệ của hộp vuông phải nhỏ hơn tỉ lệ của hộp chữ nhật.")
    if new["belt_axis"] not in ("x", "y") or new["return"] not in ("person", "reverse") or new["only_shape"] not in ("", *zones.SHAPES):
        refuse("Lựa chọn không hợp lệ. Tải lại trang.")
    if type(new["ir_high"]) is not list or len(new["ir_high"]) != 2 or any(type(v) is not int or v not in (0, 1) for v in new["ir_high"]):
        refuse("Mức của cảm biến không hợp lệ.")
    if type(new["areas"]) is not dict or set(new["areas"]) != set(AREAS):
        refuse("Phải có đủ Bãi A, B, C.")
    for name, span in new["areas"].items():
        if type(span) is not list or len(span) != 2 or not all(map(number, span)) or not 0 < span[0] < span[1] <= 5000:
            refuse(f"Khoảng khối lượng của Bãi {name} không hợp lệ.")
    spans = sorted(new["areas"].values())
    if any(one[1] >= two[0] for one, two in zip(spans, spans[1:])):
        refuse("Khoảng khối lượng của các Bãi không được chồng nhau.")
    corners = lambda points: type(points) is list and len(points) == 4 and all(
        type(p) is list and len(p) == 2 and all(number(v) and 0 <= v <= 1 for v in p) for p in points) and \
        zones.convex(points) and zones.area(points) >= 0.001
    if new["belt"] != [] and not corners(new["belt"]):
        refuse("Vùng mặt băng phải là hình bốn góc, không lõm, không tự cắt và không quá nhỏ.")
    if type(new["zones"]) is not list or len(new["zones"]) > 12:
        refuse("Tối đa 12 Zone băng.")
    names = []
    for zone in new["zones"]:
        name, points = zone.get("name"), zone.get("points")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 20 or name in names:
            refuse("Mỗi Zone băng cần một tên riêng, tối đa 20 ký tự.")
        names.append(name)
        if not corners(points):
            refuse(f"{name} phải là hình bốn góc, không lõm, không tự cắt và không quá nhỏ.")
    for i, one in enumerate(new["zones"]):
        for two in new["zones"][:i]:
            if zones.overlap(one["points"], two["points"]) > 0.0005:
                refuse(f"{two['name']} và {one['name']} chồng lên nhau. Kéo góc cho rời ra.")
    for key, rows, columns in (("pick", names, zones.SHAPES), ("drop", zones.SHAPES, AREAS)):
        if type(new[key]) is not dict or not all(row in rows and type(cells) is dict and all(
                c in columns and isinstance(v, str) for c, v in cells.items()) for row, cells in new[key].items()):
            refuse("Bảng gán bài không hợp lệ. Tải lại trang.")
    return new


class Flow:
    def __init__(self, hmi, folder, refused, cancelled, scanner=None, eye=None, allow_real=False):
        self.hmi, self.Refused, self.Cancelled = hmi, refused, cancelled
        self.scanner, self.eye, self.allow_real = scanner, eye, allow_real
        self.path, self.log_path = Path(folder) / "luong.json", Path(folder) / "ket_qua.jsonl"
        self.config, self.broken = dict(DEFAULTS), ""
        self._load()
        self.sim = None       # chỉ chương trình mô phỏng gán vào: đặt, chuyển, lấy kiện giả
        self.sim_boxes = []   # và các kiện giả mẫu cho trang /pqc: {name, grams, shape, slip}
        self.unlocked = None  # kết nối đã được mở khóa chế độ thật; kết nối lại là khóa lại
        self.running, self.state, self.step_mode = False, "", False
        self.prompt, self.answer, self.damaged, self.may_damage = None, None, False, False
        self.info, self.note, self.gen, self.asked = {}, "", 0, 0
        self.results = self._last_results()

    # ---------- cài đặt ----------
    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.config = check_config({**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}, self._bad)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, self.Refused):
            self.broken = f"File {self.path.name} bị hỏng. Sửa hoặc đổi tên file rồi mở lại chương trình."

    def _bad(self, text):
        raise self.Refused(text)

    def do_config(self, body, gen):
        """Lưu một phần hoặc toàn bộ cài đặt luồng."""
        change = body.get("config")
        if self.broken:
            self._bad(self.broken)
        if type(change) is not dict or not set(change) <= set(DEFAULTS):
            self._bad("Cài đặt không hợp lệ. Tải lại trang.")
        try:
            new = check_config({**self.config, **change}, self._bad)
        except (TypeError, AttributeError, KeyError):
            self._bad("Cài đặt không hợp lệ. Tải lại trang.")
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(json.dumps(new, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, self.path)
        self.config = new

    def _ir_wrong(self):
        s = self.hmi.status
        return "ir" in s and (s["irhigh"] != self.config["ir_high"] or s["irms"] != self.config["ir_ms"])

    def sync(self):
        """Bo mạch không nhớ cài đặt cảm biến, nên gửi lại sau mỗi lần kết nối hoặc khởi động lại."""
        s = self.hmi.status
        if not s or not self._ir_wrong() or s["belt"]["run"]:
            return
        try:
            for number, level in enumerate(self.config["ir_high"], 1):
                if s["irhigh"][number - 1] != level:  # gửi lại mức cũ sẽ làm cảm biến đọc "có vật" một lúc
                    self.hmi.call(f"IR:{number}:{level}")
            self.hmi.call(f"IR:MS:{self.config['ir_ms']}")
            self.hmi.call("STATUS")
        except self.Refused as exc:  # lần hỏi sau gửi lại; missing() không cho chạy khi chưa khớp
            self.hmi.log.append(f"! Cài đặt cảm biến IR: {exc}")

    # ---------- bài ----------
    def refusals(self, name, kind):
        item = next((i for i in self.hmi.sequences if i["name"] == name), None)
        if item is None:
            return ["Không còn bài này."]
        if item.get("draft"):
            return ["Bài nháp từ tay khác, chưa kiểm tra trên tay này."]
        if not self.hmi.cal:
            return ["Chưa đọc được giới hạn khớp từ bo mạch."]
        return zones.refuse_sequence(item["steps"], kind, self.hmi.cal, self.hmi.names)

    def warnings(self, name, kind):
        item = next((i for i in self.hmi.sequences if i["name"] == name), None)
        return zones.shape_warnings(item["steps"], kind, self.hmi.cal, self.hmi.names) if item and self.hmi.cal else []

    def assigned(self):
        """Mọi bài đang được gán, kèm lý do từ chối."""
        c, found = self.config, []
        for kind, table, title in (("pick", c["pick"], lambda row, col: f"{row}, {zones.SHAPES[col]}"), ("drop", c["drop"], lambda row, col: f"{zones.SHAPES[row]}, Bãi {col}")):
            for row, cells in table.items():
                found += [{"kind": kind, "for": title(row, col), "shape": col if kind == "pick" else row, "name": name, "why": self.refusals(name, kind), "warn": self.warnings(name, kind)}
                          for col, name in cells.items() if name]
        return found

    # ---------- khóa chế độ thật ----------
    @property
    def simulated(self):
        return self.hmi.fw.endswith("-gia")

    @property
    def locked(self):
        return not self.simulated and (self.unlocked is None or self.unlocked is not self.hmi.link)

    def do_unlock(self, body, gen):
        self.hmi._ready()
        if not self.allow_real:
            self._bad("Chế độ thật đang khóa. Đóng chương trình rồi mở bằng run_that.bat.")
        if body.get("sure") is not True:
            self._bad("Phải nhìn tận nơi rồi xác nhận.")
        self.unlocked = self.hmi.link

    # ---------- kiểm tra trước khi chạy ----------
    def missing(self):
        """Những gì còn thiếu để chạy. Không gửi lệnh nào."""
        hmi, s, scale = self.hmi, self.hmi.status, self.hmi.scale
        if self.broken:
            return [self.broken]
        if not hmi.link or not hmi.fw or not s or not hmi.cal:
            return ["Chưa kết nối với bo mạch."]
        if "ir" not in s:
            return ["Phần mềm trên bo mạch chưa có hai cảm biến IR. Cần bản 2.7."]
        found = []
        if self.locked:
            found.append("Chế độ thật đang khóa.")
        if not all(hmi.cal["done"]):
            found.append("Tay 1 chưa cài đặt xong.")
        if not hmi._at_home() or s["busy"]:
            found.append("Tay 1 phải đang bật và nằm yên ở tư thế nghỉ (Về Home).")
        if hmi.second.status and hmi.second.status["on"]:
            found.append("Tay 2 đang bật. Luồng này không dùng tay 2, hãy tắt tay 2.")
        elif s.get("two") and hmi.second.status and not hmi.second.status["safe"]:
            found.append("Chưa xác nhận tay 2 đã tắt và nằm ở chỗ an toàn.")
        if s["belt"]["run"]:
            found.append("Băng tải đang chạy. Dừng băng tải trước.")
        if self._ir_wrong():
            found.append("Bo mạch chưa nhận cài đặt cảm biến IR.")
        found += [f"IR {n} đang thấy vật. Lấy vật ra, hoặc kiểm tra dây và mức của cảm biến." for n in (1, 2) if s["ir"][n - 1]]
        if not scale or scale["health"] != "ok":
            found.append("Chưa đọc được cân.")
        elif not scale["zero"] or scale["zeroing"]:
            found.append("Cân chưa được đặt về 0. Mở màn Cân.")
        good = [a for a in self.assigned() if not a["why"]]
        if not any(p["shape"] == d["shape"] for p in good for d in good if (p["kind"], d["kind"]) == ("pick", "drop")):
            found.append("Chưa có cặp bài gắp và bài thả nào chạy được cho cùng một hình dạng. Xem Cài đặt luồng.")
        return found

    # ---------- nút trên trang ----------
    def do_start(self, body, gen):
        if self.running:
            self._bad("Luồng đang chạy.")
        self.hmi._ready()
        self.sync()
        self.hmi.watch_scale()
        self.hmi.call("SCALE", gen=gen)
        self.hmi._refresh()
        missing = self.missing()
        if missing:
            self._bad("Chưa chạy được: " + " ".join(missing))
        self.step_mode = body.get("step") is True
        self.gen, self.running, self.state = gen, True, "weigh"
        self.prompt = self.answer = None
        self.damaged, self.may_damage, self.on_belt = False, True, False
        self.hmi.alone = ""
        self.info = {"fail_reason": "", "fail_at": "", "tolerance_g": self.config["tolerance_g"], "weight_g": None, "code": "", "expected_g": None, "area": "", "zone": "", "shape": "", "share": None, "pick": "", "drop": ""}
        threading.Thread(target=self._job, daemon=True).start()

    def do_answer(self, body, gen):
        prompt, choice = self.prompt, body.get("choice")
        # Số của câu hỏi: bấm muộn, hoặc trang kia đã trả lời rồi, thì không được tính cho câu hỏi khác.
        if not self.running or not prompt or self.answer or type(body.get("id")) is not int or body["id"] != prompt["id"] or choice not in prompt["choices"]:
            self._bad("Câu hỏi này đã được trả lời hoặc không còn nữa. Xem lại màn hình.")
        value = body.get("value")
        if choice == "weight" and (type(value) not in (int, float) or not 1 <= value <= 5000):
            self._bad("Nhập khối lượng từ 1 đến 5000 g.")
        if choice == "code" and (not isinstance(value, str) or not 1 <= len(value.strip()) <= 200):
            self._bad("Nhập mã trên nhãn.")
        self.answer = (prompt, choice, value)

    def do_damaged(self, body, gen):
        if not self.running or not self.may_damage:
            self._bad("Không còn báo hộp hỏng được ở bước này. Bấm DỪNG nếu cần.")
        self.damaged = True  # trước khi dừng băng, để luồng biết vì sao băng dừng
        self.hmi.call("BELT:STOP")

    def do_step(self, body, gen):
        self.step_mode = body.get("on") is True

    def do_sim(self, body, gen):
        if not self.sim or not self.simulated:
            self._bad("Chỉ có trong chế độ mô phỏng.")
        self.sim(body)

    # ---------- các viên gạch của luồng ----------
    def _tick(self):
        time.sleep(TICK)
        hmi, s = self.hmi, self.hmi.status
        if hmi.off_gen != self.gen:
            raise self.Cancelled("")
        if hmi.link is None or not hmi.fw or not s:
            raise Stop("Mất kết nối với bo mạch.")
        if not s["on"] or not all(s["j"]):
            raise Stop("Tay 1 vừa tắt hoặc bo mạch vừa khởi động lại.")
        if hmi.second.status and hmi.second.status["on"]:
            raise Stop("Tay 2 vừa được bật. Luồng này không dùng tay 2.")
        if self.damaged and self.may_damage:
            raise Returned("Người dùng báo hộp hỏng.")

    def _pause(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self._tick()

    def _call(self, command):
        return self.hmi.call(command, gen=self.gen)

    def _ask(self, text, choices, kind="error"):
        """Hiện một câu cùng các nút, chờ người dùng. kind: "error" hoặc "ask"."""
        self.asked += 1
        prompt = {"id": self.asked, "text": text, "choices": choices, "kind": kind}
        self.answer, self.prompt = None, prompt
        try:
            while not self.answer or self.answer[0] is not prompt:
                self._tick()
            _, choice, self.value = self.answer
        finally:
            self.prompt = None
        if choice == "end":
            raise Ended(text)
        return choice

    def _gate(self, text):
        if self.step_mode:
            self._ask("Bước tiếp theo: " + text, ["next", "end"], "ask")

    def _belt(self, which):
        self.state = f"belt{which}"
        limit = self.config["belt_limit_s"]
        while True:
            self._gate(f"băng tải chạy tới IR {which}.")
            self._call("STATUS")
            if not self.hmi._at_home() or self.hmi.status["busy"]:
                raise Stop("Tay 1 không còn ở tư thế nghỉ nên băng tải không được chạy.")
            try:
                self._call(f"BELT:SPEED:{self.config['belt_speed']}")
                self._call(f"BELT:TO:{which}:{limit}")
            except self.Refused as exc:
                if exc.code != "OBJ":
                    raise
                self._ask("Cảm biến phía trước đang thấy vật nên băng tải không chạy. " + ("Đặt kiện trước IR 1." if which == 1 else "Lấy vật ở IR 2 ra."), ["retry", "end"])
                continue
            self.on_belt = True
            why = self._belt_end(limit)
            self._pause(COAST_S)
            if why == f"IR{which}":
                return
            self._ask(BELT_WHY[why].format(limit=limit, eye=f"IR {which}"), ["retry", "end"])

    def _belt_end(self, limit):
        end = time.monotonic() + limit + 3
        while True:
            self._tick()
            self._call("STATUS")
            belt = self.hmi.status["belt"]
            if not belt["run"]:
                self._tick()  # băng dừng vì Hộp hỏng hoặc DỪNG thì thoát ở đây
                if belt["why"] not in ("IR1", "IR2", "BACK", "TIME", "STALL", "SILENT"):
                    raise Stop("Băng tải dừng mà bo mạch không báo lý do.")
                return belt["why"]
            if time.monotonic() > end:  # bo mạch phải tự dừng trước đó rồi
                self._call("BELT:STOP")
                raise Stop("Bo mạch không tự dừng băng tải đúng hạn. Kiểm tra trước khi chạy lại.")

    def _scale(self):
        self.hmi.watch_scale()  # nếu không, vòng hỏi trạng thái sẽ xóa số của cân
        self._call("SCALE")
        return self.hmi.scale or {"health": "ok", "zero": 1, "stable": 0, "g": None}

    def _weigh(self):
        self.state = "weigh"
        self.info["weight_g"] = None
        self.note = "Đặt kiện lên cân và chờ số đứng yên."
        while True:
            self._tick()
            scale = self._scale()
            if scale["health"] != "ok" or not scale["zero"]:
                self._ask("Cân báo lỗi hoặc đã mất số 0. Kiểm tra dây cân, đặt lại về 0 rồi chạy lại.", ["retry", "end"])
            elif scale["stable"] and scale["g"] is not None and scale["g"] >= LIGHTEST:
                self.info["weight_g"] = round(scale["g"], 1)
                break
        self.state = "place"
        text = f"Đã cân {self.info['weight_g']:g} g. Chuyển kiện sang đầu băng, trước IR 1."
        while True:
            if self._ask(text, ["placed", "reweigh", "end"], "ask") == "reweigh":
                return False
            end = time.monotonic() + 3  # số trên cân chậm khoảng một giây
            while time.monotonic() < end:
                self._tick()
                g = self._scale()["g"]
                if g is not None and g < max(LIGHTEST, self.info["weight_g"] / 2):
                    return True
            text = "Cân vẫn thấy kiện. Chuyển kiện sang băng rồi bấm lại."

    def _read_qr(self):
        """Trả về (đơn của Scanner, mã do camera đọc hay gõ tay). Trong lúc quét thì tắt camera YOLO."""
        self.eye.hold = True
        self.eye.stop()
        try:
            return self._scan_qr()
        finally:
            self.scanner.stop()
            self.eye.hold = False

    def _scan_qr(self):
        self.state, scanner = "qr", self.scanner
        self._gate("quét QR.")
        reuse = False
        while True:
            scanner.next_box()
            if reuse:
                scanner.refused = ""
            began, why = time.monotonic(), ""
            while not why:
                self._tick()
                scanner.picture()
                snap = scanner.snapshot()
                if snap["order"]:
                    scanner.stop()
                    return snap["order"], True
                if snap["scan"]["error"]:
                    why = snap["scan"]["error"]
                elif snap["scan"]["seen"] == "repeat":
                    why = "repeat"
                elif time.monotonic() - began > self.config["qr_limit_s"]:
                    why = "Chưa đọc được QR. Xoay nhãn lên trên, tránh lóa, hoặc nhập mã bằng tay."
            scanner.stop()
            if why == "repeat":
                choice = self._ask("Nhãn này trùng với kiện vừa quét trước đó. Nếu đúng là chạy lại cùng một kiện thì bấm Vẫn dùng nhãn này.", ["reuse", "retry", "end"])
            else:
                choice = self._ask(why, ["retry", "code", "end"])
            if choice == "code":
                return scanner.lookup(self.value), False
            reuse = choice == "reuse"

    def _expected(self, order, scanned):
        self.state = "decide"
        while True:
            self._tick()
            grams, why = self.scanner.expected(order)
            self.info["code"] = order["code"]
            if grams is not None:
                self.info["expected_g"] = grams
                return
            if why:
                if self._ask(why, ["retry", "code", "end"]) == "code":
                    order, scanned = self.scanner.lookup(self.value), False
                    continue
            elif self._ask("Chưa có khối lượng đúng của nhãn này. Nhập số gam, lần sau tự nhớ.", ["weight", "retry", "end"]) == "weight":
                self.scanner.set_weight(order["code"], self.value)
                continue
            order = self.scanner.lookup(order["code"], scanned)

    def _wrong_weight(self):
        """Lý do trả hàng, hoặc rỗng. Chọn luôn Bãi."""
        got, want = self.info["weight_g"], self.info["expected_g"]
        off = round(abs(got - want), 1)
        if off > self.config["tolerance_g"]:
            return f"Cân được {got:g} g, đơn ghi {want:g} g, lệch {off:g} g (cho phép {self.config['tolerance_g']:g} g)."
        self.info["area"] = next((name for name, (low, high) in self.config["areas"].items() if low <= got <= high), "")
        return "" if self.info["area"] else f"{got:g} g không thuộc Bãi nào."

    def judge(self, shot):
        """Kết luận từ một khung hình của camera YOLO, dùng cho cả luồng và hình trực tiếp."""
        if not shot:
            return None
        boxes = zones.real_boxes(shot["boxes"], shot["size"], self.config["belt"], MIN_CONF)
        seen = zones.look(boxes, shot["size"], self.config)
        if len(boxes) == 1 and boxes[0][4] < MIN_CONF:
            seen = {**seen, "pick": "", "why": f"YOLO chưa chắc đây là kiện ({boxes[0][4]:.0%})."}
        return {**seen, "number": shot["number"], "ms": shot["ms"]}

    def _watch(self, empty):
        """Chờ nhiều khung hình liền nhau đồng ý. empty: phải không còn kiện nào. Trả về (kết luận, lý do nếu chưa được)."""
        agreement = zones.Agreement(self.config["frames"])
        still, number = time.monotonic() + CAMERA_LAG_S, 0
        self.eye.start()
        deadline, why = None, ""
        while True:
            self._tick()
            shot = self.eye.latest()
            if not self.eye.process:
                return None, self.eye.error or "Camera YOLO đã tắt."
            if shot and deadline is None:  # lần đầu phải nạp mô hình, chưa tính giờ
                deadline = time.monotonic() + CAMERA_LAG_S + self.config["look_limit_s"]
            if shot and shot["number"] != number and shot["began"] > still:
                number, seen = shot["number"], self.judge(shot)
                if empty:  # chỉ tính khung còn nằm ở chỗ cũ: tay kẹp hay kiện đã nhấc lên ở chỗ khác thì bỏ qua
                    key, why = (True, "") if not any(zones.same_spot(box, self.picked) for box in seen["boxes"]) else (None, "Camera vẫn thấy kiện ở chỗ gắp nên có thể đã gắp trượt.")
                else:
                    key, why = None if seen["why"] else (seen["zone"], seen["shape"], seen["pick"]), seen["why"] or "Các khung hình chưa cho cùng một kết quả."
                if agreement.add(key):
                    return seen, ""
            if deadline and time.monotonic() > deadline:
                return None, why or "Camera YOLO không ra hình mới."

    def _choose(self):
        """Nhận dạng và chọn bài gắp, bài thả."""
        while True:
            self.state = "look"
            seen, why = self._watch(empty=False)
            if seen:
                shape, area = seen["shape"], self.info["area"]
                drop = self.config["drop"].get(shape, {}).get(area, "")
                self.info.update(zone=seen["zone"], shape=shape, share=seen["shares"][seen["zone"]], pick=seen["pick"], drop=drop)
                bad = [f"Bài gắp {seen['pick']}: {w}" for w in self.refusals(seen["pick"], "pick")]
                bad += [f"Bài thả {drop}: {w}" for w in self.refusals(drop, "drop")] if drop else [f"Chưa gán bài thả cho {zones.SHAPES[shape]}, Bãi {area}."]
                why = " ".join(bad)
                if not why:
                    self.picked = seen["boxes"][0][:4]  # chỗ kiện nằm trước khi gắp
                    return
            self._ask(why, ["retry", "end"])

    def _run(self, name):
        """Chạy hết một bài. Dừng giữa chừng thì không tự chạy tiếp."""
        steps = next((i["steps"] for i in self.hmi.sequences if i["name"] == name), None)
        if not steps:
            raise Stop(f"Không còn bài {name}.")
        self._call("STATUS")
        if self.hmi.status["belt"]["run"]:
            raise Stop("Băng tải đang chạy nên tay máy không được động.")
        self.hmi._run(steps, self.gen)
        self._arrive(steps[-1])

    def _arrive(self, goal):
        while True:
            self._call("STATUS")
            if not self.hmi.status["busy"]:
                break
            self._tick()
        self._tick()
        if self.hmi.status["a"] != goal:
            raise Stop("Tay máy dừng giữa chừng. Nhìn kẹp còn giữ kiện không, rồi tự đưa tay về.")

    def _pick(self):
        self._gate(f"tay 1 chạy bài gắp {self.info['pick']}.")
        self._tick()
        self.may_damage = False
        self._tick()
        self.state = "pick"
        self._run(self.info["pick"])
        self.state = "check"
        while True:
            seen, why = self._watch(empty=True)
            if seen and self.hmi.status["ir"][1]:
                why = "IR 2 vẫn thấy vật nên có thể đã gắp trượt."
            if not why:
                return
            text = why + " Tay máy đang giữ nguyên vị trí. Nhìn tận nơi: kẹp giữ chắc kiện thì bấm Tiếp."
            if self._ask(text, ["retry", "next", "end"]) == "next":
                return

    def _drop(self):
        self._gate(f"tay 1 chạy bài thả {self.info['drop']} vào Bãi {self.info['area']}.")
        self.state = "drop"
        self._run(self.info["drop"])
        self._gate("tay 1 về tư thế nghỉ.")
        self.state = "home"
        self._call("HOME")
        self._arrive(self.hmi.cal["home"])

    def _return(self, reason):
        self.info.update(fail_reason=reason, fail_at=self.state)  # bấm DỪNG lúc đang trả hàng cũng không mất lý do
        self.may_damage, self.state = False, "return"
        text, sent = f"Trả hàng: {reason}", False
        if self.on_belt and self.config["return"] == "reverse":
            self._call("BELT:STOP")
            self._gate("băng tải chạy lùi để trả kiện.")
            said, sent = self._send_back()
            text += said
        ask = text + (" Lấy kiện ra khỏi băng rồi bấm Đã lấy kiện ra." if self.on_belt else " Cất kiện ra chỗ trả hàng rồi bấm Đã lấy kiện ra.")
        while True:
            # đã lùi xong thì không mời lùi nữa: kiện đã qua IR 1, chạy tiếp là rơi khỏi đầu băng
            offer = ["back"] if self.on_belt and not sent else []
            if self._ask(ask, ["removed", *offer, "end"], "ask") == "back":
                said, sent = self._send_back()
                text += said
                ask = text + " Lấy kiện ra rồi bấm Đã lấy kiện ra."
                continue
            self._call("STATUS")
            if not any(self.hmi.status["ir"]):
                return
            ask = text + " Cảm biến IR vẫn thấy vật. Lấy hết ra rồi bấm lại."

    def _send_back(self):
        """Băng chạy lùi đúng thời gian đã đặt rồi dừng, không nhìn cảm biến. Trả về (câu báo, có chạy đủ không).

        DỪNG, mất trang (watch_pages) hay máy tính im 2 giây đều dừng băng như thường.
        """
        self._call("BELT:STOP")
        self._pause(COAST_S)
        self._call(f"BELT:SPEED:{self.config['belt_speed']}")
        self._call("BELT:DIR:REV")
        try:
            self._call("BELT:START")
            end, done = time.monotonic() + self.config["back_limit_s"], True
            while done and time.monotonic() < end:
                self._tick()
                self._call("STATUS")
                self._tick()  # DỪNG thì thoát ở đây
                done = bool(self.hmi.status["belt"]["run"])
        finally:
            try:
                self.hmi.call("BELT:STOP")
                self.hmi.call("BELT:DIR:FWD")  # để lần bấm Chạy băng tải sau không đi lùi
                self.hmi.call("STATUS")
            except self.Refused:
                pass  # mất kết nối: bo mạch tự dừng
        return (" Băng đã chạy lùi." if done else " Băng chạy lùi không xong, kiện còn trên băng."), done

    # ---------- một lần chạy ----------
    def _steps(self):
        while not self._weigh():
            pass
        self.note = ""
        self._belt(1)
        self._expected(*self._read_qr())
        reason = self._wrong_weight()
        if reason:
            raise Returned(reason)
        self._belt(2)
        self._choose()
        self._pick()
        self._drop()

    def _job(self):
        result, reason = "stopped", ""
        try:
            try:
                self._steps()
                result = "ok"
            except Returned as exc:
                result, reason = "returned", str(exc)
                self._return(reason)
        except self.Cancelled:
            alone = self.hmi.off_gen == self.hmi.alone_gen
            result, reason = "stopped", "Không còn trang điều khiển nào đang mở nên đã tự dừng." if alone else "Người dùng bấm DỪNG hoặc CẮT XUNG."
        except Ended as exc:
            reason = reason or f"Người dùng kết thúc. {exc}"
        except (Stop, self.Refused) as exc:
            result, reason = "stopped", self.hmi.event or str(exc)
        except Exception as exc:  # lỗi chương trình: vẫn phải dừng băng và báo ra
            result, reason = "stopped", f"Lỗi chương trình: {type(exc).__name__}: {exc}"
        finally:
            if result == "stopped" and self.state in ("pick", "check", "drop", "home"):
                reason += " Tay máy không tự chạy tiếp. Nếu kẹp đang giữ kiện thì đỡ kiện trước khi bấm Về Home, vì kẹp sẽ mở."
            if result != "ok" and self.hmi.link:
                try:
                    self.hmi.call("BELT:STOP")
                    if result == "stopped" and self.hmi.status and self.hmi.status["busy"]:
                        self.hmi.call("STOP")
                except self.Refused:
                    pass  # mất kết nối: bo mạch tự dừng sau 2 giây
            self.scanner.stop()
            self.prompt, self.note, self.may_damage = None, "", False
            self._record(result, reason)
            self.state = "done" if result != "stopped" else "stopped"
            self.running = False

    # ---------- kết quả ----------
    def _record(self, result, reason):
        row = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": "gia" if self.simulated else "that", "result": result, "reason": reason, "at": self.state, **self.info}
        self.results = (self.results + [row])[-10:]
        try:
            with self.log_path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.hmi.log.append(f"! Không ghi được {self.log_path.name}: {exc}")
            row["reason"] = (reason + f" Không ghi được file {self.log_path.name}.").strip()

    def _rows(self):
        """Mọi lần chạy đã lưu, cũ trước mới sau. Dòng hỏng thì bỏ qua."""
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        rows = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("result") in ("ok", "returned", "stopped") and isinstance(row.get("time"), str):
                rows.append(row)
        return rows

    def _last_results(self):
        return self._rows()[-10:]

    def history(self):
        """Cho trang Hàng đạt, Hàng không đạt: các lần chạy mới nhất trước, và tổng của cả file."""
        rows, count = self._rows(), {"pass": 0, "fail": 0, "stopped": 0}
        for row in rows:
            row["group"] = "pass" if row["result"] == "ok" else "fail" if row["result"] == "returned" or row.get("fail_reason") else "stopped"
            count[row["group"]] += 1
        return {"rows": rows[::-1][:HISTORY], "count": count}

    def snapshot(self):
        return {
            "running": self.running, "state": self.state, "title": STATES[self.state], "step": self.step_mode, "prompt": None if self.answer else self.prompt, "note": self.note,
            "may_damage": self.running and self.may_damage, "info": self.info, "results": self.results[::-1], "config": self.config,
            "missing": [] if self.running else self.missing(), "assigned": self.assigned(), "simulated": self.simulated, "locked": self.locked, "allow_real": self.allow_real,
            "view": self.judge(self.eye.shot) if self.eye else None, "eye_on": bool(self.eye and self.eye.process), "eye_error": self.eye.error if self.eye else "",
            "sim": bool(self.sim), "sim_boxes": self.sim_boxes, "choices": CHOICES, "shapes": zones.SHAPES,
        }
