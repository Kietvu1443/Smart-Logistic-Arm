"""Màn Tra đơn của HMI 2.0 nói chuyện với API và PostgreSQL thật."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "hmi2")]

CONFIG = {"origin_to_zone": {"HN": "A"}, "inspection": {}}
# config.py cần PyYAML, môi trường backend không có.
sys.modules.setdefault("config", SimpleNamespace(load_config=lambda _path: CONFIG))

import scan
from test_api import PASSWORD, seed, username
from test_dynamic_qr import HOST, catalog_parcel, loopback_api, mutate, qr_api  # noqa: F401


@pytest.fixture
def orders(qr_api, runtime):  # noqa: F811
    app, client, admin, *_ = qr_api
    with loopback_api(app) as url:
        CONFIG["inspection"] = {"api_base_url": url, "qr_hostname": HOST}
        yield scan.Scanner(), client, admin, username(runtime, seed(runtime, "OPERATOR"))


def test_scan_login_lookup_and_status(orders):
    scanner, client, admin, name = orders
    _, code = catalog_parcel(client, admin)
    assert scanner.lookup(f"https://{HOST}/p/{code}")["action"] == "login"
    wrong = scanner.login(name, "sai-mat-khau-1234", code)
    assert (wrong["title"], wrong["action"]) == ("Sai tên hoặc mật khẩu.", "login")
    found = scanner.login(name, PASSWORD, code)
    assert found["kind"] == "ok"
    assert found["rows"] == [["Mã kiện", code], ["Trạng thái", "Đang hoạt động"], ["Khối lượng", "200 g ± 5 g"]]

    _, bare = catalog_parcel(client, admin, expected=None)
    assert scanner.lookup(bare)["rows"][2] == ["Khối lượng", "Chưa có quy cách"]
    assert mutate(client, f"/parcels/{code}/status", admin, {"status": "INACTIVE", "reason": "Test"}).status_code == 200
    stopped = scanner.lookup(code)
    assert stopped["kind"] == "warn" and stopped["rows"][1][1] == "Tạm ngưng"
    assert "Không có đơn này" in scanner.lookup("PKG-000000000000")["title"]

    scanner.token = "hs_" + "x" * 43  # phiên hết hạn
    expired = scanner.lookup(code)
    assert expired["action"] == "login" and "hết hạn" in expired["title"] and scanner.token == ""
