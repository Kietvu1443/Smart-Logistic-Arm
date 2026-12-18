"""Phase 5A contract exercise. All transfer frames go to an in-memory transcript."""

from datetime import UTC, datetime
from decimal import Decimal
import socket
from uuid import UUID, uuid4

import numpy as np
import pytest
import requests
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from comms.inspection_client import InspectionClient, MeasurementUnavailable
from comms.mentor_adapter import JobRejected, MentorV3Adapter, TransferPhase
from comms.mentor_session import v3_frame
from qr.dynamic import scan_frame
from sim.mentor_transcript import MentorTranscript
from test_api import API, bearer
from test_dynamic_qr import HOST, catalog_parcel, loopback_api, png_frame, qr_api
from test_measurement_inspection import sample


class OfflineBrain:
    def __init__(self, url, token):
        self.url, self.token = url, token
        self.now = 0.0
        self.held = False
        self.api = InspectionClient(url, token, clock=lambda: self.now)
        self.wire = MentorTranscript()
        client, challenge, self.session = (uuid4().hex for _ in range(3))
        self.adapter = MentorV3Adapter(self.wire, clock=lambda: self.now, nonce=lambda: client)
        self.adapter.begin()
        self.wire.feed(v3_frame("CHALLENGE", client, challenge))
        self.adapter.service()
        self.wire.feed(v3_frame("SESSION", client, challenge, self.session))
        assert self.adapter.service()[0] == [("SESSION", (self.session,))]
        self.wire.writes.clear()

    def post(self, route, payload, *, key=None, token=None):
        return requests.post(
            self.url + route, json=payload, timeout=2, allow_redirects=False,
            headers={**bearer(token or self.token), "Idempotency-Key": str(key or uuid4())},
        )

    def start(self, tracking_id, operation, *, mode="SIMULATED"):
        return self.post("/inspections", {"tracking_id": str(tracking_id), "evidence_mode": mode}, key=operation)

    def transition(self, suffix, payload, *, key=None, token=None, revision=None):
        data = {"revision": self.inspection["revision"] if revision is None else revision, **payload}
        response = self.post(f"/inspections/{self.inspection['id']}/{suffix}", data, key=key, token=token)
        if response.ok and "operational_status" in response.json():
            self.inspection = response.json()
            self.held = self.inspection["operational_status"] == "HOLD"
        return response

    def details(self):
        response = requests.get(f"{self.url}/inspections/{self.inspection['id']}", headers=bearer(self.token),
                                timeout=2, allow_redirects=False)
        response.raise_for_status()
        return response.json()

    def restart(self):
        self.held = True
        self.inspection = self.api.unfinished_inspection()
        assert self.inspection is not None
        hold = self.transition("hold", {"reason": "RESTART_REQUIRES_RECONCILIATION"})
        assert hold.status_code == 200

    def transfer(self, sample_data, operation, *, deadline, capacity):
        if self.held:
            return None
        if capacity is None or Decimal(sample_data["measured_weight_g"]) > capacity:
            self.held = True
            return None
        try:
            ack = self.api.persist_measurement(
                UUID(self.inspection["id"]), operation, sample_data,
                tracking_id=UUID(self.inspection["tracking_id"]), evidence_deadline=deadline,
            )
        except MeasurementUnavailable:
            self.held = True
            return None
        phase = TransferPhase("T2", "PICK", UUID(ack["tracking_id"]).hex, ack["scale_cycle_token"],
                              uuid4().hex, uuid4().hex, ack["sample_token"])
        try:
            self.adapter.submit(phase, ((90,) * 6,), ((0, 180),) * 6)
        except JobRejected:
            self.held = True
            return None
        return ack

    def weight(self, measurement):
        return self.transition("checks", {"check_type": "WEIGHT", "source": "SIMULATED",
                                          "measurement_id": measurement["measurement_id"]})

    def camera2(self, *, assessment="CLEAR", confidence=0.98, captured_at=None):
        return self.transition("checks", {
            "check_type": "DAMAGE", "source": "SIMULATED", "assessment": assessment,
            "capability": "DAMAGE_CLASSIFIER", "model_version": "offline-camera2-v1",
            "confidence": confidence, "evidence_ref": "fixture:camera2",
            "captured_at": captured_at or datetime.now(UTC).isoformat(),
            "tracking_id": self.inspection["tracking_id"],
            "attempt_id": self.inspection["reconciliation_event_id"] or self.inspection["id"],
        })


