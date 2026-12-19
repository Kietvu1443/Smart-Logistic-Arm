import re
from types import SimpleNamespace
from uuid import UUID

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pymupdf
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.models import AuditEvent, Inspection, Parcel
from app.qr_contract import canonical_payload
from backend.app.services.qr_labels import render_label
from backend.app.services.qr_print import (
    DEFAULT_NEW_LABEL_BRANDED,
    LABEL_PRESETS,
    TEST_HOSTNAME,
    mm_rect,
    new_label_svg,
    new_labels_pdf,
    print_pdf,
    qr_metrics,
    qr_svg,
)
from qr.decoder import decode_qr
from test_api import API, api, bearer, machine, mutate, product, seed, token_for
from tools.qr_pilot_web import Human, create_qr_app

IDS = [f"PKG-{i:012d}" for i in range(43)]
SVG_PATH = "/qr-pilot/labels/"


def svg_pixels(svg):
    with pymupdf.open(stream=svg, filetype="svg") as source:
        with pymupdf.open(stream=source.convert_to_pdf(), filetype="pdf") as vector:
            pixmap = vector[0].get_pixmap(dpi=300, colorspace=pymupdf.csGRAY)
            return np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width)


def test_print_validates_every_label_and_paginates():
    skus = ["3X2", "4X4", "6X3"]
    labels = [(identifier, skus[index % len(skus)]) for index, identifier in enumerate(IDS)]
    pdf = print_pdf(labels)
    with pymupdf.open(stream=pdf, filetype="pdf") as pages:
        assert len(pages) == 2
        decoded = []
        for page, expected_ids in zip(pages, (IDS[:42], IDS[42:])):
            assert page.rect.width * 25.4 / 72 == pytest.approx(210, abs=.001)
            assert page.rect.height * 25.4 / 72 == pytest.approx(297, abs=.001)
            assert page.get_images() == []
            assert re.findall(r"PKG-\d{12}", page.get_text()) == expected_ids
            guides = [path for path in page.get_drawings() if path["type"] == "s" and path["items"][0][0] == "re"]
            assert len(guides) == len(expected_ids)
            pixmap = page.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY)
            pixels = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width)
            scale = pymupdf.Matrix(300 / 72, 300 / 72)
            for slot, (identifier, guide) in enumerate(zip(expected_ids, guides)):
                row, column = divmod(slot, 6)
                width, height = 190 / 6, 277 / 7
                x, y = 10 + column * width, 10 + row * height
                assert tuple(guide["rect"]) == pytest.approx(tuple(mm_rect(x, y, width, height)), abs=.001)
                assert guide["width"] == pytest.approx(.3)
                crop = (mm_rect(x + (width - 30) / 2, y + 1.5, 30, 30) * scale).irect
                payload = decode_qr(pixels[crop.y0:crop.y1, crop.x0:crop.x1])
                assert payload == canonical_payload(TEST_HOSTNAME, identifier)
                decoded.append(payload)
        assert len(decoded) == len(set(decoded)) == 43
        assert [sku for page in pages for sku in re.findall(r"SKU (\w+)", page.get_text())] == [
            sku for _, sku in labels
        ]
        assert sum(page.get_text().count("KILO-ARM TEST") for page in pages) == len(IDS)


def test_long_caption_stays_inside_its_cutting_guides():
    sku = "W" * 50
    with pymupdf.open(stream=print_pdf([(IDS[0], sku)]), filetype="pdf") as pages:
        page = pages[0]
        cell, = (path["rect"] for path in page.get_drawings() if path["type"] == "s" and path["items"][0][0] == "re")
        lines = page.get_text().splitlines()
        assert len(lines) > 2
        assert "".join(lines[1:]).count("W") == len(sku)
        assert all(pymupdf.Rect(word[:4]) in cell for word in page.get_text("words"))


