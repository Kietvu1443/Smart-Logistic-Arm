"""Luồng tự động một kiện: máy chủ thật, bo mạch giả có kiện giả chạy trên băng. Không nói gì về phần cứng thật."""
import json
import sys
import time
from pathlib import Path

import pytest

from tests import hmi2_flow_world as sim
from tests.hmi2_fake_board import FakeBoard
from tests.test_hmi2_firmware import SimSerial, board, exe  # noqa: F401 (fixture)

import eye as hmi2_eye
import flow as hmi2_flow
import scan
import server as hmi2

FAST = 8  # đồng hồ của bo mạch giả chạy nhanh hơn chừng này lần
HERE = Path(__file__).parent
END = ("done", "stopped")


class StubScanner(scan.Scanner):
    """Scanner thật, chỉ thay tiến trình camera: đọc được nhãn khi kiện nằm ở IR 1."""
    label, camera_error, blind = "P001|HN", "", False

    def __init__(self, board, *args, **kwargs):
        super().__init__([], *args, **kwargs)
        self.board = board

    def start(self, preview=""):
        self.error, self.order, self.seen, self.box, self.refused = "", None, "none", self.box + 1, ""

    def stop(self, error="", process=None):
        pass

    def picture(self):
        if self.camera_error:
            self.error = self.camera_error
        elif self.board.ir[0] and not self.blind and not self.order:
            if self.label == self.refused:
                self.seen = "repeat"
            else:
                self.taken = self.label
                self.order = self.lookup(self.label, scanned=True)


class StubEye:
    """Thay tiến trình YOLO: khung kiện lấy thẳng từ băng giả. extra(boxes) để làm sai lệch."""

    def __init__(self, board):
        self.board, self.process, self.error, self.jpeg, self.number = board, None, "", b"", 0
        self.shape, self.extra, self.broken = "vuong", lambda boxes: boxes, ""
        self.hold = False

    def start(self):
        if self.hold:
            return
        self.process, self.error = None if self.broken else True, self.broken

    def stop(self):
        self.process = None

    @property
    def shot(self):
        if not self.process:
            return None
        self.number += 1
        boxes = self.extra([[*box, 0.9] for box in self.board.view(self.shape)])
        return {"boxes": boxes, "size": [1280, 720], "ms": 5, "number": self.number, "began": time.monotonic()}

    def latest(self):
        return self.shot


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(hmi2, "JOINT_GAP_S", 0)
    monkeypatch.setattr(hmi2_flow, "TICK", 0.01)
    monkeypatch.setattr(hmi2_flow, "COAST_S", 0.9 / FAST)
    monkeypatch.setattr(hmi2_flow, "CAMERA_LAG_S", 0.02)
    made = []

    def make(scenario="GIA-TOT", config=None, allow_real=False):
        board = FakeBoard(scenario, lambda: time.monotonic() * FAST)
        board.silent_s = board.other.silent_s = 2.0 * FAST
        sim.ready_board(board)
        sim.write_files(tmp_path, {**sim.CONFIG, **(config or {})})
        settings = tmp_path / "config.yaml"
        settings.write_text('origin_to_zone: {HN: A}\ninspection: {api_base_url: "http://127.0.0.1:9/api/v1", qr_hostname: kiloarm.qd.je}\n', encoding="utf-8")
        scanner = StubScanner(board, settings, tmp_path / "nhan.json")
        scanner.set_weight("P001|HN", 100)
        app = hmi2.Hmi(tmp_path, lambda _: board.open(), lambda: [{"device": "GIA", "description": "", "arm": True}],
                       scanner=scanner, eye=StubEye(board), allow_real=allow_real)
        app.board = board
        made.append(app)
        assert app.act("start", {}), app.error
        return app
    yield make
    for app in made:
        app.close()
        assert not app.board.clash, "băng tải và tay máy đã chạy cùng lúc"


def until(check, app=None, timeout=12):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, app and (app.flow.state, app.flow.prompt, app.flow.results[-1:])
        time.sleep(0.005)


def asked(app, text, timeout=12):
    """Chờ luồng hỏi hoặc dừng với một câu có chữ này."""
    until(lambda: app.flow.prompt or not app.flow.running, app, timeout)
    assert app.flow.prompt and text in app.flow.prompt["text"], (app.flow.state, app.flow.prompt, app.flow.results[-1:])
    return app.flow.prompt


