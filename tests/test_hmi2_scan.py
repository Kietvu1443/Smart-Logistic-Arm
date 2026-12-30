"""Quét QR và tra đơn của HMI 2.0, dùng tiến trình camera thật với hình vẽ sẵn."""
import http.client
import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hmi2"))
import scan
import server as hmi2

PKG = "PKG-0123456789AB"
FAKE = [sys.executable, str(Path(__file__).with_name("hmi2_fake_camera.py"))]


def wait(condition, timeout=12):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "hết thời gian chờ"
        time.sleep(0.02)


@pytest.fixture
def offline(tmp_path):
    """Cấu hình trỏ tới một cổng không có gì nghe."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return config(tmp_path, port)


def config(folder, port):
    path = folder / "config.yaml"
    path.write_text(f'origin_to_zone: {{HN: A, HCM: B}}\ninspection: {{api_base_url: "http://127.0.0.1:{port}/api/v1", '
                    f'qr_hostname: kiloarm.qd.je}}\n', encoding="utf-8")
    return path


@pytest.fixture
def camera(offline):
    made = []

    def make(*shows):
        made.append(scan.Scanner(FAKE + list(shows), offline, offline.with_name("nhan.json")))
        made[-1].start()
        return made[-1]
    yield make
    for scanner in made:
        scanner.stop()


def watch(scanner, condition):
    """Như trang web: vừa xin hình vừa chờ."""
    wait(lambda: scanner.picture() is None or condition())


def test_label_is_read_through_the_camera_process(camera):
    scanner = camera("P001|HN")
    watch(scanner, lambda: scanner.order)
    assert scanner.order["title"] == "Kiện P001" and scanner.order["rows"] == [["Nơi đến", "HN"]]  # Bãi do luồng chọn theo khối lượng
    assert scanner.frame.startswith(b"\xff\xd8")


def test_same_label_still_in_view_is_not_read_again(camera):
    scanner = camera("P001|HN", "P002|HCM")
    watch(scanner, lambda: scanner.order)
    scanner.act("scan_start", {})  # bấm "Quét mã khác" khi nhãn cũ còn trong khung hình
    assert scanner.order is None
    watch(scanner, lambda: scanner.order)
    assert scanner.order["title"] == "Kiện P002"


def test_next_box_never_reuses_the_old_code(camera):
    scanner = camera("P001|HN", "P002|HCM")
    watch(scanner, lambda: scanner.order)
    old, box = scanner.process, scanner.box
    assert scanner.act("scan_next_box", {})  # camera giả chạy lại từ đầu nên P001 hiện ra lần nữa
    assert scanner.order is None and scanner.box == box + 1
    assert old.poll() is not None and scanner.process is not old
    watch(scanner, lambda: scanner.seen == "repeat")
    assert scanner.order is None
    watch(scanner, lambda: scanner.order)
    assert scanner.order["title"] == "Kiện P002" and scanner.snapshot()["scan"]["box"] == box + 1


def test_unread_box_does_not_forget_the_last_code(camera):
    scanner = camera("P001|HN")
    watch(scanner, lambda: scanner.order)
    scanner.next_box()
    scanner.next_box()
    watch(scanner, lambda: scanner.seen == "repeat")
    assert scanner.order is None


def test_late_lookup_of_the_old_box_is_dropped(camera, monkeypatch):
    scanner = camera("dark")
    asked, go = threading.Event(), threading.Event()
    monkeypatch.setattr(scanner, "lookup", lambda code: asked.set() or go.wait(10) and {"title": code})
    late = threading.Thread(target=scanner.act, args=("order_lookup", {"code": "P001|HN"}))
    late.start()
    assert asked.wait(5)
    scanner.next_box()
    go.set()
    late.join()
    assert scanner.order is None


QR_CAMERA = r"\\?\USB#VID_1BCF&PID_0D1A&MI_00#6&1&0&0000#{65e8773d}\global"
OTHER_CAMERA = r"\\?\usb#vid_4a54&pid_5233&mi_00#6&2&0&0000#{65e8773d}\global"


@pytest.mark.parametrize("paths, index", [((OTHER_CAMERA, QR_CAMERA), 1), ((QR_CAMERA, OTHER_CAMERA), 0),
                                          ((OTHER_CAMERA, None), None), ((), None)])
def test_only_the_qr_camera_is_used(monkeypatch, paths, index):
    import camera_worker
    plug(monkeypatch, *paths)
    assert camera_worker.find_camera() == index


def plug(monkeypatch, *paths):
    from tools.unified_hmi import camera_registry
    monkeypatch.setattr(camera_registry, "enumerate_windows_video_devices", lambda: [
        {"backend": "dshow", "index": i, "name": "Web Camera", "device_path": path} for i, path in enumerate(paths)])


@pytest.mark.parametrize("broken", ["", "{", "[]", '{"qr_camera": 5}', '{"qr_camera": "Web Camera"}'])
def test_broken_camera_setting_opens_nothing(monkeypatch, tmp_path, broken):
    import camera_setting
    file = tmp_path / "camera.json"
    file.write_text(broken, encoding="utf-8")
    plug(monkeypatch, QR_CAMERA, OTHER_CAMERA)
    assert camera_setting.load(file) == "" and camera_setting.load(tmp_path / "khong-co.json") == ""
    assert camera_setting.plugged().get(camera_setting.load(file)) is None


def test_camera_is_changed_after_a_preview_that_reads_nothing(camera, monkeypatch, tmp_path):
    import camera_setting
    plug(monkeypatch, QR_CAMERA, OTHER_CAMERA)
    scanner = camera("P001|HN")
    scanner.setting = tmp_path / "camera.json"
    camera_setting.save("vid_1bcf&pid_0d1a", scanner.setting)
    watch(scanner, lambda: scanner.order)
    old = scanner.process
    for bad in ({}, {"camera": "vid_0000&pid_0000"}, {"camera": ["x"]}):
        assert not scanner.act("camera_preview", bad) and not scanner.act("camera_save", bad)
    assert scanner.act("camera_preview", {"camera": "vid_4a54&pid_5233"})
    assert old.poll() is not None and scanner.process.args[-2:] == ["--xem", "vid_4a54&pid_5233"]
    watch(scanner, lambda: scanner.seen == "valid")
    assert scanner.order is None and scanner.snapshot()["scan"]["camera"] == "vid_1bcf&pid_0d1a"
    preview = scanner.process
    assert scanner.act("camera_save", {"camera": "vid_4a54&pid_5233"})
    assert preview.poll() is not None and camera_setting.load(scanner.setting) == "vid_4a54&pid_5233"
    scanner.act("scan_start", {})
    assert "--xem" not in scanner.process.args and scanner.preview == ""
    watch(scanner, lambda: scanner.order)


def test_dark_picture_only_gives_a_hint(camera):
    dark = camera("dark")
    watch(dark, lambda: dark.seen == "dark")
    assert dark.order is None


PRINTED = "https://example.com/khac"


def test_printed_label_is_assigned_once(camera, offline):
    scanner = camera(PRINTED)
    watch(scanner, lambda: scanner.order)
    assert scanner.order["kind"] == "warn" and ["Nơi đến", "chưa gán nơi đến"] in scanner.order["rows"]
    assert "Vùng thả" not in dict(scanner.order["rows"])
    for body in ({"code": PRINTED, "place": "XX"}, {"code": "khác", "place": "HN"}, {"code": PRINTED, "place": ["HN"]}, {}):
        assert not scanner.act("order_assign", body)
    assert not scanner.labels.exists()
    assert scanner.act("order_assign", {"code": PRINTED, "place": "HCM"})
    again = scan.Scanner(config=offline, labels=scanner.labels)  # mở lại chương trình
    for order in (scanner.order, again.lookup(PRINTED, scanned=True), again.lookup(PRINTED)):
        assert order["kind"] == "ok" and dict(order["rows"])["Nơi đến"] == "HCM" and "Vùng thả" not in dict(order["rows"])


def test_place_without_a_zone_is_not_ok(offline):
    scanner = scan.Scanner(config=offline, labels=offline.with_name("nhan.json"))
    scanner.order = scanner.lookup(PRINTED, scanned=True)
    assert scanner.act("order_assign", {"code": PRINTED, "place": "DN"})  # cấu hình thử không có vùng cho DN
    assert scanner.order["kind"] == "warn" and "Vùng thả" not in dict(scanner.order["rows"])


@pytest.mark.parametrize("broken", ["{", "[]", '{"a": "XX"}', '{"a": []}'])
def test_broken_label_table_is_kept_and_assigns_nothing(offline, broken):
    labels = offline.with_name("nhan.json")
    labels.write_text(broken, encoding="utf-8")
    scanner = scan.Scanner(config=offline, labels=labels)
    scanner.order = scanner.lookup(PRINTED, scanned=True)
    assert not scanner.act("order_assign", {"code": PRINTED, "place": "HN"})
    assert scanner.order["kind"] == "warn" and scanner.order["note"] == scan.BROKEN
    assert labels.read_text(encoding="utf-8") == broken


def test_only_our_labels_skip_the_table(offline):
    scanner = scan.Scanner(config=offline, labels=offline.with_name("nhan.json"))
    assert "assign" not in scanner.lookup("P001|HN", scanned=True)
    assert "assign" not in scanner.lookup(PKG, scanned=True)
    assert scanner.lookup(PRINTED)["title"] == scan.BAD_CODE  # gõ tay


@pytest.mark.parametrize("mode, text", [("none", "VID_1BCF PID_0D1A"), ("busy", "Không mở được camera"), ("crash", "dừng đột ngột")])
def test_camera_problems_are_said_plainly(camera, mode, text):
    scanner = camera(mode)
    watch(scanner, lambda: scanner.error)
    assert text in scanner.error and not scanner.snapshot()["scan"]["on"]


def test_frozen_camera_is_killed(camera, monkeypatch):
    monkeypatch.setattr(scan, "FROZEN_S", 4)
    scanner = camera("freeze")
    process = scanner.process
    watch(scanner, lambda: scanner.error)
    assert "không phản hồi" in scanner.error
    wait(lambda: process.poll() is not None)


def test_camera_turns_off_when_nobody_watches(camera, monkeypatch):
    monkeypatch.setattr(scan, "UNWATCHED_S", 1)
    scanner = camera("P001|HN")
    process = scanner.process
    wait(lambda: process.poll() is not None)
    assert scanner.process is None and scanner.error == ""


def test_labels_work_without_the_database(offline):
    scanner = scan.Scanner(config=offline)
    assert scanner.lookup(" P001|HN ")["kind"] == "ok"
    unknown = scanner.lookup("P001|XX")
    assert unknown["kind"] == "warn" and "chưa được gán" in unknown["note"]
    for code in (PKG, PKG.lower(), f"https://kiloarm.qd.je/p/{PKG}"):
        order = scanner.lookup(code)
        assert (order["title"], order["code"], order["action"]) == (scan.OFFLINE, PKG, "retry")
    for code in ("", "P001", "P001|HN|x", f"https://khac.vn/p/{PKG}", "PKG-123"):
        assert scanner.lookup(code)["title"] == scan.BAD_CODE


def test_password_never_goes_to_a_plain_http_server_elsewhere(offline, monkeypatch):
    offline.write_text(offline.read_text(encoding="utf-8").replace("127.0.0.1", "10.0.0.5"), encoding="utf-8")
    monkeypatch.setattr(scan.requests, "post", lambda *a, **k: pytest.fail("đã gửi mật khẩu"))
    assert scan.Scanner(config=offline).login("a", "b", PKG)["title"] == scan.OFFLINE


def test_web_routes_do_not_touch_the_arm(offline, tmp_path):
    app = hmi2.Hmi(tmp_path, list_ports=lambda: [])
    scanner = scan.Scanner(FAKE + ["P001|HN"], offline)
    web = hmi2.make_server(app, 0, scanner)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    port = web.server_address[1]

    def request(method, path, body=None):
        link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        link.request(method, path, body, {"Content-Type": "application/json"})
        reply = link.getresponse()
        return reply.status, reply.read()
    try:
        assert request("GET", "/api/frame.jpg?1")[0] == 204
        with app.cmd_lock:  # tay máy đang bận một lệnh dài: quét vẫn phải chạy
            assert request("POST", "/api/scan_start", "{}")[0] == 200
            wait(lambda: request("GET", "/api/frame.jpg?1")[0] == 200)
            wait(lambda: request("GET", "/api/frame.jpg?1") and json.loads(request("GET", "/api/state")[1])["order"])
        assert json.loads(request("POST", "/api/order_lookup", '{"code": 5}')[1])["ok"] is False
        assert app.error == "" and app.link is None
    finally:
        web.shutdown()
        web.server_close()
        scanner.stop()
        app.close()


def test_expected_weight_comes_from_the_database_then_the_local_table(offline):
    scanner = scan.Scanner(FAKE, offline, offline.with_name("nhan.json"))
    order = scanner.lookup("P001|HN")
    assert scanner.expected(order) == (None, "")
    assert scanner.set_weight("P001|HN", 100) and scanner.expected(order) == (100, "")
    down = scanner.lookup(PKG)  # cơ sở dữ liệu tắt
    assert down["action"] == "retry" and scanner.expected(down) == (None, "")
    scanner.set_weight(PKG, 250.5)
    assert scanner.expected(down) == (250.5, "")
    found = {"kind": "ok", "action": "scan", "code": PKG, "title": "", "note": "", "expected_g": 99.0, "blocked": False}
    assert scanner.expected(found) == (99.0, "")
    assert scanner.expected({**found, "blocked": True, "note": "ngưng"}) == (None, "ngưng")
    assert scanner.expected(scan.problem("Không có đơn này", PKG)) == (None, "Không có đơn này")
    offline.with_name("khoi_luong.json").write_text("{hỏng", encoding="utf-8")
    assert "bị hỏng" in scanner.expected(order)[1] and not scanner.set_weight("P001|HN", 5)
    assert offline.with_name("khoi_luong.json").read_text(encoding="utf-8") == "{hỏng"