def test_branded_and_control_digital_readability():
    results = {}
    for branded in (False, True):
        passed = []
        for identifier in IDS[:9]:
            svg = qr_svg(identifier, branded=branded)
            assert b'width="30mm" height="30mm"' in svg
            assert (b"stroke-linecap" in svg) == branded
            image = svg_pixels(svg)
            small = cv2.resize(image, (135, 135), interpolation=cv2.INTER_AREA)
            blurred = cv2.GaussianBlur(small, (3, 3), .65)
            padded = cv2.copyMakeBorder(blurred, 25, 25, 25, 25, cv2.BORDER_CONSTANT, value=255)
            matrix = cv2.getRotationMatrix2D((92, 92), 20, 1)
            rotated = cv2.warpAffine(padded, matrix, (185, 185), borderValue=255)
            target = canonical_payload(TEST_HOSTNAME, identifier)
            passed.extend(decode_qr(variant) == target for variant in (image, small, blurred, rotated))
        results[branded] = sum(passed)
    assert results == {False: 36, True: 36}


@pytest.mark.parametrize("identifier", ["PKG-6E62KVDBG71P", "PKG-61FG4RHVN6SE"])
def test_branded_label_can_retry_a_mask(identifier):
    svg = qr_svg(identifier)
    assert b"stroke-linecap" in svg
    assert decode_qr(svg_pixels(svg)) == canonical_payload(TEST_HOSTNAME, identifier)
    assert print_pdf([(identifier, "3X2")]).startswith(b"%PDF")


def test_lookup_roles_latest_specification_and_no_inspection_writes(api, runtime):
    client, _, _ = api
    _, admin = token_for(client, runtime, "ADMIN")
    _, operator = token_for(client, runtime, "OPERATOR")
    tokens = [row["access_token"] for row in (admin, operator)]
    admin_token, operator_token = tokens
    item = product(client, admin_token)
    spec_path = f"/products/{item['id']}/specifications"
    key = "2523d3f1-5ffd-4ac6-a2f6-aaf445e1ffad"
    parcel = mutate(client, "/parcels", operator_token, {"product_id": item["id"]}, key=key).json()
    assert mutate(client, "/parcels", operator_token, {"product_id": item["id"]}, key=key).json() == parcel
    path = API + "/parcels/" + parcel["public_id"] + "/lookup"
    assert client.get(path).status_code == 401
    machine_token = machine(client, admin_token, seed(runtime, "BRAIN"))["access_token"]
    assert client.get(path, headers=bearer(machine_token)).status_code == 403
    assert client.get(API + "/parcels/" + IDS[0] + "/lookup", headers=bearer(operator_token)).status_code == 404
    assert client.get(path, headers=bearer(operator_token)).json()["expected_weight_g"] is None
    label_path = API + "/parcels/" + parcel["public_id"] + "/qr.png"
    original_qr = client.get(label_path, headers=bearer(operator_token)).content
    data = {"expected_weight_g": "100.25", "tolerance_g": "3.125", "reason": "Test fixture"}
    assert mutate(client, spec_path, operator_token, data).status_code == 403
    assert mutate(client, spec_path, admin_token, data).status_code == 201
    assert mutate(client, spec_path, admin_token, {**data, "expected_weight_g": "101.25"}).status_code == 201
    edit = {"name": "Updated box", "reason": "Test fixture"}
    assert mutate(client, "/products/" + item["id"], operator_token, edit, method="PATCH").status_code == 403
    assert mutate(client, "/products/" + item["id"], admin_token, edit, method="PATCH").status_code == 200
    assert client.get(label_path, headers=bearer(operator_token)).content == original_qr
    history = client.get(API + spec_path, headers=bearer(operator_token)).json()
    assert [(entry["version"], entry["expected_weight_g"]) for entry in history] == [(2, "101.250"), (1, "100.250")]
    with runtime.connect() as db:
        before = db.scalar(select(func.count()).select_from(Inspection))
        audit_before = db.scalar(select(func.count()).select_from(AuditEvent))
    for token in tokens:
        response = client.get(path, headers=bearer(token))
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {
            "public_id": parcel["public_id"], "status": "ACTIVE", "product_name": "Updated box",
            "product_active": True, "specification_version": 2,
            "expected_weight_g": "101.250", "tolerance_g": "3.125",
        }
    with runtime.connect() as db:
        assert db.scalar(select(func.count()).select_from(Inspection)) == before
        assert db.scalar(select(func.count()).select_from(AuditEvent)) == audit_before
        assert db.scalar(select(func.count()).select_from(Parcel).where(Parcel.product_id == UUID(item["id"]))) == 1
    assert mutate(client, "/parcels/" + parcel["public_id"] + "/status", admin_token, {
        "status": "INACTIVE", "reason": "Test fixture",
    }).status_code == 200
    assert client.get(path, headers=bearer(operator_token)).json()["status"] == "INACTIVE"
    assert mutate(client, "/products/" + item["id"], admin_token, {
        "active": False, "reason": "Test fixture",
    }, method="PATCH").status_code == 200
    assert client.get(path, headers=bearer(operator_token)).json()["product_active"] is False


