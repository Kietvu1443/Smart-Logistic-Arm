"""Quét QR bằng camera và tra đơn. Không dùng chung khóa hay lỗi với phần điều khiển tay máy."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

import camera_setting

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import load_config

WORKER = [sys.executable, str(Path(__file__).with_name("camera_worker.py"))]
UNWATCHED_S = 5   # trang không xin hình nữa thì tắt camera
CLOSE_S = 2       # chờ camera tự đóng, để nó trả lại phơi sáng tự động
FROZEN_S = 15     # camera không ra hình mới thì coi là treo
GONE_S = 1        # nhãn vừa đọc phải rời khung hình chừng này mới được đọc lại

CAMERA_ERRORS = {
    "none": "Không tìm thấy camera quét QR (USB {}). Cắm lại đúng camera đó rồi thử lại, hoặc đổi camera trong Nâng cao. Webcam khác không được dùng thay.",
    "busy": "Không mở được camera. Đóng ứng dụng khác đang dùng camera (Zoom, Teams, OBS) rồi thử lại.",
    "lost": "Mất hình từ camera. Kiểm tra cáp rồi thử lại.",
    "frozen": "Camera không phản hồi. Rút camera ra, cắm lại rồi thử lại.",
    "crash": "Camera dừng đột ngột. Thử lại.",
}
STATUSES = {"ACTIVE": "Đang hoạt động", "INACTIVE": "Tạm ngưng", "RETIRED": "Đã hủy"}
BAD_CODE = "Mã không đúng dạng. Ví dụ: PKG-0123456789AB hoặc P001|HN."
UNASSIGNED = "chưa gán nơi đến"
PLACES = ("HN", "HCM", "DN")
BROKEN = "File nhan.json bị hỏng. Sửa hoặc đổi tên file rồi thử lại."
OFFLINE = "Chưa tra được vì cơ sở dữ liệu đang tắt."


def problem(title, code="", note="", action="scan"):
    """action là nút chính trên trang: scan (quét mã khác), retry (thử lại), login (đăng nhập)."""
    return {"kind": "error", "title": title, "code": code, "rows": [], "note": note, "action": action}


def grams(value):
    return f"{float(value):g} g"


class Scanner:
    def __init__(self, worker=WORKER, config=ROOT / "config.yaml", labels=Path(__file__).with_name("nhan.json"),
                 setting=camera_setting.FILE, weights=None):
        self.weights = weights or Path(labels).with_name("khoi_luong.json")
        self.worker, self.config, self.labels, self.setting = worker, config, labels, setting
        self.lock = threading.RLock()
        self.process = None
        self.frame, self.size = b"", ""
        self.error, self.seen, self.order = "", "none", None
        self.paused = False
        self.asked = self.heard = 0.0
        self.last_text, self.last_seen = "", 0.0
        self.box = 0  # tăng mỗi lần bắt đầu quét: kết quả của lần quét cũ về muộn thì bỏ
        self.taken = self.refused = ""  # mã nhận gần nhất; mã không được nhận cho kiện này
        self.preview, self.cameras = "", []  # đang xem thử webcam nào để chọn; các webcam đang cắm
        self.token = ""  # phiên đăng nhập, chỉ giữ trong bộ nhớ

    # ---------- camera ----------
    def start(self, preview=""):
        """preview: mã USB của webcam xem thử trong Nâng cao. Khi xem thử thì không nhận mã nào."""
        if preview != self.preview:
            self.stop()
        with self.lock:
            self.preview = preview
            self.error, self.order, self.seen, self.paused = "", None, "none", False
            self.box, self.refused = self.box + 1, ""
            self.asked = self.heard = time.monotonic()
            if self.process:
                return
            self.frame = b""
            self.process = subprocess.Popen(self.worker + (["--xem", preview] if preview else []), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            for job in (self._read, self._watch):
                threading.Thread(target=job, args=(self.process,), daemon=True).start()

    def next_box(self):
        """Cho chế độ tự động: quét kiện mới từ đầu, trả về số của lần quét ("box" trong snapshot).

        Gọi khi kiện cũ đã rời khung hình. Mở lại camera để không còn hình hay mã đang đọc dở của kiện cũ.
        Mã trùng với mã nhận gần nhất không được nhận, "seen" là "repeat": người dùng phải xử lý kiện đó.
        Phải gọi picture() đều đặn trong lúc chờ, nếu không camera tự tắt sau UNWATCHED_S.
        """
        with self.lock:
            self.order = None
            self.last_text = ""  # kiện mới: mã trùng do refused quyết định, không do khung hình của lần quét trước
        self.stop()
        with self.lock:
            self.start()
            self.refused = self.taken
            return self.box

    def stop(self, error="", process=None):
        """process: chỉ dừng nếu vẫn là tiến trình này."""
        with self.lock:
            if not self.process or process not in (None, self.process):
                return
            process, self.process = self.process, None
            camera = camera_setting.label(self.preview or camera_setting.load(self.setting)) or "chưa chọn"
            self.error, self.frame = error and CAMERA_ERRORS[error].format(camera), b""
        process.stdin.close()
        try:
            process.wait(CLOSE_S)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def _watch(self, process):
        while self.process is process:
            now = time.monotonic()
            if now - self.asked > UNWATCHED_S:
                self.stop(process=process)
            elif now - self.heard > FROZEN_S:
                self.stop("frozen", process)
            time.sleep(0.2)

    def _read(self, process):
        with process.stdout as pipe:
            while line := pipe.readline():
                info = json.loads(line)
                if "error" in info:
                    return self.stop(info["error"], process)
                frame = pipe.read(info["jpeg"])
                if len(frame) < info["jpeg"]:
                    break
                if self._take(process, info, frame):
                    order = self.lookup(info["text"], scanned=True)
                    with self.lock:
                        if self.process is process and self.paused:
                            self.order = order
        self.stop("crash", process)

    def _take(self, process, info, frame):
        """Nhận một khung hình. True nếu vừa đọc được một nhãn mới."""
        with self.lock:
            if self.process is not process:
                return False
            now = self.heard = time.monotonic()
            self.frame, self.seen, self.size = frame, info["seen"], info["size"]
            if self.preview or info["seen"] not in ("valid", "foreign"):
                return False
            repeated = info["text"] == self.last_text and now - self.last_seen < GONE_S
            self.last_text, self.last_seen = info["text"], now
            if info["text"] == self.refused:
                self.seen = "repeat"
                return False
            if repeated or self.paused:
                return False
            self.paused, self.taken = True, info["text"]
            return True

    # ---------- tra đơn ----------
    def _places(self):
        """nhan.json: {nội dung nhãn có sẵn: nơi đến}. Chỉ nằm trên máy này. None là file hỏng."""
        try:
            places = json.loads(self.labels.read_text(encoding="utf-8"))
            return places if isinstance(places, dict) and all(p in PLACES for p in places.values()) else None
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError):
            return None

    def _printed_label(self, code, config):
        """Nhãn có sẵn trên hộp: nơi đến do người dùng gán một lần. Chưa gán thì không có vùng thả, tay máy không được gắp."""
        from backend.app.qr_contract import PUBLIC_ID
        places = self._places()
        place = (places or {}).get(code, "")
        zone = config["origin_to_zone"].get(place)
        name = code.rsplit("/", 1)[-1].upper()
        return {
            "kind": "ok" if zone else "warn", "code": code, "action": "scan", "title": name if PUBLIC_ID.fullmatch(name) else "Nhãn có sẵn trên hộp",
            "rows": [["Nội dung", code], ["Nơi đến", place or UNASSIGNED]],
            "note": BROKEN if places is None else "" if zone else "Đừng cho tay máy gắp kiện này."
                    + ("" if place else " Chọn nơi đến một lần, lần sau tự nhớ."),
            "assign": place,
        }

    def assign(self, code, place):
        """Gán nơi đến cho nhãn đang hiện trên trang."""
        with self.lock:
            order, places = self.order, self._places()
            if place not in PLACES or not order or "assign" not in order or order["code"] != code:
                return False
            if places is not None:
                temp = self.labels.with_name(self.labels.name + ".tmp")
                temp.write_text(json.dumps({**places, code: place}, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(temp, self.labels)
            self.order = self._printed_label(code, load_config(self.config))
            return places is not None

    def lookup(self, text, scanned=False):
        """scanned: mã do camera đọc. Gõ tay một mã lạ thì chỉ nhận nếu đã có trong bảng, để gõ nhầm không thành nhãn mới."""
        from qr.staged_decoder import STATUS_VALID, validate_payload  # nạp OpenCV, chỉ khi cần
        from backend.app.qr_contract import PUBLIC_ID
        config = load_config(self.config)
        code = text.strip()
        if PUBLIC_ID.fullmatch(code.upper()):  # gõ tay thì không có phần địa chỉ web
            return self._from_database(code.upper(), config)
        status, public_id, legacy = validate_payload(code, hostname=config["inspection"]["qr_hostname"])
        if status != STATUS_VALID:
            if code and (scanned or code in (self._places() or {})):
                return self._printed_label(code, config)
            return problem(BAD_CODE, code[:60])
        if public_id:
            return self._from_database(public_id, config)
        zone = config["origin_to_zone"].get(legacy["origin"])
        return {
            "kind": "ok" if zone else "warn", "code": code, "action": "scan",
            "title": f"Kiện {legacy['parcel_id']}",
            "rows": [["Nơi đến", legacy["origin"]]],
            "note": "Đọc từ nhãn, không cần cơ sở dữ liệu." if zone else
                    f"Nơi đến {legacy['origin']} chưa được gán vùng thả. Đừng cho tay máy gắp kiện này.",
        }

    @staticmethod
    def _api(config):
        base = config["inspection"]["api_base_url"].rstrip("/")
        url = urlsplit(base)
        if url.scheme != "https" and url.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("api_base_url phải là https hoặc chính máy này")  # mật khẩu đi qua đây
        return base

    def _from_database(self, public_id, config):
        if not self.token:
            return self._ask_login(public_id, config)
        try:
            reply = requests.get(f"{self._api(config)}/parcels/{public_id}/lookup", timeout=2, allow_redirects=False,
                                 headers={"Authorization": f"Bearer {self.token}"})
            if reply.status_code == 401:
                self.token = ""
                return self._ask_login(public_id, config, "Phiên đăng nhập đã hết hạn.")
            if reply.status_code == 404:
                return problem("Không có đơn này trong cơ sở dữ liệu.", public_id)
            reply.raise_for_status()
            found = reply.json()
            good = found["status"] == "ACTIVE" and found["product_active"]
            weight = found["expected_weight_g"]
            return {
                "kind": "ok" if good else "warn", "code": public_id, "action": "scan", "title": found["product_name"],
                "rows": [["Mã kiện", public_id], ["Trạng thái", STATUSES[found["status"]]],
                         ["Khối lượng", "Chưa có quy cách" if weight is None else
                          f"{grams(weight)} ± {grams(found['tolerance_g'])}"]],
                "note": "" if good else "Đơn hoặc sản phẩm này không còn hoạt động.",
                "expected_g": None if weight is None else float(weight), "blocked": not good,
            }
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return self._offline(public_id)

    @staticmethod
    def _offline(code):
        return problem(OFFLINE, code, "Nhãn dạng P001|HN vẫn dùng được khi không có cơ sở dữ liệu.", "retry")

    def _ask_login(self, public_id, config, why="Cần đăng nhập để tra đơn này."):
        """Chỉ hỏi mật khẩu khi cơ sở dữ liệu đang chạy."""
        try:
            requests.get(f"{self._api(config)}/health/ready", timeout=2, allow_redirects=False).raise_for_status()
        except (requests.RequestException, ValueError):
            return self._offline(public_id)
        return problem(why, public_id, action="login")

    def login(self, username, password, code):
        config = load_config(self.config)
        try:
            reply = requests.post(f"{self._api(config)}/auth/login", timeout=5, allow_redirects=False,
                                  json={"username": username, "password": password})
            if reply.status_code in (401, 422):
                return problem("Sai tên hoặc mật khẩu.", code, action="login")
            if reply.status_code == 429:
                return problem("Đăng nhập sai nhiều lần. Chờ một phút rồi thử lại.", code, action="login")
            reply.raise_for_status()
            self.token = reply.json()["access_token"]
        except (requests.RequestException, ValueError, KeyError):
            return self._offline(code)
        return self.lookup(code)

    # ---------- khối lượng đúng, cho luồng tự động ----------
    def _weights(self):
        """khoi_luong.json: {mã: số gam}. Chỉ nằm trên máy này. None là file hỏng."""
        try:
            weights = json.loads(self.weights.read_text(encoding="utf-8"))
            return weights if isinstance(weights, dict) and all(type(g) in (int, float) and g > 0 for g in weights.values()) else None
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return None

    def expected(self, order):
        """(số gam đúng, lý do không dùng được đơn này). Cơ sở dữ liệu trước, rồi tới bảng trên máy này."""
        if order.get("blocked"):
            return None, order["note"]
        # Mã sai dạng hoặc đơn không tồn tại thì dừng. Cơ sở dữ liệu tắt hoặc chưa đăng nhập thì vẫn dùng được bảng trên máy.
        if order["kind"] == "error" and order["action"] not in ("retry", "login"):
            return None, order["title"]
        if order.get("expected_g"):
            return order["expected_g"], ""
        weights = self._weights()
        if weights is None:
            return None, "File khoi_luong.json bị hỏng. Sửa hoặc đổi tên file rồi thử lại."
        return weights.get(order["code"]), ""

    def set_weight(self, code, grams):
        weights = self._weights()
        if weights is None:
            return False
        temp = self.weights.with_name(self.weights.name + ".tmp")
        temp.write_text(json.dumps({**weights, code: grams}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, self.weights)
        return True

    # ---------- chọn camera ----------
    def choose(self, name, body):
        """camera_list, camera_preview, camera_save: chỉ nhận webcam đang cắm."""
        camera, self.cameras = body.get("camera"), list(camera_setting.plugged())
        if name == "camera_list":
            return True
        if camera not in self.cameras:
            return False
        if name == "camera_preview":
            self.start(camera)
        else:
            self.stop()
            camera_setting.save(camera, self.setting)
        return True

    # ---------- trang web ----------
    def act(self, name, body):
        if name == "scan_start":
            self.start()
        elif name == "scan_next_box":
            self.next_box()
        elif name == "scan_stop":
            self.stop()
            self.error = ""
        elif name in ("camera_list", "camera_preview", "camera_save"):
            return self.choose(name, body)
        elif name == "order_clear":
            self.order = None
        elif name == "order_assign":
            return self.assign(body.get("code"), body.get("place"))
        else:
            texts = [body.get(k, "") for k in ("code", "username", "password")]
            if not all(isinstance(t, str) and len(t) <= 300 for t in texts):
                return False
            code, username, password = texts
            box = self.box
            order = self.login(username, password, code) if name == "order_login" else self.lookup(code)
            with self.lock:
                if box == self.box:
                    self.order = order
        return True

    def picture(self):
        self.asked = time.monotonic()
        return self.frame

    def snapshot(self):
        with self.lock:
            return {"scan": {"on": self.process is not None, "ready": bool(self.frame), "error": self.error,
                             "seen": self.seen, "box": self.box, "preview": self.preview,
                             "camera": camera_setting.load(self.setting), "cameras": self.cameras}, "order": self.order}


ACTIONS = ("scan_start", "scan_next_box", "scan_stop", "order_clear", "order_lookup", "order_login", "order_assign",
           "camera_list", "camera_preview", "camera_save")
