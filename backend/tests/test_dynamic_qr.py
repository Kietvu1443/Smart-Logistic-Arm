from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import socket
from threading import Event
from uuid import UUID, uuid4

import cv2
import numpy as np
from fastapi.testclient import TestClient
import pytest
import qrcode
import requests
from sqlalchemy import event, func, insert, select, text, update
from sqlalchemy.orm import sessionmaker
import uvicorn

from app.api import catalog
from app.main import create_app
from app.models import Inspection, InspectionCheck, Operation, Parcel, Product, SystemEvent, WeightMeasurement
from app.qr_contract import canonical_payload
from comms.inspection_client import InspectionClient, ResolutionUnavailable
from qr.decoder import decode_qr, parse_payload
from qr.dynamic import Scan, classify_payload, scan_frame
from test_api import API, bearer, machine, mutate, product, seed, token_for

HOST = "qr.example.test"
IDENTIFIER = "PKG-7K4M9X2D8R6T"


@pytest.fixture
def qr_api(runtime):
    app = create_app(sessions=sessionmaker(runtime), qr_hostname=HOST)
    with TestClient(app) as client:
        admin = token_for(client, runtime, "ADMIN")[1]["access_token"]
        brain = seed(runtime, "BRAIN")
        brain_token = machine(client, admin, brain)["access_token"]
        yield app, client, admin, brain, brain_token


def new_inspection(runtime, brain, mode="SIMULATED"):
    with runtime.begin() as db:
        return db.scalar(insert(Inspection).values(tracking_id=uuid4(), brain_id=brain,
                                                   evidence_mode=mode).returning(Inspection.id))


def catalog_parcel(client, admin, *, expected="200", tolerance="5"):
    item = product(client, admin)
    if expected is not None:
        assert publish(client, admin, item["id"], expected, tolerance).status_code == 201
    response = mutate(client, "/parcels", admin, {"product_id": item["id"]})
    assert response.status_code == 201
    return item["id"], response.json()["public_id"]


def publish(client, admin, product_id, expected, tolerance):
    return mutate(client, f"/products/{product_id}/specifications", admin, {
        "expected_weight_g": expected, "tolerance_g": tolerance, "reason": "Offline product update",
    })


def submit(client, token, inspection_id, *, public_id=None, failure=None, frame_id=None,
           key=None, source="SIMULATED", revision=None):
    data = {"source": source}
    if public_id is not None:
        data["public_id"] = public_id
    if failure is not None:
        data["failure"] = failure
    if failure != "CAMERA_UNAVAILABLE":
        data["frame_id"] = str(frame_id or uuid4())
    if revision is not None:
        data["revision"] = revision
    return mutate(client, f"/inspections/{inspection_id}/resolve-qr", token, data, key=key)


def png_frame(data):
    return cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)


@contextmanager
def loopback_api(app):
    started = Event()

    class LocalServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                started.set()

    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = LocalServer(uvicorn.Config(app, access_log=False, proxy_headers=False, log_level="warning"))
        task = pool.submit(server.run, sockets=[listener])
        try:
            assert started.wait(5)
            yield f"http://127.0.0.1:{port}{API}"
        finally:
            server.should_exit = True
            task.result(timeout=5)


def test_preview_roundtrip_and_real_configured_api(qr_api, runtime, tmp_path):
    app, client, admin, brain, token = qr_api
    _, identifier = catalog_parcel(client, admin)
    label_route = API + f"/parcels/{identifier}/qr.png"
    assert client.get(label_route).status_code == 401
    assert client.get(label_route, headers=bearer(token)).status_code == 403
    label = client.get(label_route, headers=bearer(admin))
    assert label.headers["content-type"] == "image/png"
    assert identifier in label.headers["content-disposition"]
    assert client.get(label_route, headers=bearer(admin)).content == label.content
    fixture = tmp_path / f"{identifier}-sample.png"
    fixture.write_bytes(label.content)
    frame = cv2.imread(str(fixture))
    expected = f"https://{HOST}/p/{identifier}"
    assert decode_qr(frame) == expected
    assert scan_frame(frame, HOST) == Scan("VALID", identifier)
    assert canonical_payload("kiloarm.qd.je", IDENTIFIER) == "https://kiloarm.qd.je/p/" + IDENTIFIER
    assert parse_payload(" P001|HN ") == ("P001", "HN")
    inspection_id = new_inspection(runtime, brain)

    with loopback_api(app) as url:
        api = InspectionClient(url, token)
        result = api.resolve_qr(inspection_id, uuid4(), scan_frame(frame, HOST),
                                source="SIMULATED", frame_id=uuid4(), revision=0)
    assert result["qr_status"] == "RESOLVED"
    assert result["specification"]["expected_weight_g"] == "200.000"
    assert result["source"] == "SIMULATED" and result["evidence_mode"] == "SIMULATED"