@pytest.fixture
def offline(qr_api, runtime):
    app, catalog, admin, _, token = qr_api
    _, public_id = catalog_parcel(catalog, admin)
    label = catalog.get(f"{API}/parcels/{public_id}/qr.png", headers=bearer(admin))
    assert label.status_code == 200
    with loopback_api(app) as url:
        brain = OfflineBrain(url, token)
        tracking, start_key = uuid4(), uuid4()
        created = brain.start(tracking, start_key)
        assert created.status_code == 201
        assert brain.start(tracking, start_key).json() == created.json()
        assert brain.start(uuid4(), start_key).status_code == 409
        with runtime.connect() as db:
            assert db.execute(text("SELECT count(*) FROM inspections WHERE tracking_id = :tracking"),
                              {"tracking": tracking}).scalar_one() == 1
        brain.inspection = created.json()
        yield brain, scan_frame(png_frame(label.content), HOST), admin, public_id


def resolve(brain, scan):
    before = brain.inspection
    result = brain.api.resolve_qr(UUID(before["id"]), uuid4(), scan, source="SIMULATED",
                                  frame_id=uuid4(), revision=before["revision"])
    brain.inspection = {**before, **result}
    assert brain.inspection["qr_status"] == "RESOLVED"
    assert brain.inspection["specification"]["expected_weight_g"] == "200.000"


def ready_to_sort(brain, scan, weight="200.000", assessment="CLEAR"):
    reading = brain.transfer(sample(weight, session_token=brain.session), uuid4(), deadline=2, capacity=500)
    assert reading is not None
    resolve(brain, scan)
    assert brain.weight(reading).status_code == 200
    assert brain.camera2(assessment=assessment).status_code == 200
    verdict = "PASS" if weight == "200.000" and assessment == "CLEAR" else "REJECT"
    assert brain.transition("decision", {"quality_verdict": verdict}).status_code == 200
    assert brain.inspection["quality_verdict"] == verdict
    return reading, "A" if verdict == "PASS" else "B"


@pytest.mark.parametrize(("weight", "assessment"), [
    ("200.000", "CLEAR"), ("194.999", "CLEAR"), ("205.001", "CLEAR"), ("200.000", "DAMAGED"),
])
def test_loopback_inspection_from_persistence_to_destination(offline, runtime, weight, assessment):
    brain, scan, _, _ = offline
    with runtime.connect() as db:
        assert db.execute(text("SHOW synchronous_commit")).scalar_one() == "on"
        assert db.execute(text("SHOW fsync")).scalar_one() == "on"
    assert brain.transition("sort-authorization", {"destination": "A"}).status_code == 409
    assert not brain.wire.writes and not brain.details()["measurements"]
    reading, destination = ready_to_sort(brain, scan, weight, assessment)
    records = brain.details()
    assert [row["measurement_id"] for row in records["measurements"]] == [reading["measurement_id"]]
    assert len(brain.wire.writes) == 1 and reading["sample_token"].encode() in brain.wire.writes[0]
    grant = brain.transition("sort-authorization", {"destination": destination})
    assert grant.status_code == 200 and grant.json()["business_authorization_current"]
    receipt = brain.transition("placement", {
        "authorization_id": grant.json()["authorization_id"], "placement_completed": True,
        "destination": destination, "source": "SIMULATED", "evidence_ref": "fixture:destination",
        "confirmed_at": datetime.now(UTC).isoformat(),
    }, revision=grant.json()["revision"])
    assert receipt.status_code == 200
    assert receipt.json()["operational_status"] == "COMPLETED"
    assert receipt.json()["confirmed_destination"] == destination
    assert receipt.json()["confirmation_source"] == "SIMULATED"
    assert brain.api.unfinished_inspection() is None