def say(app, choice, value=None):
    old = app.flow.prompt
    assert app.act("flow_answer", {"id": old["id"], "choice": choice, "value": value}), app.error
    until(lambda: app.flow.prompt is not old, app)


def begin(app, grams=100.0, step=False, **box):
    app.board.put_box(grams, **box)
    assert app.act("flow_start", {"step": step}), app.error


def place(app, **kwargs):
    begin(app, **kwargs)
    asked(app, "Đã cân")
    app.board.move_to_belt()
    say(app, "placed")


def finish(app, result):
    until(lambda: not app.flow.running, app)
    row = app.flow.results[-1]
    assert row["result"] == result, row
    assert app.status["belt"]["run"] == 0 and app.flow.state in END
    return row


def motions(app):
    return [c.split(" ", 1)[1] for c in app.board.received if any(k in c for k in (" RUN:", " HOME", " BELT:TO", " BELT:BACK", " BELT:START", " SERVO:", "A2:RUN", "A2:SERVO", "A2:ENABLE"))]


# ---------- chạy xong ----------
def test_first_test_of_tomorrow_one_square_100_g_box_to_area_a(rig, tmp_path):
    """Một hộp vuông khoảng 100 g, một Zone băng, một cặp bài, Bãi A."""
    app = rig(config={"pick": {"Zone 1": {"vuong": "gắp vuong"}}, "drop": {"vuong": {"A": "thả A"}}})
    place(app, grams=103.4)
    row = finish(app, "ok")
    assert {k: row[k] for k in ("weight_g", "code", "expected_g", "area", "zone", "shape", "share", "pick", "drop")} == {
        "weight_g": 103.4, "code": "P001|HN", "expected_g": 100, "area": "A", "zone": "Zone 1", "shape": "vuong", "share": 100, "pick": "gắp vuong", "drop": "thả A"}
    [(box, angles)] = app.board.dropped
    assert angles[0] == sim.AREA_BASE["A"] and app._at_home()
    assert [m.split(":")[0] + ":" + m.split(":")[1] if ":" in m else m for m in motions(app)][0:2] == ["BELT:TO", "BELT:TO"]
    assert [m.split(":")[0] for m in motions(app)] == ["BELT", "BELT", "RUN", "RUN", "HOME"]
    assert json.loads((tmp_path / "ket_qua.jsonl").read_text(encoding="utf-8"))["mode"] == "gia"
    assert not [c for c in app.board.received if "A2:" in c and "STATUS" not in c]


@pytest.mark.parametrize("shape", list(FakeBoard.SIDES))
@pytest.mark.parametrize("area, grams", [("A", 100), ("B", 200), ("C", 300)])
def test_every_shape_and_area_uses_its_own_sequences(rig, shape, area, grams):
    app = rig()
    app.eye.shape = shape
    app.scanner.set_weight("P001|HN", grams)
    place(app, grams=grams)
    row = finish(app, "ok")
    assert (row["shape"], row["area"], row["pick"], row["drop"]) == (shape, area, f"gắp {shape}", f"thả {area}")
    assert app.board.dropped[0][1][0] == sim.AREA_BASE[area]


def test_step_mode_waits_before_every_belt_and_arm_action(rig):
    app = rig()
    place(app, step=True)
    for text in ("chạy tới IR 1", "quét QR", "chạy tới IR 2", "bài gắp gắp vuong", "bài thả thả A vào Bãi A", "về tư thế nghỉ"):
        asked(app, text)
        before = motions(app)
        time.sleep(0.15)
        assert motions(app) == before and not app.status["belt"]["run"] and not app.status["busy"]
        say(app, "next")
    finish(app, "ok")


def test_reweigh_before_placing(rig):
    app = rig()
    begin(app)
    asked(app, "100 g")
    app.board.put_box(110)
    say(app, "reweigh")
    asked(app, "110 g")


def test_two_boxes_in_a_row_and_the_same_label_needs_a_yes(rig):
    app = rig()
    place(app)
    finish(app, "ok")
    place(app)
    asked(app, "trùng với kiện vừa quét")
    say(app, "reuse")
    finish(app, "ok")
    assert len(app.board.dropped) == 2


