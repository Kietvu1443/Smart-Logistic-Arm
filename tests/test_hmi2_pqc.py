"""HMI 2.0: giao diện /pqc, tự dừng khi mất trang điều khiển, câu hỏi có số, và kết quả đã lưu."""
import json
import shutil
import subprocess
import threading
import time
from http.client import HTTPConnection

import pytest

from tests.test_hmi2_flow import END, asked, begin, finish, place, rig, say, until  # noqa: F401 (fixture)
from tests.test_hmi2_server import bench, connect, do, hmi, quick, refuse, wait  # noqa: F401 (fixture)
from tests.test_hmi2_two_arms import both, confirm  # noqa: F401 (fixture)

import server as hmi2

LEASE = 0.6


class Page:
    """Một trang đang mở: hỏi trạng thái đều như nhip.js. close() là đóng trình duyệt."""

    def __init__(self, app, lease=LEASE):
        self.web = hmi2.make_server(app, 0, lease=lease)
        self.port = self.web.server_address[1]
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.open()

    def open(self):
        self.gone = threading.Event()
        threading.Thread(target=self._beat, args=(self.gone,), daemon=True).start()

    def _beat(self, gone):
        while not gone.is_set():
            self.get("/api/state")
            gone.wait(0.1)

    def close(self):
        self.gone.set()

    def get(self, path, **headers):
        link = HTTPConnection("127.0.0.1", self.port, timeout=5)
        link.request("GET", path, headers=headers)
        reply = link.getresponse()
        return reply.status, reply.read()


@pytest.fixture
def page():
    pages = []

    def make(app, **kwargs):
        pages.append(Page(app, **kwargs))
        return pages[-1]
    yield make
    for each in pages:
        each.close()
        each.web.shutdown()
        each.web.server_close()


def stops(board):
    return sum(line.endswith(" STOP") for line in board.received)


# ---------- file ----------
def test_only_interface_files_are_served_and_the_current_page_stays(hmi, page):
    web = page(hmi, lease=None)
    assert web.get("/")[1] == (hmi2.HERE / "index.html").read_bytes()
    assert web.get("/pqc")[0] == 302
    for path in ("/pqc/", "/pqc/index.html", "/pqc/assets/ui/nexa.css", "/nhip.js"):
        assert web.get(path)[0] == 200, path
    for path in ("/pqc/../server.py", "/pqc/%2e%2e/server.py", "/pqc/assets", "/server.py", "/pqc/assets/fonts/LICENSE.txt"):
        assert web.get(path)[0] == 404, path
    assert web.get("/pqc/", Host="evil.example")[0] == 403
    assert web.get("/api/results", Origin="http://evil.example")[0] == 403


def test_one_connection_serves_many_requests(hmi, page):
    """Mỗi yêu cầu một kết nối mới thì Windows hết chỗ, file không tải được và trang trắng."""
    web = page(hmi, lease=None)
    link = HTTPConnection("127.0.0.1", web.port, timeout=5)
    link.connect()
    socket = link.sock
    for path, code in (("/pqc/", 200), ("/api/state", 200), ("/api/frame.jpg", 204), ("/khong-co", 404), ("/pqc", 302), ("/api/state", 200)):
        link.request("GET", path)
        reply = link.getresponse()
        reply.read()
        assert reply.status == code and link.sock is socket, path
    link.request("POST", "/api/stop", b"", {"Content-Type": "application/json", "Content-Length": "sai"})
    reply = link.getresponse()
    assert reply.status == 400 and reply.will_close  # nội dung chưa đọc không được hiểu là yêu cầu kế tiếp


def test_the_new_page_never_opens_the_yolo_camera(hmi, page, monkeypatch):
    web, opened = page(hmi, lease=None), []
    monkeypatch.setattr(hmi.eye, "start", lambda: opened.append(1))
    assert web.get("/api/yolo.jpg?xem?1")[0] == 204 and not opened
    assert web.get("/api/yolo.jpg?1")[0] == 204 and opened