@pytest.mark.parametrize(("fault", "attempts", "eligible"), [
    ("lost_after_commit", 2, True), ("timeout", 2, False), ("late_commit_ack", 1, False),
])
def test_measurement_faults_with_original_budget(offline, monkeypatch, fault, attempts, eligible):
    brain, _, _, _ = offline
    original_post = requests.post
    calls = []

    def response_fault(url, **kwargs):
        calls.append(kwargs)
        assert not brain.wire.writes
        if fault == "timeout":
            brain.now += 0.75
            raise requests.ReadTimeout("fixture: response timeout")
        response = original_post(url, **kwargs)
        assert response.status_code == 200
        assert [row["measurement_id"] for row in brain.details()["measurements"]] == [
            response.json()["measurement_id"]
        ]
        if fault == "late_commit_ack":
            brain.now = 2
        elif len(calls) == 1:
            brain.now = 0.5
            raise requests.ConnectionError("fixture: committed reply lost")
        return response

    data = sample(session_token=brain.session)
    with monkeypatch.context() as patch:
        patch.setattr(requests, "post", response_fault)
        ack = brain.transfer(data, uuid4(), deadline=2, capacity=500)
    assert len(calls) == attempts
    assert [call["timeout"] for call in calls] == [2] + (
        [1.5 if fault == "lost_after_commit" else 1.25] if attempts == 2 else [])
    assert all(call["headers"] == calls[0]["headers"] and call["json"] == data for call in calls)
    assert bool(ack) == eligible
    assert bool(brain.wire.writes) == eligible
    assert brain.held == (not eligible)
    assert len(brain.details()["measurements"]) == (0 if fault == "timeout" else 1)


def test_phase3_stop_cannot_be_overridden_by_committed_ack(offline, monkeypatch):
    brain, _, _, _ = offline
    original_post = requests.post

    def stop_before_reply(url, **kwargs):
        result = original_post(url, **kwargs)
        assert result.status_code == 200
        brain.adapter.stop()
        return result

    monkeypatch.setattr(requests, "post", stop_before_reply)
    assert brain.transfer(sample(session_token=brain.session), uuid4(), deadline=2, capacity=500) is None
    assert brain.held and brain.wire.writes == [b"\x00\nSTOP\n"]
    assert len(brain.details()["measurements"]) == 1


def test_healthy_unreadable_camera_routes_to_b_only_after_three_distinct_frames(offline):
    brain, _, _, _ = offline
    reading = brain.transfer(sample(session_token=brain.session), uuid4(), deadline=2, capacity=500)
    blank = scan_frame(np.full((180, 180, 3), 255, dtype=np.uint8), HOST)
    inspection_id = UUID(brain.inspection["id"])
    for attempt in range(1, 4):
        result = brain.api.resolve_qr(inspection_id, uuid4(), blank, source="SIMULATED",
                                      frame_id=uuid4(), revision=brain.inspection["revision"])
        brain.inspection.update(result)
        assert result["qr_attempt_count"] == attempt
        assert result["quality_verdict"] == ("PENDING" if attempt < 3 else "REJECT")
    assert brain.weight(reading).json()["check"]["status"] == "NOT_APPLICABLE"
    assert brain.camera2().status_code == 200
    assert brain.transition("decision", {"quality_verdict": "REJECT"}).status_code == 200
    assert brain.transition("sort-authorization", {"destination": "A"}).status_code == 409
    assert brain.transition("sort-authorization", {"destination": "B"}).json()["business_authorization_current"]


@pytest.mark.parametrize("capacity", [None, 199])
def test_backend_cannot_supply_independent_payload_eligibility(offline, capacity):
    brain, _, _, _ = offline
    assert brain.transfer(sample(session_token=brain.session), uuid4(), deadline=2, capacity=capacity) is None
    assert brain.held and not brain.wire.writes and not brain.details()["measurements"]


def test_unreachable_http_service_holds_without_dispatch(offline):
    brain, _, _, _ = offline
    with socket.socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        port = unavailable.getsockname()[1]
        brain.api = InspectionClient(f"http://127.0.0.1:{port}{API}", brain.token,
                                     timeout_s=0.1, clock=lambda: brain.now)
        assert brain.transfer(sample(session_token=brain.session), uuid4(), deadline=2, capacity=500) is None
    assert brain.held and not brain.wire.writes and not brain.details()["measurements"]


def test_database_outage_holds_until_operator_reconciliation(offline, runtime):
    brain, scan, admin, _ = offline
    reading = sample(session_token=brain.session)

    def offline_database(*_):
        raise OperationalError(None, None, "fixture: PostgreSQL connection unavailable")

    event.listen(runtime, "checkout", offline_database)
    try:
        assert brain.transfer(reading, uuid4(), deadline=2, capacity=500) is None
        assert brain.held and not brain.wire.writes
    finally:
        event.remove(runtime, "checkout", offline_database)
    assert not brain.details()["measurements"]
    held = brain.transition("hold", {"reason": "BACKEND_UNAVAILABLE"})
    assert held.status_code == 200 and held.json()["operational_status"] == "HOLD"
    recorded = brain.post(f"/inspections/{brain.inspection['id']}/events",
                          {"event_type": "BACKEND_RECOVERED", "reason": "DATABASE_CONNECTION_RESTORED"})
    assert recorded.status_code == 201
    resume = {"action": "RESUME", "custody_confirmed": False, "reason": "CUSTODY_VERIFIED"}
    assert brain.transition("reconcile", resume, token=admin).status_code == 422
    assert brain.transition("reconcile", resume | {"custody_confirmed": True}, token=admin).status_code == 200
    fresh, _ = ready_to_sort(brain, scan)
    assert fresh["sample_token"] != reading["sample_token"]


