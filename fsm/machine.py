"""Máy trạng thái điều khiển một chu trình: IDLE -> DETECT -> SCAN -> WEIGH -> DECIDE -> PICK -> PLACE."""
import logging
import time
from enum import Enum

from comms.mentor_adapter import JobRejected, MentorAdapter
from fuzzy.controller import assess
from qr.decoder import decode_qr, parse_payload, zone_for_origin
from vision.coords import px_to_mm

log = logging.getLogger(__name__)


class State(Enum):
    IDLE = 1
    DETECT = 2
    SCAN = 3
    WEIGH = 4
    DECIDE = 5
    PICK = 6
    PLACE = 7
    ERROR = 8
    MANUAL = 9


class Brain:
    def __init__(self, cfg, camera, detector, scale, esp32, backend=None, *, supervisor=None):
        self.cfg, self.camera, self.detector = cfg, camera, detector
        self.scale, self.esp32, self.backend = scale, esp32, backend
        self.mentor = esp32 if isinstance(esp32, MentorAdapter) else None
        self._supervisor = supervisor
        self.state = State.IDLE
        self.estopped = False
        self._last_poll = 0.0
        self._reset()
        self._announce()

    def _reset(self):
        self.frame = self.det = self.zone = self.parcel_id = None
        self.weight = 0.0
        self.risk = None
        self.qr_text = ""
        self.grip = self.speed = 50.0
        self.qr_fails = 0
        self.hw_error = ""
        self._job_id = None
        self._cycle_id = None

    def _go(self, state, **info):
        self.state = state
        self._announce(**info)

    def _announce(self, **info):
        log.info("state %s %s", self.state.name, info or "")
        if self.backend:
            self.backend.publish_state(self.state.name, parcel=self.parcel_id, zone=self.zone, **info)

    def _send(self, x, y, zone, grip, speed):
        # esp32 nhận toạ độ lấy (x,y) + tên vùng thả; bảng vùng nằm trong firmware
        return self.esp32.send({"x": round(x, 1), "y": round(y, 1), "zone": zone,
                                "grip": round(grip), "speed": round(speed)})

    def step(self):
        """Chạy đúng một bước; gọi lặp trong vòng lặp chính."""
        self._step()
        if self._supervisor is not None:
            self._supervisor.brain_progress()

    def _step(self):
        before = self.state
        self._poll_manual()
        if self.mentor:
            self.mentor.service()
            fault = self.mentor.status().fault
            if fault:
                if self.state != State.ERROR:
                    self._hold_pickup(fault)
                return
        if self.state != before:
            return   # lệnh tay vừa đổi trạng thái: để bước sau xử lý
        getattr(self, "_do_" + self.state.name.lower())()

    # ---- lệnh tay từ backend ----
    def _poll_manual(self):
        if not self.backend:
            return
        now = time.monotonic()
        if now - self._last_poll < self.cfg["backend"]["poll_interval_s"]:
            return
        self._last_poll = now
        m = self.backend.poll_manual()
        if not m:
            return
        cmd = m.get("cmd")
        if self.mentor and cmd in ("manual_on", "estop") and self._job_id is not None:
            # Hủy trước khi đọc phản hồi có thể chuyển job sang pha đặt.
            self.mentor.cancel(self._job_id)
        if cmd == "estop":
            if self._supervisor is not None:
                self._supervisor.request_stop()
            self.estopped = True
            self._go(State.MANUAL, estop=True)
        elif cmd == "manual_on" and self.state != State.MANUAL:
            self._go(State.MANUAL)
        elif cmd == "manual_off" and self.state == State.MANUAL:
            if self.mentor and (self.estopped or self.mentor.status().fault):
                return
            if self.mentor and self._cycle_id and self.mentor.status().cycle == self._cycle_id:
                self._hold_pickup("claimed parcel interrupted; wait for station clearance")
                return
            self.estopped = False
            self._reset()
            self._go(State.IDLE)
        elif cmd == "pick" and self.state == State.MANUAL and not self.estopped:
            if self.mentor:
                self._announce(manual_pick=False, reason="mentor pickup requires a detected, weighed parcel")
                return
            ok, why = self._send(m["x"], m["y"], m["zone"], 50, 50)
            self._announce(manual_pick=ok, reason=why)

    def _do_manual(self):
        pass  # chờ lệnh từ backend

    # ---- chu trình tự động ----
    def _do_idle(self):
        self._reset()
        if self.mentor:
            self._cycle_id = self.mentor.claim_detection()
            if self._cycle_id is None:
                return
        self.frame = self.camera.read()
        if self.frame is not None:
            self._go(State.DETECT)
        elif self.mentor:
            self._hold_pickup("camera frame unavailable for stopped parcel")

    def _do_detect(self):
        self.det = self.detector.detect(self.frame)
        if self.det is None:
            if self.mentor:
                self._hold_pickup("stopped parcel missing from camera frame")
            else:
                self._go(State.IDLE)
        elif self.det.cls == "damaged":
            self.zone = "REJECT"
            self._go(State.WEIGH if self.mentor else State.PICK, reason="damaged")
        else:
            self._go(State.SCAN)

    def _do_scan(self):
        self.qr_text = decode_qr(self.frame)
        parsed = parse_payload(self.qr_text)
        zone = zone_for_origin(parsed[1], self.cfg["origin_to_zone"]) if parsed else None
        if zone:
            self.parcel_id, self.zone = parsed[0], zone
            self._go(State.WEIGH)
            return
        self.qr_fails += 1
        log.info("QR fail %d", self.qr_fails)
        if self.mentor:
            # Một lần đọc trên ảnh đã gắn với kiện đang dừng.
            self.zone = "REJECT"
            self._go(State.WEIGH, reason="qr")
        elif self.qr_fails >= self.cfg["thresholds"]["qr_max_failures"]:
            self._go(State.ERROR, reason="qr")
        else:
            self.frame = self.camera.read()   # thử lại với ảnh mới
            if self.frame is None:
                self._go(State.ERROR, reason="qr")

    def _do_weigh(self):
        self.weight = self.mentor.read_kg(self._cycle_id) if self.mentor else self.scale.read_kg()
        if self.mentor:
            try:
                self.mentor.check_weight(self.weight)
            except JobRejected as exc:
                self._hold_pickup(str(exc))
                return
        self._go(State.DECIDE, weight=self.weight)

    def _do_decide(self):
        t = self.cfg["thresholds"]
        risk, self.grip, self.speed = assess(self.weight, self.det.conf, self.det.cls)
        self.risk = risk
        if (not self.mentor and self.weight > t["max_weight_kg"]) or risk > t["reject_risk"]:
            self.zone = "REJECT"
        self._go(State.PICK, risk=round(risk))

    def _do_pick(self):
        if self.mentor:
            self._pick_mentor()
            return
        x, y = px_to_mm(self.det.cx, self.det.cy, self.cfg["coords"])
        ok, why = self._send(x, y, self.zone, self.grip, self.speed)
        if ok:
            self._go(State.PLACE)
        else:
            self.hw_error = why
            self._go(State.ERROR, reason=why)

    def _pick_mentor(self):
        if self._job_id is None:
            try:
                self._job_id = self.mentor.start({"cycle": self._cycle_id, "pixel": (self.det.cx, self.det.cy),
                                                  "zone": self.zone, "weight_kg": self.weight})
            except JobRejected as exc:
                self._hold_pickup(str(exc))
            return
        job = self.mentor.poll(self._job_id)
        if job.reason:
            self._hold_pickup(job.reason)
        elif job.state == "done":
            self._go(State.PLACE)

    def _hold_pickup(self, reason):
        self.hw_error = reason
        self._go(State.ERROR, reason=reason)

    def _do_place(self):
        log.info("parcel %s -> zone %s", self.parcel_id, self.zone)
        self._go(State.IDLE)

    def _do_error(self):
        if self.mentor and self._cycle_id and self.mentor.status().cycle == self._cycle_id:
            return  # Giữ kiện tại trạm cho đến khi trạm báo trống.
        if self.mentor or self.hw_error:
            self._go(State.IDLE)   # lỗi phần cứng: bỏ chu trình, chờ kiện kế
        else:
            self.zone = "REJECT"   # lỗi QR: đưa kiện vào vùng loại bỏ
            self._go(State.PICK, reason="qr")