def test_a_real_program_offers_no_virtual_parcels(hmi):
    flow = hmi.flow.snapshot()
    assert flow["sim"] is False and flow["sim_boxes"] == []
    assert not hmi.act("flow_sim", {"op": "put", "grams": 31, "shape": "ngang"})


# ---------- mất trang điều khiển ----------
@pytest.mark.parametrize("which", [1, 2])
def test_closing_the_page_stops_a_moving_arm_without_cutting(both, page, which):
    arm = both if which == 1 else both.second
    web = page(both)
    do(arm, "prefs", speed=25, pause=0)
    do(arm, "servo", joint=0, angle=20)
    web.close()
    wait(lambda: not arm.status["busy"], LEASE + 1)
    assert arm.status["a"][0] > 20 and all(both.status["j"]) and all(both.second.status["j"])
    assert "trên băng hoặc trong kẹp" in both.snapshot()["alone"] and both.second.snapshot()["alone"]
    held = arm.status["a"]
    web.open()
    time.sleep(0.5)
    assert arm.status["a"] == held and stops(both.board) == 1  # mở lại trang thì không tự chạy tiếp
    do(both, "clear")
    assert both.snapshot()["alone"]  # đóng một lỗi khác không làm mất lời nhắc
    do(both, "clear", alone=True)
    assert both.snapshot()["alone"] == ""


def test_closing_the_page_stops_the_belt_once_per_loss(both, page):
    web = page(both)
    for count in (1, 2):
        do(both, "belt", op="START")
        web.close()
        wait(lambda: not both.status["belt"]["run"], LEASE + 1)
        time.sleep(LEASE * 2)
        assert stops(both.board) == count and both.status["on"]
        web.open()
        time.sleep(0.3)


def test_an_open_page_never_stops_and_neither_does_a_slow_command(both, page, monkeypatch):
    page(both)
    do(both, "belt", op="START")
    time.sleep(LEASE * 3)
    assert both.status["belt"]["run"] == 1
    do(both, "stop")
    time.sleep(0.9)
    do(both, "prefs", speed=25, pause=0)
    began = time.monotonic()
    do(both, "seq_import", name="x", steps=[[20, *both.cal["home"][1:]]])
    do(both, "seq_run", name="x")
    with both.cmd_lock:  # một lệnh giữ khóa lâu hơn hẳn thời hạn
        while both.status["busy"]:
            time.sleep(0.02)
    assert time.monotonic() - began > LEASE * 2
    assert both.status["a"][0] == 20 and stops(both.board) == 1 and not both.alone


def test_the_page_counts_as_present_when_the_request_arrives(hmi, page):
    """Trả lời chậm vì chờ khóa thì vẫn tính trang đang mở."""
    web = page(hmi, lease=None)
    web.close()
    time.sleep(0.3)
    hmi.seen_at = 0
    with hmi.lock:
        threading.Thread(target=web.get, args=("/api/state",), daemon=True).start()
        wait(lambda: hmi.seen_at > 0, 1)


def test_closing_the_page_cancels_a_power_on_in_progress(hmi, bench, page, monkeypatch):
    connect(hmi)
    web = page(hmi, lease=0.3)
    monkeypatch.setattr(hmi2, "JOINT_GAP_S", 0.4)
    result = []
    job = threading.Thread(target=lambda: result.append(hmi.act("power", {})))
    job.start()
    wait(lambda: hmi.status["j"][0])
    web.close()
    job.join(4)
    assert result == [False] and hmi.status["j"][5] == 0


def test_nothing_is_sent_while_firmware_is_being_flashed(hmi, bench, page, monkeypatch):
    connect(hmi)
    do(hmi, "belt", op="START")
    board = bench.boards["GIA-TOT"]
    page(hmi).close()
    hmi.flash = {**hmi.flash, "running": True}  # kể cả khi còn đường truyền
    time.sleep(LEASE * 3)
    assert stops(board) == 0 and hmi.alone == ""
    hmi.flash = {**hmi.flash, "running": False}
    wait(lambda: stops(board) == 1, LEASE + 1)


