"""Tập trước bộ bài thật của tay 1 trên phần cứng ảo: arm_logic.h thật, cài đặt đọc từ bo mạch thật, bài và cài đặt luồng thật.

  hmi2_real_set_sim.py --chuan-bi    chép file thật, dựng bộ hộp ngang trong bản chép, kiểm tra
  hmi2_real_set_sim.py --tat-ca      chạy mọi tình huống song song, theo thời gian thật
  hmi2_real_set_sim.py --mot TÊN     chạy một tình huống
  hmi2_real_set_sim.py --mo          mở trang ở http://127.0.0.1:8021 và để yên cho người dùng bấm

Không mở cổng COM, không mở camera, không ghi vào hmi2/. Kiện, băng, cân, IR và hình camera đều là giả.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "hmi2")]

import scan
import zones
from eye import Eye
from server import LEASE_S, Hmi, Refused, integer, make_server
from tests.hmi2_flow_world import World
from tests.test_hmi2_firmware import FIRMWARE, Board, SimSerial

BASE = Path(os.environ.get("HMI2_SIM", r"C:\Work\_sim_hmi2_20261226"))  # mỗi phiên làm việc một thư mục riêng
ORIGINAL, WORK, READY, LOGS, EXE = BASE / "goc", BASE / "chay", BASE / "nap_that", BASE / "nhat_ky", BASE / "sim.exe"
SETTINGS = Path(r"C:\Work\_backup\sau_nap_2.7.1_20261226.json")
FILES = ("bai.json", "bai2.json", "luong.json", "khoi_luong.json", "nhan.json", "camera.json")
OLD_PICK, PICK, DROP = "(0)gap_hcn_doc (chưa thử)", "(0)gap_hop_ngang_bang", "(0)tha_hcn_zone1_doc(chưa thử)"
LABEL, PUBLIC_ID, GRAMS = "https://qr.example.test/p/PKG-HEFDP3P25HZS", "PKG-HEFDP3P25HZS", 31
CHANGE = {"only_shape": "ngang", "belt_limit_s": 17, "pick": {"Ô 1": {"ngang": PICK}}, "drop": {"ngang": {"A": DROP}}}
PORT = int(os.environ.get("HMI2_PORT", 8021))

# Băng tải, đơn vị cm, IR 1 ở 0. Tốc độ là trung bình đo được: 22 cm trong 14,55 giây ở 40%.
IR2, BELT_END, SPEED = 22.0, 25.0, 22 / 14.55
# Khung YOLO đo hôm nay (hộp dọc): tâm 937,5 x 282, cỡ 459 x 308. Hộp ngang là khung đó xoay 90 độ, chưa chụp thật.
CENTRE, STOP_AT, PX_PER_CM = (937.5, 282.0), IR2 + 0.15, 100
SIDES = {"ngang": (308, 459), "doc": (459, 308), "vuong": (308, 308)}
LENGTH = {"ngang": 3.0, "doc": 4.5, "vuong": 3.0}
MOTION = ("RUN:", "HOME", "SERVO:", "TEST:", "BELT:TO", "BELT:BACK", "BELT:START")


def ticks(pose):
    """Số tick PCA9685 mà firmware phải phát cho một tư thế (xung 1000-2000 µs ứng với 0-180 độ)."""
    return [int((1000 + a * 1000 / 180) * 4096 / 20000 + 0.5) for a in pose]


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def steps_of(name, path=ORIGINAL / "bai.json"):
    return next(i["steps"] for i in load(path)["items"] if i["name"] == name)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sources():
    return {**{n: ROOT / "hmi2" / n for n in FILES}, SETTINGS.name: SETTINGS}


class Virtual(SimSerial):
    """Bo mạch thật (logic) cộng kiện, băng, cân, IR giả. Không tự gửi lệnh nào khi HMI đang chạy."""

    def __init__(self):
        super().__init__(Board(str(EXE)))
        saved = load(ORIGINAL / SETTINGS.name)
        for prefix in ("", "A2:"):
            cal = json.loads(saved[prefix + "GETCAL"].split("CAL:", 1)[1])
            assert cal["map"] == list(range(len(cal["map"])))
            for j in range(len(cal["map"])):
                values = [cal[k][j] for k in ("min", "max", "home", "pmin", "pmax", "inv", "done")]
                assert self.board.send(f"{prefix}SETCAL:{j}:" + ":".join(map(str, values))) == prefix + "OK"
            assert self.board.send(prefix + "GETCAL") == saved[prefix + "GETCAL"], "cài đặt nạp vào khác bo mạch thật"
        taught = steps_of(OLD_PICK)
        self.pick_at, self.closed = ticks(taught[2])[:5], ticks(taught[2])[5]
        self.drop_at = ticks(steps_of(DROP)[2])[:5]
        self.clock, self.gap = 0, 0          # mili giây của bo mạch; lần máy tính chậm lâu nhất
        self.duty, self.back, self.belt_off, self.speed = 0, False, -9999, 40
        self.out_ticks, self.pulses, self.pulse_at, self.pulses2 = [0] * 6, 0, -9999, 0
        self.box, self.ir, self.sent = None, [0, 0], {}
        self.status, self.runs, self.open = {}, [], None
        self.commands, self.events, self.clash, self.margin = [], [], [], 9999
        self.last = time.monotonic()

    def note(self, text):
        self.events.append(f"{self.clock / 1000:8.2f}  {text}")

    # ---------- đường truyền ----------
    def write(self, data):
        command = data.decode().strip().split(" ", 1)[1]
        with self.lock:
            self._advance()
            if command.startswith("BELT:SPEED:"):
                self.speed = int(command[11:])
            run = None
            if command.startswith("RUN:"):
                run = {"want": [list(map(int, s.split(","))) for s in command[4:].split("|")], "got": {}, "cut": False}
            if command in ("STOP", "OFF", "A1:OFF") and self.open:
                self.open["cut"] = True
            before = len(self.out)
            self._do("> " + data.decode().rstrip("\n"))
            reply = self.out[before:].decode().strip().split(" ", 1)[-1]
            if command not in ("STATUS", "A2:STATUS", "SCALE"):
                self.commands.append(command)
                self.note(f"> {command}  < {reply}")
            if run and reply == "OK":
                self.runs.append(run)
                self.open = run

    def _advance(self):
        now = time.monotonic()
        self.gap = max(self.gap, now - self.last)
        self.last = max(self.last, now - 5)  # trang bị ngắt kết nối lâu thì không chạy bù
        while (ms := min(20, int((now - self.last) * 1000))) > 0:
            self.last += ms / 1000
            self.clock += ms
            self._do(f"t {ms}")
            self._world(ms / 1000)

    def _do(self, text):
        for line in self.board.do(text):
            if line.startswith("< "):
                body = line[2:] + ("-gia" if "HELLO:HMI2:" in line else "")
                if "STATUS:" in body and "A2:" not in body:
                    self._reached(json.loads(body.split("STATUS:", 1)[1]))
                elif "EVT:" in body:
                    self.note("< " + body)
                self.out += body.encode() + b"\r\n"
            elif line.startswith("P2 "):
                self.pulses2 += 1
            elif line.startswith("P "):
                self._pulse(*map(int, line.split()[1:]))
            elif line.startswith("B "):
                self._belt(*map(int, line.split()[1:]))
            elif line == "ALLOFF":
                self.out_ticks = [0] * 6
                self._let_go()

    def _reached(self, status):
        """Ghi góc trong STATUS và xung đang phát ở lần cuối còn thấy mỗi bước."""
        self.status = status
        if self.open:
            count = len(self.open["want"])
            step = status["run"][0] if status["busy"] else count
            if status["busy"] or not self.open["cut"]:
                self.open["got"][step] = (status["a"], list(self.out_ticks))
            if not status["busy"]:
                self.note(f"hết bài {count} bước" + (" (bị dừng)" if self.open["cut"] else "") + f", góc {status['a']}")
                self.open = None

    # ---------- thế giới giả ----------
    def _pulse(self, channel, tick):
        if self.out_ticks[channel] == tick:
            return
        if self.duty or self.clock - self.belt_off < 800:
            self.clash.append(f"tay động lúc {self.clock} ms, băng dừng lúc {self.belt_off} ms")
        self.margin = min(self.margin, self.clock - self.belt_off)
        self.out_ticks[channel], self.pulses, self.pulse_at = tick, self.pulses + 1, self.clock
        if channel == 5:
            box = self.box
            if tick != self.closed:
                self._let_go()
            elif box and box["at"] == "belt" and self.out_ticks[:5] == self.pick_at and self.ir[1] and not box["slip"]:
                box["at"] = "held"
                self.note("kẹp giữ kiện")

    def _let_go(self):
        if self.box and self.box["at"] == "held":
            good = self.out_ticks[:5] == self.drop_at
            self.box.update(at="Bãi A" if good else "rơi", ticks=list(self.out_ticks))
            self.note(f"KIỆN RỜI KẸP: {self.box['at']}, xung {self.out_ticks}")

    def _belt(self, forward, reverse):
        duty = max(forward, reverse)
        if duty and not self.duty:
            if self.clock - self.pulse_at < 40:
                self.clash.append(f"băng chạy lúc {self.clock} ms khi tay còn động")
            self.note("băng chạy" + (" lùi" if reverse else ""))
        if self.duty and not duty:
            self.belt_off = self.clock
            self.note("băng dừng" + (f", đầu kiện ở {self.box['front']:.2f} cm" if self.box and self.box["at"] == "belt" else ""))
        self.duty, self.back = duty, bool(reverse)

    def _world(self, seconds):
        box = self.box
        if box and box["at"] == "belt" and self.duty:
            box["front"] += SPEED * self.speed / 40 * seconds * (-1 if self.back else 1)
            if box["front"] - box["length"] / 2 > BELT_END:
                box["at"] = "rơi"
                self.note("KIỆN RƠI khỏi cuối băng")
        on = box and box["at"] == "belt"
        self.ir = [int(bool(on and box["front"] - box["length"] <= beam <= box["front"])) for beam in (0, IR2)]
        grams = box["grams"] if box and box["at"] == "scale" else 0
        wanted = {"ir1": 1 - self.ir[0], "ir2": 1 - self.ir[1], "raw": round(1000 + grams * 99.713)}  # LM393: mức thấp là có vật
        for key, value in wanted.items():
            if self.sent.get(key) != value:
                self.board.do(f"{key} {value}")
                self.sent[key] = value

    def view(self, shape):
        """Khung kiện trong hình camera YOLO, tên hàm và tham số theo FakeBoard để dùng lại World."""
        box = self.box
        if not box or box["at"] != "belt" or abs(box["front"] - STOP_AT) > 6:
            return []
        return [[CENTRE[0] + (box["front"] - STOP_AT) * PX_PER_CM, CENTRE[1], *SIDES[shape]]]

    def close(self):  # HMI đóng cổng; bo mạch vẫn sống như thật
        pass


class Rig:
    """HMI thật, không sửa, nối vào phần cứng ảo và một thư mục dữ liệu riêng."""

    def __init__(self, folder):
        self.folder, self.checks = Path(folder), []
        self.hw = Virtual()
        world = self.folder / "the_gioi.json"
        self.world = World(self.hw, world)
        self.world.label, self.world.shape = LABEL, "ngang"
        tests, camera = ROOT / "tests", self.folder / "camera.json"
        scanner = scan.Scanner([sys.executable, str(tests / "hmi2_fake_camera.py"), "--theo", str(world)], labels=self.folder / "nhan.json", setting=camera)
        eye = Eye([sys.executable, str(tests / "hmi2_fake_yolo.py"), str(world)], setting=camera)
        self.app = Hmi(self.folder, lambda _: self.hw, lambda: [{"device": "GIA", "description": "Bo mạch giả", "arm": True}], scanner=scanner, eye=eye)
        self.flow, self.old = self.app.flow, None
        self.flow.sim = self.play
        self.flow.sim_boxes = [{"name": name, "grams": grams, "shape": "ngang", "slip": slip}
                               for name, grams, slip in (("Kiện đúng cân", GRAMS, False), ("Kiện sai cân", 45, False), ("Kiện sẽ gắp trượt", GRAMS, True))]

    def play(self, body):
        hw = self.hw
        with hw.lock:
            if body.get("op") == "put":
                if body.get("shape") not in SIDES:
                    raise Refused("Hình dạng không hợp lệ.")
                self.world.shape = body["shape"]
                hw.box = {"grams": integer(body.get("grams"), 1, 5000, "Khối lượng"), "at": "scale", "front": -6.0, "length": LENGTH[body["shape"]], "slip": body.get("slip") is True}
            elif body.get("op") == "move":
                if not hw.box or hw.box["at"] != "scale":
                    raise Refused("Đặt kiện giả lên cân trước.")
                hw.box["at"] = "belt"
            elif body.get("op") == "take":
                hw.box = None
            hw.note(f"người: {body.get('op')}")
        if body.get("op") == "take":
            time.sleep(0.3)  # IR lọc 80 ms: trả lời xong thì cảm biến đã thấy trống

    def do(self, action, /, **body):
        assert self.app.act(action, body), (action, body, self.app.error)

    def until(self, test, seconds, what):
        end = time.monotonic() + seconds
        while not test():
            assert time.monotonic() < end, f"quá {seconds} giây: {what}"
            time.sleep(0.02)

    def ready(self):
        """Đúng thứ tự người dùng bấm trên trang thật."""
        self.do("start")
        self.do("safe", which=2, sure=True)
        self.do("power")
        self.do("scale_zero")

        def zeroed():
            self.app.watch_scale()
            return self.app.scale and self.app.scale["zero"] and not self.app.scale["zeroing"]
        self.until(zeroed, 10, "cân về 0")
        self.until(lambda: not self.flow.missing(), 5, "sẵn sàng")

    def check(self, name, good, detail=""):
        self.checks.append({"name": name, "ok": bool(good), "detail": str(detail)})

    def still(self, name, seconds):
        """Trong khoảng này không có xung mới, băng đứng, không lệnh chuyển động nào."""
        hw = self.hw
        pulses, sent = hw.pulses, len(hw.commands)
        time.sleep(seconds)
        moved = [c for c in hw.commands[sent:] if c.startswith(MOTION)]
        self.check(name, hw.pulses == pulses and not hw.duty and not moved, f"{seconds} s, xung mới {hw.pulses - pulses}, lệnh {moved}")

    # ---------- người vận hành ----------
    def prompt(self, seconds=150):  # gắp và thả ở 25% mất hơn một phút mà không hỏi gì
        self.until(lambda: not self.flow.running or self.flow.prompt and self.flow.prompt is not self.old, seconds, f"câu hỏi ở {self.flow.state}")
        self.old = self.flow.prompt
        if self.old:
            self.hw.note("HỎI: " + self.old["text"])
        return self.old

    def answer(self, choice, value=None):
        self.hw.note(f"người trả lời: {choice} {value or ''}")
        self.do("flow_answer", id=self.old["id"], choice=choice, value=value)

    def go(self, grams=GRAMS, slip=False, step=False):
        self.gates = []
        self.do("flow_start", step=step)
        self.play({"op": "put", "grams": grams, "shape": "ngang", "slip": slip})

    def operate(self):
        """Trả lời các câu thường gặp. Trả về câu lạ để tình huống tự xử lý, hoặc None khi luồng kết thúc."""
        while (ask := self.prompt()) is not None:
            choices = ask["choices"]
            if "next" in choices:
                self.gates.append(ask["text"].removeprefix("Bước tiếp theo: "))
                self.still("chờ trước khi: " + self.gates[-1], 0.7)
                self.answer("next")
            elif "placed" in choices:
                self.play({"op": "move"})
                self.answer("placed")
            elif "reuse" in choices:
                self.reused = True
                self.answer("reuse")
            else:
                return ask
        return None

    # ---------- kiểm tra chung ----------
    def angles(self, runs, where=""):
        """RUN nhận được, góc trong STATUS và xung phát ra phải bằng góc đã dạy ở từng bước."""
        taught = [steps_of(OLD_PICK)[:5], steps_of(DROP)]
        self.check(f"đúng 2 bài gắp và thả{where}", [r["want"] for r in runs] == taught, [len(r["want"]) for r in runs])
        for title, steps, run in zip(("gắp", "thả"), taught, runs):
            for n, step in enumerate(steps, 1):
                status, out = run["got"].get(n, (None, None))
                self.check(f"góc {title} bước {n}{where}", run["want"][n - 1] == step == status and out == ticks(step),
                           f"dạy {step} | RUN {run['want'][n - 1]} | STATUS {status} | xung {out}, cần {ticks(step)}")

    def finished(self, result):
        row = self.flow.results[-1]
        self.check(f"kết quả là {result}", row["result"] == result, {k: row[k] for k in ("result", "reason", "at", "weight_g", "expected_g", "area", "shape", "share")})

    def delivered(self):
        box, home = self.hw.box, self.app.cal["home"]
        self.check("kiện được thả trong Bãi A ở bước thả 3", box and box["at"] == "Bãi A", box)
        self.check("tay về Home", self.hw.status["a"] == home and not self.hw.status["busy"] and self.hw.out_ticks == ticks(home), self.hw.status["a"])

    def close(self):
        hw = self.hw
        self.check("băng và tay không chạy cùng lúc", not hw.clash, f"tay động sớm nhất {hw.margin} ms sau khi băng dừng; {hw.clash[:2]}")
        self.check("tay 2 không nhận xung nào", hw.pulses2 == 0, hw.pulses2)
        self.check("máy tính chạy kịp thời gian thật", hw.gap < 1, f"chậm nhất {hw.gap:.2f} s")
        self.app.close()
        self.world.close()
        hw.board.close()


# ---------- tình huống ----------
def step_mode(rig):
    rig.go(step=True)
    rig.check("không có câu hỏi lạ", rig.operate() is None, rig.old)
    wanted = ["băng tải chạy tới IR 1", "quét QR", "băng tải chạy tới IR 2", "tay 1 chạy bài gắp", "tay 1 chạy bài thả", "tay 1 về tư thế nghỉ"]
    rig.check("dừng chờ trước cả 6 việc", len(rig.gates) == 6 and all(g.startswith(w) for g, w in zip(rig.gates, wanted)), rig.gates)
    rig.finished("ok")
    rig.angles(rig.hw.runs)
    rig.delivered()


def three_runs(rig):
    for number in range(3):
        rig.reused = False
        rig.go()
        rig.check(f"lần {number + 1}: không có câu hỏi lạ", rig.operate() is None, rig.old)
        rig.finished("ok")
        rig.angles(rig.hw.runs[2 * number:2 * number + 2], f", lần {number + 1}")
        rig.delivered()
        rig.check(f"lần {number + 1}: hỏi nhãn trùng", rig.reused == (number > 0), rig.reused)
        rig.play({"op": "take"})
    rig.check("đúng 6 lần RUN", len(rig.hw.runs) == 6, len(rig.hw.runs))


def wrong_weight(rig):
    pulses = rig.hw.pulses
    rig.go(grams=45)
    ask = rig.operate()
    rig.check("báo trả hàng vì khối lượng", ask and "removed" in ask["choices"] and "lệch 14 g" in ask["text"], ask)
    rig.play({"op": "take"})
    time.sleep(0.5)
    rig.answer("removed")
    rig.until(lambda: not rig.flow.running, 5, "kết thúc")
    rig.finished("returned")
    rig.check("băng không chạy tới IR 2", not any(c.startswith("BELT:TO:2") for c in rig.hw.commands))
    rig.check("tay không động", rig.hw.pulses == pulses and not rig.hw.runs, rig.hw.pulses - pulses)


def no_qr(rig, code):
    rig.world.label = ""
    rig.go()
    ask = rig.operate()
    asked, stopped = rig.hw.clock, rig.hw.belt_off
    rig.check("hỏi sau khoảng 15 giây", ask and "code" in ask["choices"] and "Chưa đọc được QR" in ask["text"] and 15 <= (asked - stopped) / 1000 <= 19, f"{(asked - stopped) / 1000:.1f} s sau khi băng dừng: {ask}")
    rig.still("đứng yên khi chờ mã", 1)
    rig.answer("code", code)
    ask = rig.operate()
    if code == PUBLIC_ID:
        rig.check("chỉ gõ mã PKG thì không tìm ra 31 g", ask and "Chưa có khối lượng đúng" in ask["text"], ask)
        rig.answer("retry")
        again = rig.operate()
        rig.check("Kiểm tra lại vẫn hỏi", again and "weight" in again["choices"], again)
        rig.answer("weight", GRAMS)
        ask = rig.operate()
        rig.check("nhập 31 g thì được lưu thêm theo mã PKG", load(rig.folder / "khoi_luong.json") == {LABEL: GRAMS, PUBLIC_ID: GRAMS}, load(rig.folder / "khoi_luong.json"))
    rig.check("chạy tiếp tới hết", ask is None, ask)
    rig.finished("ok")
    rig.angles(rig.hw.runs)
    rig.delivered()


def missed(rig):
    rig.go(slip=True)
    ask = rig.operate()
    rig.check("hỏi sau khi gắp trượt", ask and "gắp trượt" in ask["text"] and ask["choices"] == ["retry", "end"], ask)
    end = steps_of(OLD_PICK)[4]
    rig.check("tay đứng ở cuối bài gắp", rig.hw.status["a"] == end, rig.hw.status["a"])
    rig.still("tay và băng đứng yên khi hỏi", 3)
    rig.answer("retry")
    ask = rig.operate()
    rig.check("Kiểm tra lại vẫn hỏi", ask and "gắp trượt" in ask["text"], ask)
    rig.answer("end")
    rig.until(lambda: not rig.flow.running, 5, "kết thúc")
    rig.still("đứng yên sau khi kết thúc", 3)
    rig.finished("stopped")
    rig.check("bài thả không chạy", len(rig.hw.runs) == 1 and rig.hw.status["a"] == end, len(rig.hw.runs))


def stop_belt(rig):
    rig.go()
    pulses = rig.hw.pulses
    rig.prompt()
    rig.play({"op": "move"})
    rig.answer("placed")
    rig.until(lambda: rig.flow.state == "belt2" and rig.hw.box["front"] > 10, 60, "băng đang chạy tới IR 2")
    began = rig.hw.clock
    rig.do("stop")
    rig.check("băng đứng ngay", not rig.hw.duty and rig.hw.belt_off - began < 300, f"{rig.hw.belt_off - began} ms")
    rig.until(lambda: not rig.flow.running, 5, "luồng dừng")
    rig.still("không tự chạy lại", 5)
    rig.finished("stopped")
    rig.check("tay không động", rig.hw.pulses == pulses and not rig.hw.runs, rig.hw.pulses - pulses)
    rig.check("kiện nằm giữa băng, không cảm biến nào thấy", rig.hw.ir == [0, 0], rig.hw.box)


def stop_holding(rig):
    rig.go()
    rig.prompt()
    rig.play({"op": "move"})
    rig.answer("placed")
    held = lambda: rig.hw.box["at"] == "held" and rig.hw.status["run"][0] == 5 and rig.hw.status["a"][0] < 85
    rig.until(held, 90, "tay đang mang kiện sang Bãi A")
    rig.do("stop")
    rig.until(lambda: not rig.flow.running, 5, "luồng dừng")
    here = rig.hw.status["a"]
    rig.still("không tự chạy tiếp", 5)
    rig.check("giữ nguyên vị trí, kẹp vẫn 50, kiện còn trong kẹp", rig.hw.status["a"] == here and here[5] == 50 and rig.hw.box["at"] == "held", here)
    rig.finished("stopped")
    rig.check("bài thả không chạy", len(rig.hw.runs) == 1, len(rig.hw.runs))
    rig.do("home")
    rig.until(lambda: rig.app._at_home() and not rig.app.status["busy"], 30, "về Home")
    fell = rig.hw.box
    where = [round((t * 20000 / 4096 - 1000) * 180 / 1000) for t in fell.get("ticks", [])]
    rig.check("Về Home làm rơi kiện đang giữ (đúng như dự đoán)", fell["at"] == "rơi", f"dừng ở {here}, kiện rơi khi tay ở khoảng {where}")


SCENARIOS = {
    "tung_buoc": step_mode, "ba_lan": three_runs, "sai_can": wrong_weight, "qr_day_du": lambda r: no_qr(r, LABEL), "qr_ma_pkg": lambda r: no_qr(r, PUBLIC_ID),
    "gap_truot": missed, "dung_bang": stop_belt, "dung_giu_kien": stop_holding,
}


# ---------- chuẩn bị ----------
def prepare():
    ORIGINAL.mkdir(parents=True, exist_ok=True)
    if not (ORIGINAL / "sha256.json").exists():
        for name, path in sources().items():
            shutil.copyfile(path, ORIGINAL / name)
        (ORIGINAL / "sha256.json").write_text(json.dumps({n: digest(p) for n, p in sources().items()}, indent=1), encoding="utf-8")
    subprocess.run([sys.executable, "-m", "ziglang", "c++", "-std=c++11", "-O1", "-Wall", "-Werror", "-I", str(FIRMWARE / "src"),
                    str(ROOT / "tests" / "hmi2_firmware_sim.cpp"), "-o", str(EXE)], check=True)
    for folder in (WORK, READY, LOGS):
        folder.mkdir(exist_ok=True)
    for name in FILES:
        shutil.copyfile(ORIGINAL / name, WORK / name)
    # Trang lấy tên file làm tên bài, nên tên file phải đúng bằng tên bài.
    steps = steps_of(OLD_PICK)[:5]
    (READY / f"{PICK}.json").write_text(json.dumps({"steps": steps}, indent=1), encoding="utf-8")
    rig = Rig(WORK)
    try:
        rig.do("start")
        rig.check("bản chép giống file thật", unchanged())
        old = rig.flow.refusals(OLD_PICK, "pick")
        rig.check("bài gắp 6 bước bị từ chối vì mở kẹp lại", old == ["Kẹp mở lại sau khi đã đóng, kiện sẽ rơi."], old)
        rig.do("seq_import", name=PICK, steps=load(READY / f"{PICK}.json")["steps"])
        rig.do("flow_config", config=CHANGE)
        found = rig.flow.assigned()
        rig.check("chỉ có 2 bài được gán, không bài nào bị từ chối", [(a["kind"], a["name"], a["why"]) for a in found] == [("pick", PICK, []), ("drop", DROP, [])], found)
        config = load(WORK / "luong.json")
        before = load(ORIGINAL / "luong.json")
        rig.check("chỉ đổi 4 mục cài đặt", {k for k in config if config[k] != before.get(k)} == set(CHANGE), [k for k in config if config[k] != before.get(k)])
        order = rig.app.scanner.lookup(LABEL, scanned=True)
        rig.check("trang QR chỉ hiện nơi đến, còn Bãi do luồng chọn theo cân", "Vùng thả" not in dict(order["rows"]) and "Nơi đến" in dict(order["rows"]), order["rows"])
        margin(rig, config)
    finally:
        rig.close()
    report("chuan_bi", rig)


def margin(rig, config):
    """Hộp ngang lệch tâm bao nhiêu pixel thì bị từ chối (dưới min_share)."""
    def good(dx, dy):
        return not zones.look([[CENTRE[0] + dx, CENTRE[1] + dy, *SIDES["ngang"], 0.9]], [1280, 720], config)["why"]
    assert good(0, 0)
    far = {name: next(n for n in range(1, 700) if not good(n * x, n * y)) - 1 for name, x, y in (("trái", -1, 0), ("phải", 1, 0), ("lên", 0, -1), ("xuống", 0, 1))}
    share = zones.shares([*CENTRE, *SIDES["ngang"]], [1280, 720], config["zones"])["Ô 1"]
    rig.check("biên của Ô 1 cho hộp ngang", share >= config["min_share"], f"ở tâm đo được {share}%; còn nhận khi lệch tối đa (pixel) {far}")


def unchanged():
    saved = load(ORIGINAL / "sha256.json")
    return all(digest(path) == saved[name] == digest(ORIGINAL / name) for name, path in sources().items())


def report(name, rig):
    folder = LOGS / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ket_qua.json").write_text(json.dumps(rig.checks, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "su_kien.txt").write_text("\n".join(rig.hw.events), encoding="utf-8")
    bad = [c for c in rig.checks if not c["ok"]]
    print(f"{'ĐẠT ' if not bad else 'HỎNG'} {name}: {len(rig.checks) - len(bad)}/{len(rig.checks)}")
    for c in bad:
        print(f"   HỎNG {c['name']}: {c['detail']}")
    return not bad


def one(name):
    folder = LOGS / name / "du_lieu"
    shutil.rmtree(LOGS / name, ignore_errors=True)
    folder.mkdir(parents=True)
    for file in FILES:
        shutil.copyfile(WORK / file, folder / file)
    rig = Rig(folder)
    try:
        rig.ready()
        SCENARIOS[name](rig)
    except Exception as exc:  # hỏng thì vẫn phải có nhật ký
        rig.check("chạy hết tình huống", False, f"{type(exc).__name__}: {exc} | luồng: {rig.flow.state} | {rig.flow.results[-1:]}")
    finally:
        rig.close()
    return report(name, rig)


def everything():
    jobs = [subprocess.Popen([sys.executable, __file__, "--mot", name]) for name in SCENARIOS]
    bad = sum(job.wait() != 0 for job in jobs)
    print("File thật không đổi." if unchanged() else "FILE THẬT ĐÃ ĐỔI")
    return not bad


def leave_open():
    rig = Rig(WORK)
    try:
        server = make_server(rig.app, PORT)
    except OSError:
        rig.close()
        return print(f"Cổng {PORT} đang bận: http://127.0.0.1:{PORT}")
    rig.ready()
    rig.app.watch_pages(LEASE_S)  # như chương trình thật: đóng hết trang thì máy tự dừng
    print(f"MÔ PHỎNG đang mở: http://127.0.0.1:{PORT}/pqc/  (Ctrl+C để đóng)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        rig.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "--chuan-bi":
        prepare()
    elif what == "--tat-ca":
        sys.exit(not everything())
    elif what == "--mot":
        sys.exit(not one(sys.argv[2]))
    elif what == "--mo":
        leave_open()
    else:
        print(__doc__)