# ---------- trả hàng ----------
@pytest.mark.parametrize("grams, want, back", [
    (120, 100, ""), (120.1, 100, "lệch 20.1 g"), (80, 100, ""), (79.9, 100, "lệch 20.1 g"), (70, 70, ""), (69, 70, "không thuộc Bãi"), (130, 130, ""),
    (131, 130, "không thuộc Bãi"), (150, 150, "không thuộc Bãi"), (330, 330, ""), (331, 330, "không thuộc Bãi")])
def test_weight_rules(rig, grams, want, back):
    app = rig()
    app.scanner.set_weight("P001|HN", want)
    place(app, grams=grams)
    if not back:
        finish(app, "ok")
        return
    asked(app, back)
    assert app.flow.prompt["text"].startswith("Trả hàng") and app.status["ir"] == [1, 0]
    say(app, "removed")  # chưa lấy ra thật
    asked(app, "vẫn thấy vật")
    app.board.take_box()
    say(app, "removed")
    assert back in finish(app, "returned")["reason"]
    assert len(motions(app)) == 1  # chỉ một lần băng chạy tới IR 1


def test_return_by_reversing_the_belt_for_the_set_time(rig):
    app = rig(config={"return": "reverse", "back_limit_s": 2})
    place(app, grams=150)
    until(lambda: app.status["belt"]["run"] and app.status["belt"]["dir"] == "REV", app)
    began = time.monotonic()
    asked(app, "Băng đã chạy lùi")
    assert time.monotonic() - began > 1.7  # chạy đủ giờ, không dừng sớm khi kiện đã qua IR 1
    assert app.status["belt"]["run"] == 0 and app.status["belt"]["dir"] == "FWD"
    app.board.take_box()
    say(app, "removed")
    finish(app, "returned")
    assert motions(app)[1:] == ["BELT:START"]


def test_send_back_button_when_the_setting_leaves_it_to_a_person(rig):
    app = rig(config={"back_limit_s": 2})
    place(app, grams=150)
    prompt = asked(app, "Trả hàng")
    assert "back" in prompt["choices"] and app.status["ir"] == [1, 0]
    say(app, "back")
    asked(app, "Băng đã chạy lùi")
    assert "back" not in app.flow.prompt["choices"] and app.status["belt"]["run"] == 0
    app.board.take_box()
    say(app, "removed")
    finish(app, "returned")


def test_stop_cuts_a_belt_return_short(rig):
    app = rig(config={"return": "reverse", "back_limit_s": 60})
    place(app, grams=150)
    until(lambda: app.status["belt"]["run"] and app.status["belt"]["dir"] == "REV", app)
    assert app.act("stop", {}), app.error
    finish(app, "stopped")
    assert app.status["belt"]["dir"] == "FWD"


@pytest.mark.parametrize("state, step", [("weigh", False), ("place", False), ("belt1", False), ("qr", False), ("belt2", False), ("look", False), ("look", True)])
def test_damaged_button_works_until_the_pick_starts(rig, state, step):
    app = rig()
    app.scanner.blind = state == "qr"
    if state == "look" and not step:
        app.eye.extra = lambda boxes: []
    if state == "weigh":
        assert app.act("flow_start", {}), app.error
    elif state == "place":
        begin(app)
        asked(app, "Đã cân")
    else:
        place(app, step=step)
    while step and "bài gắp" not in (app.flow.prompt or {"text": ""})["text"]:
        until(lambda: app.flow.prompt, app)
        if "bài gắp" not in app.flow.prompt["text"]:
            say(app, "next")
    until(lambda: app.flow.state == state, app)
    if state.startswith("belt"):
        until(lambda: app.status["belt"]["run"], app)
    assert app.act("flow_damaged", {}), app.error
    asked(app, "Trả hàng: Người dùng báo hộp hỏng")
    assert not app.status["belt"]["run"] and not app.act("flow_damaged", {})
    app.board.take_box()
    say(app, "removed")
    assert finish(app, "returned")["reason"] == "Người dùng báo hộp hỏng."
    assert not any(m.startswith("RUN") for m in motions(app))


def test_damaged_button_is_refused_once_the_arm_moves(rig):
    app = rig()
    place(app)
    until(lambda: app.flow.state == "pick" and app.status["busy"], app)
    assert not app.act("flow_damaged", {}) and "Không còn báo" in app.error
    finish(app, "ok")