def test_camera_selection():
    cameras = {}

    class Camera:
        closed = False

        def close(self):
            self.closed = True

    def open_camera(index):
        camera = Camera()
        cameras[index] = camera
        return camera

    app = create_qr_app(sessions=object(), camera_factory=open_camera)
    app.dependency_overrides[Human.__metadata__[0].dependency] = lambda: SimpleNamespace(
        credential=SimpleNamespace(id=1),
    )
    webcam = API + "/qr-pilot/camera/"
    headers = {"X-Camera-Tab": "32958abb-28fa-492d-bbad-3c9197b625be"}
    other = {"X-Camera-Tab": "786d6f34-704b-4947-bb8e-0f23257733a2"}
    with TestClient(app, base_url="http://localhost") as client:
        assert client.post(webcam + "start", headers=headers).status_code == 204
        assert client.post(webcam + "start?index=1", headers=other).status_code == 409
        assert set(cameras) == {0}
        assert client.post(webcam + "stop", headers=headers).status_code == 204
        assert cameras[0].closed
        assert client.post(webcam + "start?index=-1", headers=headers).status_code == 422
        assert client.post(webcam + "start?index=1", headers=headers).status_code == 204
        assert set(cameras) == {0, 1}
        assert client.post(webcam + "stop", headers=headers).status_code == 204
        assert cameras[1].closed


def test_browser_camera_scan():
    app = create_qr_app(sessions=object())
    app.dependency_overrides[Human.__metadata__[0].dependency] = lambda: SimpleNamespace(
        credential=SimpleNamespace(id=1),
    )
    pixels = svg_pixels(qr_svg(IDS[0]))
    height, width = pixels.shape
    path = f"{API}/qr-pilot/camera/scan?width={width}&height={height}"
    with TestClient(app, base_url="http://localhost") as client:
        result = client.post(path, content=pixels.tobytes())
        assert result.status_code == 200
        frame = result.json()
        assert frame["status"] == "VALID"
        assert frame["public_id"] == IDS[0]
        assert len(frame["bounds"]) == 4
        assert client.post(path, content=b"").status_code == 422
        assert client.post(path, content=pixels.tobytes() + b"\x00").status_code == 413
        assert client.post(f"{API}/qr-pilot/camera/scan?width=1281&height=1").status_code == 422