@pytest.mark.parametrize("url", [
    "http://qr.example.test/p/{id}", "https://other.example.test/p/{id}",
    "https://qr.example.test.evil.test/p/{id}", "https://QR.example.test/p/{id}",
    "https://qr.example.test./p/{id}", "https://qr.example.test:443/p/{id}",
    "https://user@qr.example.test/p/{id}", "https://qr.example.test@other.example.test/p/{id}",
    "https://qr.example.test/p/{id}?a=1", "https://qr.example.test/p/{id}#x",
    "https://qr.example.test/p/%2f{id}", "https://qr.example.test/p/{id}%0a",
    "https://qr.example.test/p/../p/{id}", "https://qr.example.test/p/{id}/",
    "https://qr.example.test/p/{id}\n", " https://qr.example.test/p/{id}",
    "https://qr.example.test/p/{id}\u200b", "P001|HN",
    "https://qr.example.test/p/pkg-7K4M9X2D8R6T", "https://qr.example.test/p/PKG-OK4M9X2D8R6T",
])
def test_payload_rejects_noncanonical_urls(url):
    assert classify_payload(url.format(id=IDENTIFIER), HOST) == Scan("MALFORMED")


def test_decoded_url_cannot_select_network_destination(monkeypatch):
    malformed = "https://untrusted.example.test/p/" + IDENTIFIER
    image = qrcode.make(malformed)
    png = BytesIO()
    image.save(png)
    scanned = scan_frame(png_frame(png.getvalue()), HOST)
    assert scanned == Scan("MALFORMED")
    calls = []

    def respond(url, **kwargs):
        calls.append((url, kwargs))
        result = requests.Response()
        result.status_code = 307
        result.headers["Location"] = malformed
        return result

    monkeypatch.setattr(requests, "post", respond)
    inspection_id = uuid4()
    destination = "https://api.example.test/api/v1"
    client = InspectionClient(destination, "test-token")
    with pytest.raises(ResolutionUnavailable):
        client.resolve_qr(inspection_id, uuid4(), scanned, source="SIMULATED", frame_id=uuid4())
    assert len(calls) == 1
    url, arguments = calls[0]
    assert url == f"{destination}/inspections/{inspection_id}/resolve-qr"
    assert arguments["allow_redirects"] is False
    assert arguments["headers"]["Authorization"] == "Bearer test-token"
    assert malformed not in str(arguments["json"])
    assert arguments["json"]["failure"] == "MALFORMED"
    with pytest.raises(ValueError):
        client.resolve_qr(inspection_id, uuid4(), Scan("VALID", malformed),
                          source="SIMULATED", frame_id=uuid4())
    assert len(calls) == 1