# ---------- dừng và hỏi ----------
def test_belt_timeout_asks_then_continues(rig):
    app = rig(config={"belt_limit_s": 3})
    begin(app)
    asked(app, "Đã cân")
    app.board.take_box()
    say(app, "placed")
    asked(app, "quá 3 giây mà IR 1 chưa thấy kiện")
    app.board.put_box(100)
    app.board.move_to_belt()
    say(app, "retry")
    finish(app, "ok")


def test_box_still_on_the_scale_is_noticed(rig):
    app = rig()
    begin(app)
    asked(app, "Đã cân")
    say(app, "placed")
    asked(app, "Cân vẫn thấy kiện")
    assert motions(app) == []


def test_ir1_that_misses_the_box_is_named(rig):
    app = rig()
    app.board.stuck[0] = False
    place(app)
    asked(app, "IR 1 không thấy kiện nhưng IR 2 lại thấy")
    say(app, "end")
    assert "IR 1" in finish(app, "stopped")["reason"]


def test_object_at_ir2_blocks_the_second_run(rig):
    app = rig()
    app.scanner.blind = True
    place(app)
    until(lambda: app.flow.state == "qr", app)
    app.board.stuck[1] = True
    app.scanner.blind = False
    asked(app, "Lấy vật ở IR 2 ra")
    app.board.stuck[1] = None
    say(app, "retry")
    finish(app, "ok")


@pytest.mark.parametrize("why, text", [("STALL", "bị kẹt"), ("SILENT", "không nhận được tín hiệu")])
def test_belt_that_stops_itself_is_explained(rig, why, text):
    app = rig()
    place(app)
    until(lambda: app.status["belt"]["run"], app)
    with app.board.lock:
        app.board._stop_belt(why)
    asked(app, text)
    say(app, "retry")
    finish(app, "ok")


def test_unread_qr_can_be_typed(rig):
    app = rig(config={"qr_limit_s": 3})
    app.scanner.blind = True
    place(app)
    asked(app, "Chưa đọc được QR")
    say(app, "code", "sai mã")
    asked(app, "Mã không đúng dạng")
    say(app, "retry")
    asked(app, "Mã không đúng dạng")  # thử lại không biến mã gõ sai thành nhãn mới
    say(app, "code", "P001|HN")
    finish(app, "ok")


def test_qr_camera_error_is_shown(rig):
    app = rig()
    app.scanner.camera_error = "Không tìm thấy camera quét QR"
    place(app)
    asked(app, "Không tìm thấy camera quét QR")
    app.scanner.camera_error = ""
    say(app, "retry")
    finish(app, "ok")


def test_label_without_a_weight_is_asked_once_and_remembered(rig):
    app = rig()
    app.scanner.label = "P002|HN"
    place(app)
    assert "weight" in asked(app, "Chưa có khối lượng đúng")["choices"]
    assert not app.act("flow_answer", {"id": app.flow.prompt["id"], "choice": "weight", "value": 0})
    say(app, "weight", 100)
    assert finish(app, "ok")["expected_g"] == 100
    assert app.scanner.expected(app.scanner.lookup("P002|HN")) == (100, "")


BOX = [640, 360, 200, 200, 0.9]


@pytest.mark.parametrize("extra, text", [
    (lambda b: [], "Không thấy kiện"), (lambda b: b and [BOX, [100, 100, 90, 90, 0.4]], "Thấy 2 kiện"), (lambda b: b and [[640, 360, 250, 200, 0.9]], "Chưa chắc kiện vuông"),
    (lambda b: b and [[384, 360, 200, 200, 0.9]], "chỉ 50%"), (lambda b: b and [[*BOX[:4], 0.3]], "YOLO chưa chắc")])
def test_unsure_camera_stops_and_check_again_continues(rig, extra, text):
    app = rig(config={"look_limit_s": 2})
    app.eye.extra = extra
    place(app)
    assert "retry" in asked(app, text)["choices"]
    assert not any(m.startswith("RUN") for m in motions(app))
    app.eye.extra = lambda boxes: boxes
    say(app, "retry")
    finish(app, "ok")