def _jpeg_bytes(gray_or_bgr, quality=85):
    ok, buf = cv2.imencode(".jpg", gray_or_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    assert ok
    return buf.tobytes()


def test_browser_camera_scan_jpeg_diagnostics_and_status_codes(monkeypatch):
    app = create_qr_app(sessions=object())
    app.dependency_overrides[Human.__metadata__[0].dependency] = lambda: SimpleNamespace(
        credential=SimpleNamespace(id=1),
    )
    valid_bgr = cv2.cvtColor(svg_pixels(qr_svg(IDS[0])), cv2.COLOR_GRAY2BGR)
    blank_bgr = np.full((320, 320, 3), 255, dtype=np.uint8)
    headers = {"Content-Type": "image/jpeg", "X-Camera-Tab": "tab-jpeg-1"}

    # Render a malformed QR (wrong host) and a legacy QR (rejected on dynamic pilot).
    enc = cv2.QRCodeEncoder_create()
    bad_host_mat = cv2.copyMakeBorder(
        enc.encode(f"https://evil.example/p/{IDS[0]}"), 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255
    )
    bad_host_bgr = cv2.cvtColor(
        cv2.resize(bad_host_mat, (320, 320), interpolation=cv2.INTER_NEAREST),
        cv2.COLOR_GRAY2BGR,
    )
    legacy_mat = cv2.copyMakeBorder(enc.encode("P001|HN"), 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
    legacy_bgr = cv2.cvtColor(
        cv2.resize(legacy_mat, (320, 320), interpolation=cv2.INTER_NEAREST),
        cv2.COLOR_GRAY2BGR,
    )

    with TestClient(app, base_url="http://localhost") as client:
        # CSP header must remain intact
        idx = client.get("/")
        assert idx.status_code == 200
        assert "default-src 'self'" in idx.headers.get("content-security-policy", "")
        assert "img-src 'self' data:" in idx.headers.get("content-security-policy", "")

        # VALID + include_crop + backward-compatible diagnostics
        r_valid = client.post(
            f"{API}/qr-pilot/camera/scan?include_crop=1&cooldown_s=0&frame_id=f-valid",
            content=_jpeg_bytes(valid_bgr),
            headers=headers,
        )
        assert r_valid.status_code == 200
        d = r_valid.json()
        assert d["status"] == "VALID"
        assert d["staged_status"] == "VALID_QR"
        assert d["public_id"] == IDS[0]
        assert len(d["bounds"]) == 4
        assert d["method"] != "none"
        assert isinstance(d["latency_ms"], (int, float))
        assert d["quality"] in ("GOOD", "BLURRY", "LOW CONTRAST")
        assert d["frame_id"] == "f-valid"
        assert d["attempt_limit"] == 3
        assert d["enhanced"] is True
        assert isinstance(d["crop_preview_jpeg"], str) and len(d["crop_preview_jpeg"]) > 20

        # enhanced=false still works and returns valid diagnostics
        r_fast = client.post(
            f"{API}/qr-pilot/camera/scan?enhanced=0&cooldown_s=0&frame_id=f-fast",
            content=_jpeg_bytes(valid_bgr),
            headers=headers,
        )
        assert r_fast.status_code == 200
        assert r_fast.json()["status"] == "VALID"
        assert r_fast.json()["enhanced"] is False

        # NO_QR
        r_none = client.post(
            f"{API}/qr-pilot/camera/scan?cooldown_s=0&frame_id=f-none",
            content=_jpeg_bytes(blank_bgr),
            headers=headers,
        )
        assert r_none.status_code == 200
        assert r_none.json()["status"] == "NO_QR"
        assert r_none.json()["staged_status"] == "QR_NOT_FOUND"
        assert r_none.json()["public_id"] is None

        # UNREADABLE (QR_DETECTED_UNREADABLE)
        from qr.staged_decoder import StagedQRDecoder
        fake_quad = np.array([[[10, 10], [80, 10], [80, 80], [10, 80]]], dtype=np.float32)
        with monkeypatch.context() as mp:
            mp.setattr(StagedQRDecoder, "_run_named", lambda self, _n, _i: ("", fake_quad))
            r_unr = client.post(
                f"{API}/qr-pilot/camera/scan?cooldown_s=0&frame_id=f-unreadable",
                content=_jpeg_bytes(blank_bgr),
                headers=headers,
            )
            assert r_unr.status_code == 200
            assert r_unr.json()["status"] == "UNREADABLE"
            assert r_unr.json()["staged_status"] == "QR_DETECTED_UNREADABLE"
            assert r_unr.json()["public_id"] is None
            assert len(r_unr.json()["bounds"]) == 4

        # MALFORMED: wrong host & legacy payload rejected on dynamic pilot
        for idx_bad, img in enumerate((bad_host_bgr, legacy_bgr)):
            r_bad = client.post(
                f"{API}/qr-pilot/camera/scan?cooldown_s=0&frame_id=f-bad-{idx_bad}",
                content=_jpeg_bytes(img),
                headers=headers,
            )
            assert r_bad.status_code == 200
            assert r_bad.json()["status"] == "MALFORMED"
            assert r_bad.json()["staged_status"] == "INVALID_PAYLOAD"
            assert r_bad.json()["public_id"] is None

        # Error status codes for bad JPEG uploads
        assert client.post(f"{API}/qr-pilot/camera/scan", content=b"", headers=headers).status_code == 422
        assert client.post(f"{API}/qr-pilot/camera/scan", content=b"not-a-jpeg", headers=headers).status_code == 422
        assert client.post(
            f"{API}/qr-pilot/camera/scan",
            content=b"\xff" * (4 * 1024 * 1024 + 1),
            headers=headers,
        ).status_code == 413


def test_browser_camera_scan_duplicate_cooldown_and_one_attempt_per_frame_id():
    app = create_qr_app(sessions=object())
    app.dependency_overrides[Human.__metadata__[0].dependency] = lambda: SimpleNamespace(
        credential=SimpleNamespace(id=1),
    )
    valid_bgr = cv2.cvtColor(svg_pixels(qr_svg(IDS[0])), cv2.COLOR_GRAY2BGR)
    valid_payload = canonical_payload(TEST_HOSTNAME, IDS[0])
    tab_hdr = {"X-Camera-Tab": "tab-attempt-1"}

    with TestClient(app, base_url="http://localhost") as client:
        # 1. Browser BarcodeDetector hint is authoritatively validated by the server (frame_id="same-fid")
        r_hint = client.post(
            f"{API}/qr-pilot/camera/scan",
            json={
                "browser_raw_text": valid_payload,
                "browser_bounds": [[10, 10], [100, 10], [100, 100], [10, 100]],
                "frame_id": "same-fid",
                "frame_seq": 1,
                "camera_session_id": 1,
                "parcel_boundary_id": "box-1",
                "cooldown_s": 5.0,
            },
            headers=tab_hdr,
        )
        assert r_hint.status_code == 200
        d1 = r_hint.json()
        assert d1["status"] == "VALID"
        assert d1["public_id"] == IDS[0]
        assert d1["method"] == "browser_hint"
        assert d1["server_verified"] is False
        assert d1["cooldown_suppressed"] is False
        assert d1["backend_attempt_count"] == 1

        # 2. Server JPEG fallback with the SAME frame_id must NOT count as a second attempt
        r_same = client.post(
            f"{API}/qr-pilot/camera/scan?camera_session_id=1&parcel_boundary_id=box-1&frame_id=same-fid&cooldown_s=5.0",
            content=_jpeg_bytes(valid_bgr),
            headers={**tab_hdr, "Content-Type": "image/jpeg"},
        )
        assert r_same.status_code == 200
        d2 = r_same.json()
        assert d2["status"] == "VALID"
        assert d2["server_verified"] is True
        assert d2["cooldown_suppressed"] is True
        assert d2["backend_attempt_count"] == 1

        # 3. Malformed browser hint MUST be rejected authoritatively by the server (new frame_id -> attempt 2)
        r_bad_hint = client.post(
            f"{API}/qr-pilot/camera/scan",
            json={
                "browser_raw_text": f"https://evil.example/p/{IDS[0]}",
                "frame_id": "bad-hint-fid",
                "camera_session_id": 1,
                "parcel_boundary_id": "box-1",
            },
            headers=tab_hdr,
        )
        assert r_bad_hint.status_code == 200
        d3 = r_bad_hint.json()
        assert d3["status"] == "MALFORMED"
        assert d3["public_id"] is None
        assert d3["backend_attempt_count"] == 2

        # 4. New parcel boundary resets cooldown and attempt count
        r_new = client.post(
            f"{API}/qr-pilot/camera/scan?camera_session_id=1&parcel_boundary_id=box-2&frame_id=fid-box2&cooldown_s=5.0",
            content=_jpeg_bytes(valid_bgr),
            headers={**tab_hdr, "Content-Type": "image/jpeg"},
        )
        assert r_new.status_code == 200
        d4 = r_new.json()
        assert d4["cooldown_suppressed"] is False
        assert d4["backend_attempt_count"] == 1


def test_local_preview_reprints_and_camera_geometry(runtime):
    class Camera:
        frame = None
        closed = False

        def read(self):
            return self.frame.copy() if self.frame is not None else None

        def close(self):
            self.closed = True

    camera = Camera()
    app = create_qr_app(sessions=sessionmaker(runtime), camera_factory=lambda _index: camera)
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/").status_code == 200
        assert client.get("/", headers={"Host": "outside.example"}).status_code == 400
        _, admin = token_for(client, runtime, "ADMIN")
        token = admin["access_token"]
        item = mutate(client, "/products", token, {"sku": "3X2", "name": "Box 3x2"}).json()
        parcel = mutate(client, "/parcels", token, {"product_id": item["id"]}).json()
        identifier = parcel["public_id"]
        credentials = bearer(token)
        svg = client.get(API + SVG_PATH + identifier + ".svg", headers=credentials)
        assert svg.status_code == 200
        path = API + "/qr-pilot/preview.pdf"
        for _ in range(2):
            preview = client.post(path, headers=credentials, json={"identifiers": [identifier]})
            assert preview.status_code == 200
            with pymupdf.open(stream=preview.content, filetype="pdf") as document:
                assert "SKU 3X2" in document[0].get_text()
        with runtime.connect() as db:
            assert db.scalar(select(func.count()).select_from(Parcel).where(Parcel.product_id == UUID(item["id"]))) == 1
        camera.frame = cv2.cvtColor(svg_pixels(svg.content), cv2.COLOR_GRAY2BGR)
        webcam = API + "/qr-pilot/camera/"
        headers = {**credentials, "X-Camera-Tab": "32958abb-28fa-492d-bbad-3c9197b625be"}
        assert client.get(webcam + "frame", headers=headers).status_code == 409
        assert client.post(webcam + "start", headers=headers).status_code == 204
        other = {**headers, "X-Camera-Tab": "786d6f34-704b-4947-bb8e-0f23257733a2"}
        assert client.post(webcam + "start", headers=other).status_code == 409
        frame = client.get(webcam + "frame", headers=headers).json()
        assert frame["status"] == "VALID" and frame["public_id"] == identifier and frame["jpeg"]
        assert client.post(webcam + "stop", headers=headers).status_code == 204
        assert camera.closed


def test_scan_camera_runs_imdecode_decode_and_crop_off_event_loop(monkeypatch):
    import threading
    import tools.qr_pilot_web as qpw

    seen_threads: dict[str, int] = {}
    orig_imdecode = qpw.cv2.imdecode
    orig_crop = qpw._encode_crop_preview_jpeg

    def spy_imdecode(arr, flags):
        seen_threads["imdecode"] = threading.get_ident()
        return orig_imdecode(arr, flags)

    def spy_crop(frame, bounds, max_side=240):
        seen_threads["crop"] = threading.get_ident()
        return orig_crop(frame, bounds, max_side=max_side)

    monkeypatch.setattr(qpw.cv2, "imdecode", spy_imdecode)
    monkeypatch.setattr(qpw, "_encode_crop_preview_jpeg", spy_crop)

    async def _human_dep():
        seen_threads["event_loop"] = threading.get_ident()
        return SimpleNamespace(credential=SimpleNamespace(id=1))

    app = create_qr_app(sessions=object())
    app.dependency_overrides[Human.__metadata__[0].dependency] = _human_dep
    valid_bgr = cv2.cvtColor(svg_pixels(qr_svg(IDS[0])), cv2.COLOR_GRAY2BGR)
    with TestClient(app, base_url="http://localhost") as client:
        resp = client.post(
            f"{API}/qr-pilot/camera/scan?include_crop=1&cooldown_s=0&frame_id=f-loop",
            content=_jpeg_bytes(valid_bgr),
            headers={"Content-Type": "image/jpeg", "X-Camera-Tab": "tab-loop"},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "VALID"
        assert resp.json()["server_verified"] is True
        assert "event_loop" in seen_threads and "imdecode" in seen_threads and "crop" in seen_threads
        assert seen_threads["imdecode"] != seen_threads["event_loop"]
        assert seen_threads["crop"] != seen_threads["event_loop"]
        assert seen_threads["imdecode"] == seen_threads["crop"]


def test_browser_hint_cannot_reach_resolve_qr():
    from contextlib import nullcontext
    from qr.staged_decoder import StagedQRDecoder

    dec = StagedQRDecoder(hostname=TEST_HOSTNAME, mode="dynamic", duplicate_cooldown_s=0.0)
    res = dec.validate_external_hint(canonical_payload(TEST_HOSTNAME, IDS[0]), frame_id="hint-only-1")
    assert res.method == "browser_hint"
    assert res.server_verified is False
    with pytest.raises(ValueError, match="not server-verified"):
        res.to_backend_scan(TEST_HOSTNAME)

    # Human pilot credentials must be rejected by resolve-qr (requires BRAIN machine role).
    class _FakeDB:
        def scalar(self, *_args, **_kwargs):
            return None

    app = create_qr_app(sessions=lambda: nullcontext(_FakeDB()))
    app.dependency_overrides[Human.__metadata__[0].dependency] = lambda: SimpleNamespace(
        principal=SimpleNamespace(id=1, role="OPERATOR"),
        credential=SimpleNamespace(id=1),
    )
    with TestClient(app, base_url="http://localhost") as client:
        resp = client.post(
            f"{API}/inspections/00000000-0000-0000-0000-000000000001/resolve-qr",
            json={
                "public_id": IDS[0],
                "source": "CAMERA",
                "frame_id": "00000000-0000-0000-0000-000000000002",
            },
            headers={"Idempotency-Key": "00000000-0000-0000-0000-000000000003"},
        )
        assert resp.status_code in (401, 403)


def test_phase4a_label_presets_logo_toggle_quiet_zone_and_reprint_preserved():
    # Legacy default reprint behavior stays branded=True.
    legacy_svg = qr_svg(IDS[0])
    assert b"stroke-linecap" in legacy_svg
    assert b'shape-rendering="crispEdges"' in legacy_svg

    # Newly generated labels default to logo OFF.
    assert DEFAULT_NEW_LABEL_BRANDED is False
    new_svg = new_label_svg(IDS[0])
    assert b"stroke-linecap" not in new_svg
    assert b'width="30mm" height="30mm"' in new_svg

    # Quiet zone < 4 and unsupported sizes/ECC are rejected.
    with pytest.raises(ValueError, match="Quiet zone"):
        qr_svg(IDS[0], border=3)
    with pytest.raises(ValueError, match="label size"):
        qr_svg(IDS[0], size_mm=25)
    with pytest.raises(ValueError, match="ECC"):
        qr_svg(IDS[0], ecc="Z")

    # Verify geometry + 300 DPI decode across all 30/40/50 mm presets and M/Q/H ECCs.
    for size_mm, expected_cap in ((30, 42), (40, 20), (50, 12)):
        preset = LABEL_PRESETS[size_mm]
        assert preset["columns"] * preset["max_rows"] == expected_cap
        for ecc in ("M", "Q", "H"):
            m = qr_metrics(IDS[0], size_mm=size_mm, ecc=ecc)
            assert m["border"] >= 4
            assert m["size_mm"] == size_mm
            svg_off = new_label_svg(IDS[0], size_mm=size_mm, ecc=ecc, branded=False)
            assert f'width="{size_mm}mm" height="{size_mm}mm"'.encode("ascii") in svg_off
            assert decode_qr(svg_pixels(svg_off)) == canonical_payload(TEST_HOSTNAME, IDS[0])

    # Verify 40 mm and 50 mm A4 PDF layout pagination, zero raster images, and text inside guides.
    for size_mm, per_page in ((40, 20), (50, 12)):
        sample_labels = [(IDS[i], "3X2") for i in range(per_page + 1)]
        pdf = new_labels_pdf(sample_labels, size_mm=size_mm, ecc="Q")
        with pymupdf.open(stream=pdf, filetype="pdf") as pages:
            assert len(pages) == 2
            for page in pages:
                assert page.get_images() == []
                assert page.rect.width * 25.4 / 72 == pytest.approx(210, abs=0.001)
                assert page.rect.height * 25.4 / 72 == pytest.approx(297, abs=0.001)

    # qr_labels.render_label preserves legacy output and supports lossless integer-module presets.
    p1 = render_label(TEST_HOSTNAME, IDS[0])
    p2 = render_label(TEST_HOSTNAME, IDS[0])
    assert p1 == p2
    p30 = render_label(TEST_HOSTNAME, IDS[0], size_mm=30, ecc="M")
    assert p30.startswith(b"\x89PNG")
    dec30 = cv2.imdecode(np.frombuffer(p30, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    assert decode_qr(dec30) == canonical_payload(TEST_HOSTNAME, IDS[0])
    with pytest.raises(ValueError, match="Quiet zone"):
        render_label(TEST_HOSTNAME, IDS[0], border=3)