def test_qr_reprint_historical_snapshot_and_new_specification(qr_api, runtime):
    _, client, admin, brain, token = qr_api
    product_id, identifier = catalog_parcel(client, admin)
    label_route = API + f"/parcels/{identifier}/qr.png"
    before = client.get(label_route, headers=bearer(admin)).content
    first = new_inspection(runtime, brain)
    start = submit(client, token, first, public_id=identifier)
    assert start.status_code == 200 and start.json()["specification"]["version"] == 1
    with runtime.begin() as db:
        measure = db.scalar(insert(WeightMeasurement).values(
            inspection_id=first, session_token="1" * 32, scale_cycle_token="2" * 32, sample_token="3" * 32,
            measured_weight_g=Decimal("202.125"), evidence_source="SIMULATED", stable=True, captured_at=func.now(),
        ).returning(WeightMeasurement.id))
        db.execute(update(Inspection).where(Inspection.id == first)
                   .values(operational_status="ABORTED", finished_at=func.now()))
    assert publish(client, admin, product_id, "100", "2").json()["version"] == 2

    after = client.get(label_route, headers=bearer(admin)).content
    assert sha256(after).digest() == sha256(before).digest()
    assert decode_qr(png_frame(after)) == f"https://{HOST}/p/{identifier}"

    second = new_inspection(runtime, brain)
    current = submit(client, token, second, public_id=identifier).json()
    historical = submit(client, token, first, public_id=identifier).json()
    assert current["specification"]["version"] == 2
    assert (current["specification"]["expected_weight_g"], current["specification"]["tolerance_g"]) == (
        "100.000", "2.000")
    assert historical["specification"] == start.json()["specification"]
    assert historical["id"] != current["id"]
    with runtime.connect() as db:
        assert db.scalar(select(WeightMeasurement.measured_weight_g).where(
            WeightMeasurement.id == measure)) == Decimal("202.125")
        assert db.scalar(select(Inspection.expected_weight_g).where(
            Inspection.id == first)) == Decimal("200.000")
        assert db.scalar(select(func.count()).select_from(SystemEvent).where(
            SystemEvent.inspection_id == first)) == 1


@pytest.mark.parametrize(("case", "status", "quality", "operation"), [
    ("malformed", "MALFORMED", "REJECT", "IN_PROGRESS"),
    ("unknown", "UNKNOWN", "INCONCLUSIVE", "HOLD"),
    ("inactive", "INACTIVE", "INCONCLUSIVE", "HOLD"),
    ("retired", "INACTIVE", "INCONCLUSIVE", "HOLD"),
    ("no-spec", "SPECIFICATION_MISSING", "INCONCLUSIVE", "HOLD"),
    ("inactive-product", "PRODUCT_UNAVAILABLE", "INCONCLUSIVE", "HOLD"),
    ("camera", "CAMERA_UNAVAILABLE", "INCONCLUSIVE", "HOLD"),
])
def test_qr_outcomes_preserve_reject_vs_hold(qr_api, runtime, case, status, quality, operation):
    _, client, admin, brain, token = qr_api
    subject = new_inspection(runtime, brain)
    identifier = failure = None
    if case == "malformed":
        failure = "MALFORMED"
    elif case == "camera":
        assert scan_frame(None, HOST).status == "CAMERA_UNAVAILABLE"
        failure = "CAMERA_UNAVAILABLE"
    elif case == "unknown":
        identifier = IDENTIFIER
    else:
        item, identifier = catalog_parcel(client, admin, expected=None if case == "no-spec" else "200")
        if case in ("inactive", "retired"):
            assert mutate(client, f"/parcels/{identifier}/status", admin,
                          {"status": case.upper(), "reason": "Offline fixture"}).status_code == 200
        if case == "inactive-product":
            assert mutate(client, f"/products/{item}", admin, {"active": False, "reason": "Offline fixture"},
                          method="PATCH").status_code == 200
    response = submit(client, token, subject, public_id=identifier, failure=failure)
    assert response.status_code == 200
    result = response.json()
    assert (result["qr_status"], result["quality_verdict"], result["operational_status"]) == (
        status, quality, operation)
    assert result["specification"] is None
    assert result["qr_attempt_count"] == int(case != "camera")
    if case == "no-spec":
        lookup = client.get(API + f"/parcels/{identifier}/lookup", headers=bearer(admin)).json()
        assert lookup["status"] == "ACTIVE"
        assert lookup["expected_weight_g"] is lookup["tolerance_g"] is None
        for action, data in (
            ("decision", {"quality_verdict": "PASS"}),
            ("sort-authorization", {"destination": "A"}),
        ):
            denied = mutate(client, f"/inspections/{subject}/{action}", token, {
                "revision": result["revision"], **data,
            })
            assert denied.status_code == 409
            assert denied.json()["code"] == "INSPECTION_NOT_IN_PROGRESS"
    with runtime.connect() as db:
        row = db.execute(select(Inspection.parcel_id, Inspection.requested_destination,
                                Inspection.selected_measurement_id).where(Inspection.id == subject)).one()
        assert tuple(row) == (None, None, None)
        details = db.scalar(select(SystemEvent.details).where(SystemEvent.inspection_id == subject))
        assert details["result"] == result