def test_frames_that_disagree_never_start_the_arm(rig):
    app = rig(config={"look_limit_s": 2})
    app.eye.extra = lambda b: b and [[640, 360, 200, 200 if app.eye.number % 4 else 300, 0.9]]
    place(app)
    asked(app, "")
    assert app.flow.state == "look" and not any(m.startswith("RUN") for m in motions(app))


def test_yolo_camera_error_is_shown(rig):
    app = rig()
    app.eye.broken = "Không tìm thấy camera YOLO"
    place(app)
    asked(app, "Không tìm thấy camera YOLO")
    app.eye.broken = ""
    say(app, "retry")
    finish(app, "ok")


@pytest.mark.parametrize("change, text", [
    ({"pick": {"Zone 1": {"doc": "gắp doc"}}}, "Chưa gán bài gắp cho hộp vuông ở Zone 1"),
    ({"drop": {"vuong": {"B": "thả B"}}}, "Chưa gán bài thả cho hộp vuông, Bãi A"),
    ({"drop": {"vuong": {"A": "gắp vuong", "B": "thả B"}}}, "Bài thả gắp vuong: Không có bước mở kẹp"),
    ({"pick": {"Zone 1": {"vuong": "thả A", "doc": "gắp doc"}}}, "Bài gắp thả A: Không có bước đóng kẹp")])
def test_missing_or_refused_sequence_stops_before_the_arm_moves(rig, change, text):
    app = rig(config={"look_limit_s": 2, **change})
    place(app)
    asked(app, text)
    assert not any(m.startswith("RUN") for m in motions(app))


def test_missed_pick_stops_with_the_arm_holding(rig):
    app = rig(config={"look_limit_s": 2})
    place(app, slip=True)
    asked(app, "gắp trượt")
    before = motions(app)
    say(app, "retry")
    asked(app, "gắp trượt")
    assert motions(app) == before and all(app.status["j"]) and sum(m.startswith("RUN") for m in before) == 1
    say(app, "end")
    finish(app, "stopped")
    assert not app.board.dropped


def test_ir2_also_reveals_a_missed_pick(rig):
    app = rig(config={"look_limit_s": 2})
    app.eye.extra = lambda b: b if app.flow.state == "look" else []
    place(app, slip=True)
    asked(app, "IR 2 vẫn thấy vật")


# ---------- DỪNG, CẮT XUNG, mất kết nối ----------
@pytest.mark.parametrize("button", ["stop", "off"])
@pytest.mark.parametrize("state", ["weigh", "place", "belt1", "qr", "belt2", "look", "pick", "check", "drop", "home", "return"])
def test_stop_and_cut_win_in_every_state(rig, state, button):
    app = rig(config={"look_limit_s": 20})
    if state == "weigh":
        assert app.act("flow_start", {})
    elif state == "place":
        begin(app)
        asked(app, "Đã cân")
    else:
        app.scanner.blind = state == "qr"
        if state in ("look", "check"):
            app.eye.extra = lambda b: b if app.flow.state != state else ([] if state == "look" else [BOX])
        place(app, grams=150 if state == "return" else 100)
    moving = state in ("pick", "drop", "home")
    until(lambda: app.flow.state == state and (not moving or app.status["busy"]) and (not state.startswith("belt") or app.status["belt"]["run"]), app)
    assert app.act(button, {}), app.error
    after = motions(app)
    row = finish(app, "stopped")
    assert "DỪNG" in row["reason"]
    time.sleep(0.3)
    assert motions(app) == after and not app.status["busy"] and not app.status["belt"]["run"]
    assert app.status["on"] == (button == "stop")


def test_pulled_cable_and_board_reset_end_the_run(rig):
    app = rig()
    place(app)
    until(lambda: app.flow.state == "belt1", app)
    app.board.unplugged = True
    assert "Kiểm tra cáp" in finish_lost(app)["reason"] or "kết nối" in app.flow.results[-1]["reason"]


def finish_lost(app):
    until(lambda: not app.flow.running, app)
    assert app.flow.results[-1]["result"] == "stopped"
    return app.flow.results[-1]


def test_board_reset_during_the_pick_ends_the_run(rig):
    app = rig()
    place(app)
    until(lambda: app.flow.state == "pick" and app.status["busy"], app)
    with app.board.lock:
        app.board.reboot()
    assert "khởi động lại" in finish_lost(app)["reason"]
    assert app.status["on"] == 0 and sum(m.startswith("RUN") for m in motions(app)) == 1