@pytest.mark.parametrize(("weight", "damage_status"), [("200.000", "missing"), ("194.999", "unavailable"),
                                                        ("200.000", "invalid")])
def test_missing_or_invalid_camera2_evidence_cannot_route(offline, weight, damage_status):
    brain, scan, _, _ = offline
    reading = brain.transfer(sample(weight, session_token=brain.session), uuid4(), deadline=2, capacity=500)
    resolve(brain, scan)
    assert brain.weight(reading).status_code == 200
    if damage_status == "unavailable":
        assert brain.camera2(assessment="UNAVAILABLE", confidence=None).status_code == 200
    else:
        if damage_status == "invalid":
            assert brain.camera2(confidence=None).status_code == 422
        assert brain.transition("decision", {"quality_verdict": "PASS"}).status_code == 200
    assert brain.held
    assert brain.inspection["quality_verdict"] == ("REJECT" if damage_status == "unavailable" else "INCONCLUSIVE")
    assert brain.transition("sort-authorization", {"destination": "A"}).status_code == 409
    assert brain.details()["requested_destination"] is None


def test_restart_after_uncertain_placement_never_redispatches(offline):
    first, scan, admin, _ = offline
    old_sample, destination = ready_to_sort(first, scan)
    key = uuid4()
    original_revision = first.inspection["revision"]
    grant = first.transition("sort-authorization", {"destination": destination}, key=key).json()
    placement = {"authorization_id": str(key), "placement_completed": True}
    placement_key = uuid4()
    first.transition("placement", placement, key=placement_key, revision=grant["revision"]).raise_for_status()

    restarted = OfflineBrain(first.url, first.token)
    restarted.restart()
    assert restarted.inspection["id"] == first.inspection["id"]
    assert restarted.inspection["tracking_id"] == first.inspection["tracking_id"]
    assert restarted.inspection["confirmed_destination"] is None
    assert restarted.held and not restarted.wire.writes
    replay = restarted.transition("sort-authorization", {"destination": destination},
                                  key=key, revision=original_revision).json()
    assert replay["authorization_id"] == str(key)
    assert not replay["business_authorization_current"] and replay["reconciliation_required"]
    recorded = restarted.post(f"/inspections/{first.inspection['id']}/placement",
                               placement | {"revision": grant["revision"]}, key=placement_key).json()
    assert recorded["hold_reason"] == "DESTINATION_UNCONFIRMED"
    assert not restarted.wire.writes
    assert restarted.transition("reconcile", {"action": "RESUME", "reason": "CUSTODY_VERIFIED",
                                             "custody_confirmed": True}, token=admin).status_code == 200
    assert restarted.weight(old_sample).json()["code"] == "WEIGHT_REACQUISITION_REQUIRED"
    assert restarted.camera2(captured_at=old_sample["captured_at"]).json()["code"] == (
        "DAMAGE_CAPTURE_OUTSIDE_CURRENT_ATTEMPT")
    assert restarted.transition("sort-authorization", {"destination": destination}).status_code == 409
    assert not restarted.wire.writes
    restarted.inspection = restarted.details()
    assert restarted.inspection["operational_status"] == "HOLD"
    assert restarted.transition("reconcile", {"action": "RESUME", "reason": "CUSTODY_VERIFIED",
                                             "custody_confirmed": True}, token=admin).status_code == 200
    fresh = restarted.transfer(sample(session_token=restarted.session), uuid4(), deadline=2, capacity=500)
    assert fresh["measurement_id"] != old_sample["measurement_id"]
    assert fresh["session_token"] != old_sample["session_token"]
    assert restarted.weight(fresh).status_code == 200
    assert restarted.camera2().status_code == 200
    assert restarted.transition("decision", {"quality_verdict": "PASS"}).status_code == 200
    new_grant = restarted.transition("sort-authorization", {"destination": destination}).json()
    assert new_grant["business_authorization_current"] and new_grant["authorization_id"] != str(key)