def test_unreadable_uses_distinct_bounded_frames_and_commit_replay(qr_api, runtime):
    _, client, _, brain, token = qr_api
    subject = new_inspection(runtime, brain)
    blank = np.full((480, 640, 3), 255, dtype=np.uint8)
    assert scan_frame(blank, HOST) == Scan("UNREADABLE")
    first_frame, key = uuid4(), uuid4()
    first = submit(client, token, subject, failure="UNREADABLE", frame_id=first_frame, key=key).json()
    assert first["quality_verdict"] == "PENDING" and first["qr_attempt_count"] == 1
    assert submit(client, token, subject, failure="UNREADABLE", frame_id=first_frame,
                  key=key).json() == first
    assert submit(client, token, subject, failure="UNREADABLE", frame_id=first_frame).json() == first
    assert submit(client, token, subject, failure="MALFORMED", frame_id=first_frame).status_code == 409
    assert submit(client, token, subject, failure="UNREADABLE", revision=0).status_code == 409
    assert submit(client, token, subject, failure="UNREADABLE").json()["qr_attempt_count"] == 2
    last = submit(client, token, subject, failure="UNREADABLE").json()
    assert last["quality_verdict"] == "REJECT" and last["qr_attempt_count"] == 3
    assert last["operational_status"] == "IN_PROGRESS"
    assert submit(client, token, subject, failure="UNREADABLE").status_code == 409
    fault = submit(client, token, subject, failure="CAMERA_UNAVAILABLE").json()
    assert (fault["quality_verdict"], fault["operational_status"]) == ("REJECT", "HOLD")
    assert fault["qr_attempt_count"] == 3
    with runtime.connect() as db:
        assert db.scalar(select(func.count()).select_from(SystemEvent).where(
            SystemEvent.inspection_id == subject)) == 4
        assert db.execute(select(InspectionCheck.status, InspectionCheck.source).where(
            InspectionCheck.inspection_id == subject)).one() == ("FAIL", "SIMULATED")
        assert db.scalar(select(Operation.response).where(Operation.operation_id == key)) == first


def test_authentication_ownership_and_evidence_mode(qr_api, runtime):
    _, client, admin, brain, token = qr_api
    _, identifier = catalog_parcel(client, admin)
    subject = new_inspection(runtime, brain, mode="PHYSICAL")
    other_token = machine(client, admin, seed(runtime, "BRAIN"))["access_token"]
    assert client.post(API + f"/inspections/{subject}/resolve-qr").status_code == 401
    assert submit(client, admin, subject, public_id=identifier, source="CAMERA").status_code == 403
    assert submit(client, other_token, subject, public_id=identifier, source="CAMERA").status_code == 404
    assert submit(client, token, subject, public_id=identifier).json()["code"] == "QR_PROVENANCE_MISMATCH"
    assert submit(client, token, subject, public_id=f"https://{HOST}/p/{identifier}",
                  source="CAMERA").status_code == 422
    with runtime.connect() as db:
        assert db.scalar(select(Inspection.revision).where(Inspection.id == subject)) == 0
        assert db.scalar(select(SystemEvent.id).where(SystemEvent.inspection_id == subject)) is None