def test_arm_interrupted_mid_sequence_does_not_resume(rig):
    app = rig()
    place(app)
    until(lambda: app.flow.state == "pick" and app.status["busy"], app)
    with app.board.lock:
        app.board._halt()
    assert "giữa chừng" in finish_lost(app)["reason"]
    assert sum(m.startswith("RUN") for m in motions(app)) == 1


def test_other_buttons_are_refused_while_running(rig):
    app = rig()
    begin(app)
    asked(app, "Đã cân")
    for name, body in (("servo", {"joint": 0, "angle": 90}), ("home", {}), ("belt", {"op": "START"}), ("seq_delete", {"name": "thả A"}), ("flow_config", {"config": {}}),
                       ("disconnect", {}), ("flow_start", {})):
        assert not app.act(name, body) and "Luồng tự động đang chạy" in app.error
    assert not app.second.act("power", {}) and "Luồng tự động đang chạy" in app.second.error
    assert motions(app) == [] and app.act("clear", {}) and app.flow.running


# ---------- không cho bắt đầu ----------
def refused(app, text):
    assert not app.act("flow_start", {}) and text in app.error, app.error
    assert motions(app) == [] and not app.flow.running


def test_start_lists_everything_missing_and_moves_nothing(rig):
    app = rig()
    app.board.stuck = [True, True]
    app.board.had_zero, app.board.zero_at = 0, None
    app.board.angles[0] = 50.0
    refused(app, "IR 1 đang thấy vật")
    for text in ("IR 2 đang thấy vật", "Cân chưa được đặt về 0", "tư thế nghỉ"):
        assert text in app.error


def test_arm_2_must_be_off(rig):
    app = rig("GIA-HAI-TAY")
    with app.board.lock:
        app.board.other.on = True
    refused(app, "Tay 2 đang bật")
    with app.board.lock:
        app.board.other.on = False
    refused(app, "Chưa xác nhận tay 2")
    assert app.act("safe", {"which": 2, "sure": True}), app.error
    place(app)
    finish(app, "ok")
    assert app.second.status["on"] == 0 and not any("A2:ENABLE" in c for c in app.board.received)


def test_no_usable_sequence_pair(rig):
    app = rig(config={"pick": {"Zone 1": {"vuong": "gắp vuong"}}, "drop": {"doc": {"A": "thả A"}}})
    refused(app, "Chưa có cặp bài")


def test_joint_limits_of_the_board_are_used_and_sequences_are_not_changed(rig, tmp_path):
    app = rig()
    before = (tmp_path / "bai.json").read_bytes()
    app.cal["max"][1] = 124
    bad = {a["name"]: a["why"] for a in app.flow.assigned() if a["why"]}
    assert set(bad) == {"gắp vuong", "thả A", "thả B", "thả C"} and "Vai vượt giới hạn 0-124: bước 2 là 125°" in bad["gắp vuong"][0]
    refused(app, "Chưa có cặp bài")
    assert (tmp_path / "bai.json").read_bytes() == before


def test_real_mode_is_locked_until_confirmed_and_locks_again_after_reconnect(rig, monkeypatch):
    monkeypatch.setattr(hmi2_flow.Flow, "simulated", False)
    app = rig()
    refused(app, "Chế độ thật đang khóa")
    assert not app.act("flow_unlock", {"sure": True}) and "run_that.bat" in app.error
    app = rig(allow_real=True)
    refused(app, "Chế độ thật đang khóa")
    assert not app.act("flow_unlock", {}) and app.flow.locked
    assert app.act("flow_unlock", {"sure": True}) and not app.flow.locked
    place(app)
    assert finish(app, "ok")["mode"] == "that"
    assert app.act("disconnect", {}) and app.act("start", {}) and app.flow.locked


def test_only_the_fake_board_counts_as_simulation(rig):
    app = rig()
    assert app.flow.simulated and not app.flow.locked
    app.fw = "2.7.1"
    assert not app.flow.simulated and app.flow.locked


def test_old_firmware_is_refused(rig):
    app = rig()
    status = {k: v for k, v in app.status.items() if not k.startswith("ir")}
    app.closed.set()
    time.sleep(0.3)
    app.status = status
    assert "Cần bản 2.7" in app.flow.missing()[0]