def test_a_real_flash_job_is_left_alone_with_no_page_open(hmi, bench, page):
    connect(hmi)
    page(hmi).close()
    do(hmi, "flash", vplus_off=True)
    wait(lambda: not hmi.flash["running"], 10)
    assert hmi.flash["result"] == "ok" and stops(bench.boards["GIA-TOT"]) == 0 and hmi.alone == ""


@pytest.mark.parametrize("state", ["belt1", "belt2", "pick", "drop", "weigh"])
def test_closing_the_page_ends_the_run_and_says_why(rig, page, state):
    app = rig()
    web = page(app, lease=0.3)
    if state == "weigh":
        begin(app)
        asked(app, "Đã cân")  # đang chờ người: không có gì chạy, nhưng cũng không được tự chạy tiếp
    else:
        place(app)
        until(lambda: app.flow.state == state, app)
    web.close()
    until(lambda: not app.flow.running, app)
    time.sleep(0.4)  # số trên máy chủ cập nhật 4 lần mỗi giây
    row = finish(app, "stopped")
    assert "Không còn trang điều khiển" in row["reason"] and "trong kẹp" in app.snapshot()["alone"]
    assert not app.status["busy"] and all(app.status["j"])
    count = len([c for c in app.board.received if "RUN" in c or "BELT:TO" in c or "HOME" in c])
    web.open()
    time.sleep(0.4)
    assert count == len([c for c in app.board.received if "RUN" in c or "BELT:TO" in c or "HOME" in c])
    app.board.take_box()


def test_the_stop_button_is_still_recorded_as_the_user(rig, page):
    app = rig()
    page(app)
    place(app)
    app.act("stop", {})
    assert "Người dùng bấm DỪNG" in finish(app, "stopped")["reason"] and app.alone == ""


# ---------- hình 3D ----------
CONTROL = hmi2.UI / "assets" / "control"
PICK = [[104, 41, 37, 180, 94, 0], [104, 68, 37, 148, 94, 0], [104, 68, 37, 148, 94, 50], [104, 41, 37, 180, 94, 50], [43, 41, 0, 125, 94, 50]]
DROP = [[43, 41, 0, 125, 94, 50], [43, 100, 0, 98, 94, 50], [43, 100, 0, 98, 94, 0], [43, 41, 0, 125, 94, 0]]
HOME = [103, 41, 81, 54, 94, 0]
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="cần Node.js")