def test_atomic_resolution_serializes_with_specification_publication(qr_api, runtime):
    _, client, admin, brain, token = qr_api
    item, identifier = catalog_parcel(client, admin)
    subject = new_inspection(runtime, brain)
    waiting = Event()

    def watch(conn, cursor, statement, parameters, context, executemany):
        if "FROM products" in statement and "FOR UPDATE" in statement:
            waiting.set()

    with ThreadPoolExecutor(max_workers=1) as workers:
        with runtime.begin() as writer:
            writer.execute(select(Product.id).where(Product.id == UUID(item)).with_for_update())
            # Only the API-issued admin may create the next version.
            version = client.get(API + f"/products/{item}/specifications", headers=bearer(admin)).json()[0]
            writer.execute(text("""
                INSERT INTO product_specifications
                (id, product_id, version, expected_weight_g, tolerance_g, created_by, reason)
                VALUES (:id, :product, 2, 100, 2, :actor, 'Concurrent version')
            """), {"id": uuid4(), "product": UUID(item), "actor": UUID(version["created_by"])})
            event.listen(runtime, "before_cursor_execute", watch)
            try:
                pending = workers.submit(submit, client, token, subject, public_id=identifier)
                assert waiting.wait(5)
                assert not pending.done()
            finally:
                event.remove(runtime, "before_cursor_execute", watch)
        response = pending.result(timeout=10)
    assert response.status_code == 200
    result = response.json()["specification"]
    assert (result["version"], result["expected_weight_g"], result["tolerance_g"]) == (2, "100.000", "2.000")
    with runtime.connect() as db:
        assert db.execute(select(Inspection.specification_version, Inspection.expected_weight_g,
                                 Inspection.tolerance_g).where(Inspection.id == subject)).one() == (
            2, Decimal("100"), Decimal("2"))


def test_same_parcel_cannot_bind_twice_and_conflict_holds_first(qr_api, runtime):
    _, client, admin, brain, token = qr_api
    _, identifier = catalog_parcel(client, admin)
    _, different = catalog_parcel(client, admin)
    first = new_inspection(runtime, brain)
    original = submit(client, token, first, public_id=identifier).json()
    second_brain = seed(runtime, "BRAIN")
    second_token = machine(client, admin, second_brain)["access_token"]
    second = new_inspection(runtime, second_brain)
    refused = submit(client, second_token, second, public_id=identifier).json()
    assert refused["qr_status"] == "PARCEL_INSPECTION_ACTIVE" and refused["operational_status"] == "HOLD"
    conflict = submit(client, token, first, public_id=different).json()
    assert conflict["qr_status"] == "IDENTITY_CONFLICT" and conflict["operational_status"] == "HOLD"
    assert conflict["public_id"] == identifier and conflict["specification"] == original["specification"]
    with runtime.connect() as db:
        assert db.scalar(select(Inspection.qr_status).where(Inspection.id == first)) == "RESOLVED"


def test_identifier_collision_exhaustion_has_no_new_record(qr_api, runtime, monkeypatch):
    _, client, admin, _, _ = qr_api
    item, identifier = catalog_parcel(client, admin)
    monkeypatch.setattr(catalog, "public_id", lambda: identifier)
    key = uuid4()
    denied = mutate(client, "/parcels", admin, {"product_id": item}, key=key)
    assert denied.status_code == 409 and denied.json()["code"] == "PARCEL_IDENTIFIER_COLLISION"
    with runtime.connect() as db:
        assert db.scalar(select(func.count()).select_from(Parcel).where(Parcel.product_id == UUID(item))) == 1
        assert db.scalar(select(Operation.operation_id).where(Operation.operation_id == key)) is None


def test_resolution_waits_for_parcel_correction(qr_api, runtime):
    _, client, admin, brain, token = qr_api
    _, identifier = catalog_parcel(client, admin)
    corrected = product(client, admin)["id"]
    assert publish(client, admin, corrected, "100", "2").status_code == 201
    subject = new_inspection(runtime, brain)
    waiting = Event()

    def watch(conn, cursor, statement, parameters, context, executemany):
        if "FROM parcels" in statement and "FOR UPDATE" in statement:
            waiting.set()

    with ThreadPoolExecutor(max_workers=1) as workers:
        with runtime.begin() as writer:
            writer.execute(update(Parcel).where(Parcel.public_id == identifier)
                           .values(product_id=UUID(corrected)))
            event.listen(runtime, "before_cursor_execute", watch)
            try:
                pending = workers.submit(submit, client, token, subject, public_id=identifier)
                assert waiting.wait(5)
                assert not pending.done()
            finally:
                event.remove(runtime, "before_cursor_execute", watch)
        response = pending.result(timeout=10)
    assert response.status_code == 200
    assert response.json()["specification"]["product_id"] == corrected
    assert response.json()["specification"]["expected_weight_g"] == "100.000"