# ---------- cài đặt ----------
def test_sensor_settings_are_sent_again_after_a_board_reset(rig):
    app = rig()
    app.board.stuck = [False, False]
    assert app.act("flow_config", {"config": {"ir_high": [1, 0], "ir_ms": 120}}), app.error
    until(lambda: app.board.ir_high == [1, 0] and app.board.ir_ms == 120)
    with app.board.lock:
        app.board.reboot()
    until(lambda: app.board.ir_high == [1, 0] and app.board.ir_ms == 120)


SQUARE = [[0.1, 0.1], [0.2, 0.1], [0.2, 0.9], [0.1, 0.9]]


@pytest.mark.parametrize("change, text", [
    ({"min_share": 50}, "min_share"), ({"min_share": 60.5}, "min_share"), ({"frames": True}, "frames"), ({"square_max": 1.4}, "nhỏ hơn"), ({"belt_limit_s": 61}, "belt_limit_s"),
    ({"areas": {"A": [70, 170], "B": [170, 230], "C": [270, 330]}}, "chồng nhau"), ({"areas": {"A": [70, 130]}}, "đủ Bãi"), ({"areas": {"A": [130, 70], "B": [170, 230], "C": [270, 330]}}, "Bãi A"),
    ({"zones": [sim.ZONE, {"name": "Z2", "points": [[0.6, 0.1], [0.9, 0.1], [0.9, 0.9], [0.6, 0.9]]}]}, "chồng lên nhau"),
    ({"zones": [sim.ZONE, {"name": "Zone 1", "points": SQUARE}]}, "tên riêng"), ({"zones": [{"name": "Z", "points": SQUARE[:3]}]}, "bốn góc"),
    ({"zones": [{"name": "Z", "points": [SQUARE[0], SQUARE[2], SQUARE[1], SQUARE[3]]}]}, "bốn góc"), ({"zones": []}, "Bảng gán bài"), ({"zones": ["x"]}, "không hợp lệ"),
    ({"pick": {"Zone 1": {"tròn": "x"}}}, "Bảng gán bài"), ({"ir_high": [0, 2]}, "cảm biến"), ({"lạ": 1}, "không hợp lệ"), ({"return": "ném"}, "không hợp lệ"), ({"only_shape": "tròn"}, "không hợp lệ")])
def test_bad_settings_are_refused_and_not_saved(rig, tmp_path, change, text):
    app = rig()
    before = (tmp_path / "luong.json").read_bytes()
    assert not app.act("flow_config", {"config": change}) and text in app.error, app.error
    assert (tmp_path / "luong.json").read_bytes() == before


def test_settings_survive_a_restart_and_a_broken_file_is_kept(rig, tmp_path):
    app = rig()
    second = {"name": "Zone 2", "points": SQUARE}
    assert app.act("flow_config", {"config": {"zones": [sim.ZONE, second], "tolerance_g": 15}}), app.error
    again = hmi2_flow.Flow(app, tmp_path, hmi2.Refused, hmi2.Cancelled)
    assert again.config["zones"][1] == second and again.config["tolerance_g"] == 15
    (tmp_path / "luong.json").write_text("{hỏng", encoding="utf-8")
    broken = hmi2_flow.Flow(app, tmp_path, hmi2.Refused, hmi2.Cancelled)
    assert "bị hỏng" in broken.missing()[0]
    with pytest.raises(hmi2.Refused):
        broken.do_config({"config": {}}, 0)
    assert (tmp_path / "luong.json").read_text(encoding="utf-8") == "{hỏng"