def node(*args):
    run = subprocess.run(["node", *args], capture_output=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@needs_node
def test_drawn_arm_never_passes_through_itself():
    """Home, mọi bước gắp và thả, và quãng đường giữa hai bước liền nhau."""
    poses, path = [], [HOME, *PICK, *DROP, HOME]
    for n, (a, b) in enumerate(zip(path, path[1:])):
        poses += [[f"{n}+{t}/8", [x + (y - x) * t / 8 for x, y in zip(a, b)]] for t in range(8)]
    found = node("tests/pqc_arm_check.mjs", json.dumps(poses))
    assert len(found) == len(poses) and {k: v for k, v in found.items() if v} == {}


FOLLOW = """
const { followBox, toModel } = await import(process.argv[1]);
const out = {};
for (const [name, rows] of Object.entries(JSON.parse(process.argv[2]))) {
  let box = null; out[name] = rows.map(([a, ir, run, flow, on = 1]) => { box = followBox(box, { a, ir, belt: { run }, j: Array(6).fill(on) }, flow); return box && box.at; });
}
console.log(JSON.stringify(out));
"""


@needs_node
def test_drawn_box_follows_only_what_the_board_reports():
    on, off, none = [0, 1], [0, 0], None
    ride = [[HOME, [1, 0], 0, none], [HOME, off, 1, none], [HOME, on, 0, none], [PICK[1], on, 0, none], [PICK[2], on, 0, none]]
    seen = node("--input-type=module", "-e", FOLLOW, (CONTROL / "arm3d.js").as_uri(), json.dumps({
        "đạt": ride + [[PICK[3], off, 0, none], [PICK[4], off, 0, none], [DROP[1], off, 0, none], [DROP[2], off, 0, none], [HOME, off, 0, none]],
        "gắp trượt, rồi người lấy hộp ra": ride + [[PICK[3], on, 0, none], [PICK[4], on, 0, none], [PICK[4], off, 0, none]],
        "cắt xung khi đang giữ": ride + [[PICK[3], off, 0, none], [PICK[3], off, 0, none, 0]],
        "lấy hộp khỏi băng": ride[:3] + [[HOME, off, 0, none]],
        "mất một lần hỏi": ride[:4] + [[PICK[3], off, 0, none]],
        "IR 2 hụt nhưng camera còn thấy": ride + [[PICK[3], off, 0, none], [PICK[4], off, 0, {"running": True, "state": "check", "prompt": {"id": 1}}], [PICK[4], off, 0, {"running": True, "state": "check", "prompt": None}]],
        "phần mềm cũ không có IR": [[HOME, none, 0, none]],
    }))
    start = ["ir1", "belt", "ir2", "ir2", "ir2"]
    assert seen == {"đạt": start + ["held", "held", "held", "out", "out"], "gắp trượt, rồi người lấy hộp ra": start + ["ir2", "ir2", None],
                    "cắt xung khi đang giữ": start + ["held", None], "lấy hộp khỏi băng": ["ir1", "belt", "ir2", None],
                    "mất một lần hỏi": start[:4] + ["held"], "IR 2 hụt nhưng camera còn thấy": start + ["held", "ir2", None], "phần mềm cũ không có IR": [None]}


STEPS = """
const { stageOfRow, passed, failWord, STAGES } = await import(process.argv[1]);
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(r => { const now = stageOfRow(r); return [STAGES[now].name, STAGES.filter((s, n) => passed(n, now, r)).map(s => s.name), failWord(r)]; })));
"""


@needs_node
def test_a_weight_mismatch_fails_the_weighing_stage():
    rows = [{"fail_at": "decide", "at": "return", "weight_g": 45, "expected_g": 31, "tolerance_g": 8}, {"at": "place"}, {"at": "belt2"}, {"at": "check"}]
    got = node("--input-type=module", "-e", STEPS, (CONTROL / "stages.js").as_uri(), json.dumps(rows))
    assert got[0] == ["Cân hàng", ["Quét QR"], "Sai cân"]
    assert got[1][:2] == ["Băng chuyền", ["Cân hàng"]]
    assert got[2][:2] == ["Băng chuyền", ["Cân hàng", "Quét QR"]]
    assert got[3][:2] == ["Gắp hộp", ["Cân hàng", "Quét QR", "Băng chuyền", "Nhận diện hộp"]]


# ---------- hộp hỏi còn mở khi dừng ----------
HALT = """
const element = () => ({ dataset: {}, style: {}, hidden: false, append() {}, replaceChildren() {}, focus() {}, setAttribute() {}, addEventListener() {}, querySelector: () => null });
globalThis.document = { createElement: element, addEventListener() {}, activeElement: null };
const sent = [];
globalThis.fetch = url => { sent.push(url); return new Promise(() => {}); };
const { mountDialog, box, halt } = await import(process.argv[1]);
mountDialog(element(), []);
const out = [];
for (const action of ['stop', 'off']) {
  const reply = box('Đưa tay 1 về Home?', '', [['Đã kiểm tra, về Home', true], ['Chưa', null]]);
  halt(action)();
  out.push(await Promise.race([reply, new Promise(done => setTimeout(done, 300, 'còn mở'))]));
}
console.log(JSON.stringify({ sent, out }));
process.exit(0);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="cần Node.js")
def test_stop_and_cut_close_an_open_motion_question():
    """Bấm DỪNG hoặc CẮT XUNG rồi thì câu hỏi "cho tay máy chạy" cũ không còn bấm được."""
    folder = hmi2.UI / "assets" / "control"
    run = subprocess.run(["node", "--input-type=module", "-e", HALT, (folder / "dom.js").as_uri()], capture_output=True, encoding="utf-8", timeout=30)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == {"sent": ["/api/stop", "/api/off"], "out": [None, None]}
    main = (folder / "main.js").read_text(encoding="utf-8")
    assert "button('DỪNG', halt('stop')" in main and "button('CẮT XUNG', halt('off')" in main


# ---------- câu hỏi có số ----------
def test_late_repeated_and_unnumbered_answers_are_refused(rig):
    app = rig()
    begin(app)
    first = asked(app, "Đã cân")
    for wrong in ({}, {"id": None}, {"id": True}, {"id": first["id"] + 1}, {"id": str(first["id"])}):
        assert not app.act("flow_answer", {"choice": "placed", **wrong}) and "đã được trả lời" in app.error
    say(app, "placed")  # kiện vẫn trên cân nên máy hỏi lại, cùng các nút
    second = asked(app, "Cân vẫn thấy kiện")
    assert second["choices"] == first["choices"] and second["id"] != first["id"]
    assert not app.act("flow_answer", {"id": first["id"], "choice": "placed"})  # bấm muộn từ trang kia
    assert app.flow.prompt is second
    app.act("stop", {})
    finish(app, "stopped")


def test_an_answered_question_leaves_both_pages_at_once(rig, monkeypatch):
    app = rig()
    begin(app)
    prompt = asked(app, "Đã cân")
    with monkeypatch.context() as patch:
        gate = threading.Event()
        tick = app.flow._tick
        patch.setattr(app.flow, "_tick", lambda: (gate.wait(5), tick()))
        time.sleep(0.1)
        assert app.act("flow_answer", {"id": prompt["id"], "choice": "end"})
        assert app.flow.prompt is prompt and app.snapshot()["flow"]["prompt"] is None  # luồng chưa kịp đọc
        assert not app.act("flow_answer", {"id": prompt["id"], "choice": "reweigh"})
        gate.set()
        finish(app, "stopped")


# ---------- kết quả ----------
def test_results_keep_the_return_reason_even_when_stopped_during_the_return(rig):
    app = rig()
    place(app, grams=150)
    asked(app, "Trả hàng")
    assert app.snapshot()["flow"]["info"]["fail_at"] == "decide"
    app.act("stop", {})
    row = finish(app, "stopped")
    assert "lệch 50 g" in row["fail_reason"] and row["tolerance_g"] == 20
    answer = app.flow.history()
    assert answer["count"] == {"pass": 0, "fail": 1, "stopped": 0} and answer["rows"][0]["group"] == "fail"


def test_history_reads_old_lines_and_skips_damaged_ones(hmi, page):
    old = {"time": "2026-12-25 10:00:00", "mode": "gia", "reason": ""}
    lines = [json.dumps({**old, "result": "ok", "code": "A"}), '{"time": "2026', "[]", '{"result": "ok"}',
             json.dumps({**old, "result": "returned", "code": "B"}), json.dumps({**old, "result": "stopped", "code": "C"})]
    hmi.flow.log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    answer = json.loads(page(hmi, lease=None).get("/api/results")[1])
    assert [(r["code"], r["group"]) for r in answer["rows"]] == [("C", "stopped"), ("B", "fail"), ("A", "pass")]
    assert answer["count"] == {"pass": 1, "fail": 1, "stopped": 1} and len(hmi.flow._last_results()) == 3


def test_history_is_empty_without_a_file(hmi):
    assert hmi.flow.history() == {"rows": [], "count": {"pass": 0, "fail": 0, "stopped": 0}}


# ---------- đổi thứ tự bước ----------
def test_steps_can_be_reordered_without_motion(hmi, bench):
    connect(hmi)
    do(hmi, "seq_import", name="x", steps=[[i, 90, 90, 90, 90, 90] for i in range(4)])
    order = lambda: [step[0] for step in hmi.sequences[0]["steps"]]
    do(hmi, "step_move", name="x", index=0, to=2)
    assert order() == [1, 2, 0, 3]
    for wrong in ({"index": 9, "to": 0}, {"index": 0, "to": -1}, {"index": True, "to": 0}, {}):
        assert not hmi.act("step_move", {"name": "x", **wrong})
    assert order() == [1, 2, 0, 3]
