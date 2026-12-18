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
from backend.app.services.qr_print import TEST_HOSTNAME, mm_rect, print_pdf, qr_svg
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