# ---------- bo mạch là arm_logic.h thật ----------
def test_whole_flow_against_the_real_firmware_logic(board, tmp_path, monkeypatch):
    """Đổi cảm biến và cân bằng tay theo bước của luồng; mọi quyết định dừng băng và khóa chéo là của arm_logic.h."""
    monkeypatch.setattr(hmi2, "JOINT_GAP_S", 0)
    sim.write_files(tmp_path)
    settings = tmp_path / "config.yaml"
    settings.write_text('origin_to_zone: {HN: A}\ninspection: {api_base_url: "http://127.0.0.1:9/api/v1", qr_hostname: kiloarm.qd.je}\n', encoding="utf-8")
    port = SimSerial(board)

    class Belt:  # đủ cho StubScanner và StubEye
        ir, boxes = [0, 0], []
        view = lambda self, shape: self.boxes
    belt = Belt()
    scanner = StubScanner(belt, settings, tmp_path / "nhan.json")
    scanner.set_weight("P001|HN", 100)
    app = hmi2.Hmi(tmp_path, lambda _: port, lambda: [{"device": "COM9", "description": "", "arm": True}], scanner=scanner, eye=StubEye(belt), allow_real=True)

    def world(*commands):
        with port.lock:
            for command in commands:
                board.do(command)
    try:
        assert app.act("start", {}), app.error
        for joint, home in enumerate(sim.CAL_HOME):
            low, high = (0, 180) if joint < 5 else (70, 105)
            app.call(f"SETCAL:{joint}:{low}:{high}:{home}:1000:2000:0:1")
        app._read_cal()
        assert app.act("power", {}), app.error
        time.sleep(1.2)
        assert app.act("scale_zero", {}), app.error
        time.sleep(1.5)
        world(f"raw {1000 + round(100 * 99.713)}")
        assert not app.act("flow_start", {}) and "Chế độ thật đang khóa" in app.error
        assert app.act("flow_unlock", {"sure": True}) and app.act("flow_start", {}), app.error
        asked(app, "Đã cân 100 g", 15)
        world("raw 1000")
        say(app, "placed")
        until(lambda: app.flow.state == "belt1" and app.status["belt"]["duty"] > 0, app)
        assert not app.act("home", {}) and app.main.call("STATUS")
        with pytest.raises(hmi2.Refused) as refused_by_board:
            app.call("HOME")  # bỏ qua khóa của máy chủ: bo mạch vẫn phải từ chối
        assert refused_by_board.value.code == "BELT_ON"
        belt.ir = [1, 0]
        world("ir1 0")
        until(lambda: app.flow.state == "belt2" and app.status["belt"]["duty"] > 0, app)
        world("ir1 1", "t 300", "ir2 0")
        belt.boxes = [[640, 360, 200, 200]]
        until(lambda: app.flow.state == "pick" and app.status["busy"], app)
        with pytest.raises(hmi2.Refused) as refused_by_board:
            app.call("BELT:START")
        assert refused_by_board.value.code == "BUSY"
        until(lambda: app.status["a"][5] == 100, app, 20)
        belt.boxes, belt.ir = [], [0, 0]
        world("ir2 1")
        until(lambda: not app.flow.running or app.flow.prompt, app, 40)
        row = finish(app, "ok")
        assert (row["area"], row["mode"], row["weight_g"]) == ("A", "that", 100) and app.status["a"] == sim.CAL_HOME
    finally:
        app.close()


# ---------- cả hai tiến trình camera thật, hình giả ----------
def test_whole_flow_through_both_camera_processes(rig, tmp_path):
    app = rig()
    world = sim.World(app.board, tmp_path / "world.json")
    fake = [sys.executable, str(HERE / "hmi2_fake_camera.py"), "--theo", str(tmp_path / "world.json")]
    app.flow.scanner = scan.Scanner(fake, app.scanner.config, tmp_path / "nhan.json")
    app.flow.eye = hmi2_eye.Eye([sys.executable, str(HERE / "hmi2_fake_yolo.py"), str(tmp_path / "world.json")])
    try:
        place(app)
        until(lambda: not app.flow.running or app.flow.prompt, app, 60)
        row = finish(app, "ok")
        assert row["code"] == "P001|HN" and row["share"] == 100 and app.board.dropped
    finally:
        world.close()
        app.flow.scanner.stop()
        app.flow.eye.stop()


def test_yolo_camera_is_released_while_reading_the_qr(rig):
    app = rig()
    seen, real = [], app.scanner.picture
    app.scanner.picture = lambda: (seen.append((app.eye.process, app.eye.hold)), app.eye.start(), real())[-1]
    place(app)
    finish(app, "ok")
    assert seen and set(seen) == {(None, True)} and not app.eye.hold


def test_a_detection_away_from_the_pick_spot_does_not_stop_the_run(rig):
    app = rig(config={"look_limit_s": 2})
    app.eye.extra = lambda boxes: boxes or [[640, 60, 90, 120, 0.9]]  # tay kẹp bị nhận nhầm là kiện ở mép trên hình
    place(app)
    finish(app, "ok")
