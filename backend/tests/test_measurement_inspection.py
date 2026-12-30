from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
import json
from threading import Barrier, Event
from uuid import UUID, uuid4

import pytest
import requests
from sqlalchemy import event, func, select, text, update

from app.api import measurement as measurement_api
from app.models import Inspection, InspectionCheck, Operation, Parcel, Product, SystemEvent, WeightMeasurement
from comms.inspection_client import InspectionClient, MeasurementUnavailable
from test_api import API, bearer, mutate
from test_dynamic_qr import catalog_parcel, qr_api, submit

pytestmark = pytest.mark.usefixtures("runtime")


def begin(qr_api, *, registered=True, mode="SIMULATED"):
    _, client, admin, brain, token = qr_api
    identifier = catalog_parcel(client, admin)[1] if registered else None
    tracking = uuid4()
    operation = uuid4()
    data = {"tracking_id": str(tracking), "evidence_mode": mode}
    response = mutate(client, "/inspections", token, data, key=operation)
    assert response.status_code == 201, response.text
    inspection = response.json()
    assert mutate(client, "/inspections", token, data, key=operation).json() == inspection
    if registered:
        response = submit(client, token, UUID(inspection["id"]), public_id=identifier)
        assert response.status_code == 200, response.text
        inspection = response.json()
    return client, admin, brain, token, identifier, inspection


def sample(weight="200.000", **overrides):
    return {"session_token": "1" * 32, "scale_cycle_token": "2" * 32, "sample_token": uuid4().hex,
            "measured_weight_g": weight, "stable": True, "evidence_source": "SIMULATED",
            "captured_at": datetime.now(UTC).isoformat(), **overrides}


def request(client, inspection, token, suffix, payload, *, key=None, status=200):
    result = mutate(client, f"/inspections/{inspection['id']}/{suffix}", token, payload, key=key)
    assert result.status_code == status, result.text
    return result.json()


def record_weight(client, inspection, token, weight="200.000"):
    reading = request(client, inspection, token, "measurements", sample(weight))
    result = request(client, inspection, token, "checks", {
        "check_type": "WEIGHT", "source": "SIMULATED", "measurement_id": reading["measurement_id"],
        "revision": inspection["revision"],
    })
    return reading, result


def damage(client, inspection, token, *, status=200, **overrides):
    return request(client, inspection, token, "checks", {
        "check_type": "DAMAGE", "source": "SIMULATED", "assessment": "CLEAR",
        "capability": "DAMAGE_CLASSIFIER", "model_version": "offline-camera2-v1",
        "evidence_ref": "fixture:camera2", "confidence": 0.98,
        "captured_at": datetime.now(UTC).isoformat(), "revision": inspection["revision"],
        "tracking_id": inspection["tracking_id"], "attempt_id": inspection["reconciliation_event_id"] or inspection["id"],
        **overrides,
    }, status=status)


def decide(client, inspection, token, verdict="PASS"):
    return request(client, inspection, token, "decision",
                   {"quality_verdict": verdict, "revision": inspection["revision"]})


def authorized(qr_api):
    client, admin, brain, token, identifier, inspection = begin(qr_api)
    _, checked = record_weight(client, inspection, token)
    decision = decide(client, damage(client, checked, token), token)
    key = uuid4()
    payload = {"destination": "A", "revision": decision["revision"]}
    grant = request(client, decision, token, "sort-authorization", payload, key=key)
    return client, admin, brain, token, identifier, decision, key, payload, grant


def test_camera2_capture_from_before_inspection_holds(qr_api):
    client, _, _, token, _, inspection = begin(qr_api)
    _, checked = record_weight(client, inspection, token)
    result = damage(client, checked, token, captured_at=(datetime.now(UTC) - timedelta(days=1)).isoformat(), status=409)
    assert result["code"] == "DAMAGE_CAPTURE_OUTSIDE_CURRENT_ATTEMPT"
    current = client.get(f"{API}/inspections/{checked['id']}", headers=bearer(token)).json()
    assert current["operational_status"] == "HOLD"
    request(client, current, token, "sort-authorization", {"destination": "A", "revision": current["revision"]},
            status=409)


@pytest.mark.parametrize("field", ["tracking_id", "attempt_id", "captured_at"])
def test_camera2_rejects_wrong_correlation_and_out_of_order_captures(qr_api, field):
    client, _, _, token, _, inspection = begin(qr_api)
    _, checked = record_weight(client, inspection, token)
    prior = damage(client, checked, token)
    if field == "captured_at":
        invalid = {field: prior["check"]["captured_at"]}
        code = "DAMAGE_CAPTURE_OUTSIDE_CURRENT_ATTEMPT"
    else:
        invalid = {field: str(uuid4())}
        code = "DAMAGE_CORRELATION_MISMATCH"
    assert damage(client, prior, token, status=409, **invalid)["code"] == code
    current = client.get(f"{API}/inspections/{prior['id']}", headers=bearer(token)).json()
    assert current["operational_status"] == "HOLD"
    assert sum(row["check_type"] == "DAMAGE" for row in current["checks"]) == 1


@pytest.mark.parametrize("already_granted", [False, True])
def test_expired_camera2_evidence_blocks_new_and_replayed_grants(qr_api, monkeypatch, already_granted):
    client, _, _, token, _, inspection = begin(qr_api)
    _, checked = record_weight(client, inspection, token)
    decision = decide(client, damage(client, checked, token), token)
    key = uuid4()
    payload = {"destination": "A", "revision": decision["revision"]}
    if already_granted:
        assert request(client, decision, token, "sort-authorization", payload, key=key)["business_authorization_current"]
    monkeypatch.setattr(measurement_api, "DAMAGE_WINDOW", timedelta(0))
    if already_granted:
        replay = request(client, decision, token, "sort-authorization", payload, key=key)
        assert replay["authorization_status"] == "INVALIDATED"
        assert replay["reconciliation_required"] and not replay["business_authorization_current"]
    else:
        assert request(client, decision, token, "sort-authorization", payload, key=key, status=409)["code"] == (
            "SORT_EVIDENCE_INCOMPLETE")
    current = client.get(f"{API}/inspections/{decision['id']}", headers=bearer(token)).json()
    assert current["operational_status"] == "HOLD"


def test_offline_physical_measurement_cannot_progress(qr_api):
    client, _, _, token, _, inspection = begin(qr_api, registered=False, mode="PHYSICAL")
    request(client, inspection, token, "measurements", sample(evidence_source="SENSOR"), status=409)


def test_product_reactivation_keeps_grant_invalidated(qr_api, runtime):
    client, admin, _, token, parcel, decision, key, payload, _ = authorized(qr_api)
    with runtime.connect() as db:
        product_id = db.scalar(select(Parcel.product_id).where(Parcel.public_id == parcel))
    endpoint = f"{API}/products/{product_id}"
    for active in (False, True):
        changed = client.patch(endpoint, json={"active": active, "reason": "Product lifecycle fixture"},
                               headers={**bearer(admin), "Idempotency-Key": str(uuid4())})
        assert changed.status_code == 200, changed.text
    replay = request(client, decision, token, "sort-authorization", payload, key=key)
    assert replay["authorization_status"] == "INVALIDATED"
    assert replay["reconciliation_required"] and not replay["business_authorization_current"]


@pytest.mark.parametrize("grant_first", [False, True])
def test_product_deactivation_serializes_with_grant(qr_api, runtime, grant_first):
    app, client, admin, _, token = qr_api
    _, _, _, _, parcel, inspection = begin(qr_api)
    _, checked = record_weight(client, inspection, token)
    decision = decide(client, damage(client, checked, token), token)
    key = uuid4()
    payload = {"destination": "A", "revision": decision["revision"]}
    with runtime.connect() as db:
        product_id = db.scalar(select(Parcel.product_id).where(Parcel.public_id == parcel))

    def grant(status):
        return request(client, decision, token, "sort-authorization", payload, key=key, status=status)

    def set_active(active):
        response = client.patch(f"{API}/products/{product_id}", json={"active": active, "reason": "Race fixture"},
                                headers={**bearer(admin), "Idempotency-Key": str(uuid4())})
        assert response.status_code == 200, response.text

    waiting = Event()

    def watch(conn, cursor, statement, parameters, context, executemany):
        if "FROM products" in statement and "FOR UPDATE" in statement:
            waiting.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        if grant_first:
            holding = Event()
            release = Event()

            def pause_grant_commit(session):
                session.flush()
                holding.set()
                assert release.wait(5)

            event.listen(app.state.sessions, "before_commit", pause_grant_commit, once=True)
            authorization = pool.submit(grant, 200)
            try:
                assert holding.wait(5)
                event.listen(runtime, "before_cursor_execute", watch)
                try:
                    deactivation = pool.submit(set_active, False)
                    assert waiting.wait(5) and not deactivation.done()
                finally:
                    event.remove(runtime, "before_cursor_execute", watch)
            finally:
                release.set()
            assert authorization.result(10)["authorization_id"] == str(key)
            deactivation.result(10)
            set_active(True)
            replay = grant(200)
            assert replay["authorization_status"] == "INVALIDATED" and replay["reconciliation_required"]
            assert not replay["business_authorization_current"]
        else:
            with runtime.begin() as writer:
                writer.execute(update(Product).where(Product.id == product_id).values(active=False))
                event.listen(runtime, "before_cursor_execute", watch)
                try:
                    authorization = pool.submit(grant, 409)
                    assert waiting.wait(5) and not authorization.done()
                finally:
                    event.remove(runtime, "before_cursor_execute", watch)
            assert authorization.result(10)["code"] == "REGISTRATION_UNAVAILABLE"
            with runtime.connect() as db:
                assert db.scalar(select(Operation.authorization_status).where(Operation.operation_id == key)) is None


def test_unregistered_camera_failure_invalidates_grant(qr_api):
    client, _, _, token, _, inspection = begin(qr_api, registered=False)
    rejected = submit(client, token, inspection["id"], failure="MALFORMED").json()
    _, checked = record_weight(client, rejected, token)
    decision = decide(client, damage(client, checked, token), token, "REJECT")
    key = uuid4()
    payload = {"destination": "B", "revision": decision["revision"]}
    grant = request(client, decision, token, "sort-authorization", payload, key=key)
    fault = submit(client, token, inspection["id"], failure="CAMERA_UNAVAILABLE", revision=grant["revision"])
    assert fault.json()["operational_status"] == "HOLD"
    replay = request(client, decision, token, "sort-authorization", payload, key=key)
    assert replay["authorization_status"] == "INVALIDATED"
    assert replay["reconciliation_required"] and not replay["business_authorization_current"]


@pytest.mark.parametrize("field", ["id", "inspection_id", "tracking_id", "session_token", "scale_cycle_token",
                                  "sample_token", "evidence_source", "measured_weight_g", "captured_at",
                                  "evidence_mode", "measurement_id", "stable", "persisted", None])
def test_measurement_ack_correlates_each_field(monkeypatch, field):
    track, identifier = uuid4(), uuid4()
    reading = sample()
    result = dict(reading, id=str(identifier), inspection_id=str(identifier),
                  evidence_mode="SIMULATED", tracking_id=track.hex, measurement_id=str(uuid4()), persisted=True)
    if field is not None:
        replacements = {"evidence_source": "SENSOR", "evidence_mode": "PHYSICAL", "measured_weight_g": "201.000",
                        "captured_at": "2020-01-01T00:00:00Z", "measurement_id": "invalid", "stable": False,
                        "persisted": False}
        result[field] = replacements.get(field, uuid4().hex)
    else:
        result["captured_at"] = datetime.fromisoformat(reading["captured_at"]).astimezone(
            timezone(timedelta(hours=7))).isoformat()

    def respond(*args, **kwargs):
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(result).encode()
        return response

    client = InspectionClient("http://127.0.0.1:8000/api/v1", "fixture", clock=lambda: 0)
    monkeypatch.setattr(requests, "post", respond)
    if field is not None:
        with pytest.raises(MeasurementUnavailable):
            client.persist_measurement(identifier, uuid4(), reading, tracking_id=track, evidence_deadline=2)
    else:
        assert client.persist_measurement(identifier, uuid4(), reading, tracking_id=track, evidence_deadline=2) == result


def test_same_operation_sample_conflict_persists_fault_once(qr_api, runtime):
    client, _, _, token, _, inspection = begin(qr_api)
    key = uuid4()
    body = sample()
    original = request(client, inspection, token, "measurements", body, key=key)
    checked = request(client, inspection, token, "checks", {"check_type": "WEIGHT", "source": "SIMULATED",
                      "measurement_id": original["measurement_id"], "revision": inspection["revision"]})
    decision = decide(client, damage(client, checked, token), token)
    grant_key = uuid4()
    sort = {"destination": "A", "revision": decision["revision"]}
    request(client, decision, token, "sort-authorization", sort, key=grant_key)
    for _ in range(2):
        request(client, inspection, token, "measurements", body | {"measured_weight_g": "201.000"},
                key=key, status=409)
    assert request(client, inspection, token, "measurements", body, key=key) == original
    identifier = UUID(inspection["id"])
    with runtime.connect() as db:
        assert db.scalar(select(Inspection.operational_status).where(Inspection.id == identifier)) == "HOLD"
        assert db.scalar(select(func.count()).select_from(SystemEvent).where(
            SystemEvent.inspection_id == identifier, SystemEvent.operation_id == key,
            SystemEvent.event_type == "MEASUREMENT_SAMPLE_CONFLICT")) == 1
    replay = request(client, decision, token, "sort-authorization", sort, key=grant_key)
    assert replay["authorization_status"] == "INVALIDATED" and replay["reconciliation_required"]


@pytest.mark.parametrize(("weight", "expected"), [
    ("195.000", "PASS"), ("205.000", "PASS"), ("194.999", "FAIL"), ("205.001", "FAIL"),
])
def test_exact_weight_boundaries(qr_api, weight, expected):
    client, _, _, token, _, inspection = begin(qr_api)
    reading, checked = record_weight(client, inspection, token, weight)
    assert reading["measured_weight_g"] == weight and reading["persisted"] is True
    assert checked["check"]["status"] == expected
    assert checked["check"]["source"] == reading["evidence_source"] == "SIMULATED"
    assert checked["quality_verdict"] == ("REJECT" if expected == "FAIL" else "PENDING")


@pytest.mark.parametrize("value", ["0", "-1", "200.0001", "1e2", "NaN", "Infinity", "1000000000", 200.125])
def test_invalid_measurement_values_never_persist(qr_api, runtime, value):
    client, _, _, token, _, inspection = begin(qr_api, registered=False)
    data = sample(value)
    request(client, inspection, token, "measurements", data, status=422)
    with runtime.connect() as db:
        assert db.scalar(select(WeightMeasurement.id).where(
            WeightMeasurement.inspection_id == UUID(inspection["id"]))) is None


def test_measurement_replay_concurrency_expiry_and_conflict(qr_api, runtime):
    client, _, _, token, _, inspection = begin(qr_api, registered=False)
    measurement = sample()
    original_key = uuid4()
    barrier = Barrier(2, timeout=5)

    def persist(operation):
        barrier.wait()
        return request(client, inspection, token, "measurements", measurement, key=operation)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = [workers.submit(persist, operation) for operation in (original_key, uuid4())]
        before, after = first.result(10), second.result(10)
    assert before == after and before["sample_token"] == measurement["sample_token"]
    assert before["tracking_id"] == UUID(inspection["tracking_id"]).hex
    assert request(client, inspection, token, "measurements", measurement, key=original_key) == before
    expired = sample(captured_at=(datetime.now(UTC) - timedelta(seconds=3)).isoformat())
    assert request(client, inspection, token, "measurements", expired,
                   status=409)["code"] == "MEASUREMENT_OUTSIDE_FRESHNESS_WINDOW"
    assert request(client, inspection, token, "measurements", sample(stable=False),
                   status=409)["code"] == "MEASUREMENT_UNSTABLE"
    fresh = request(client, inspection, token, "measurements", sample("201.125"))
    assert fresh["measurement_id"] != before["measurement_id"]
    changed = measurement | {"measured_weight_g": "199.000"}
    assert request(client, inspection, token, "measurements", changed, key=original_key,
                   status=409)["code"] == "IDEMPOTENCY_CONFLICT"
    assert request(client, inspection, token, "measurements", changed,
                   status=409)["code"] == "MEASUREMENT_SAMPLE_CONFLICT"
    history = client.get(API + f"/inspections/{inspection['id']}", headers=bearer(token)).json()
    assert history["operational_status"] == "HOLD"
    assert {row["measured_weight_g"] for row in history["measurements"]} == {"200.000", "201.125"}
    with runtime.connect() as db:
        assert db.scalar(select(func.count()).select_from(WeightMeasurement).where(
            WeightMeasurement.inspection_id == UUID(inspection["id"]))) == 2


def test_failed_commit_cannot_acknowledge_measurement(qr_api, runtime):
    app, _, _, _, _ = qr_api
    client, _, _, token, _, inspection = begin(qr_api, registered=False)
    key = uuid4()

    def fail(db):
        db.flush()
        db.execute(text("SELECT 1/0"))

    event.listen(app.state.sessions, "before_commit", fail, once=True)
    result = request(client, inspection, token, "measurements", sample(), key=key, status=503)
    assert result["code"] == "DATABASE_UNAVAILABLE" and "persisted" not in result
    with runtime.connect() as db:
        assert db.scalar(select(Operation.operation_id).where(Operation.operation_id == key)) is None
        assert db.scalar(select(WeightMeasurement.id).where(
            WeightMeasurement.inspection_id == UUID(inspection["id"]))) is None


def test_missing_mandatory_evidence_holds_and_camera_failure_preserves_reject(qr_api):
    client, _, _, token, _, inspection = begin(qr_api)
    _, weighted = record_weight(client, inspection, token)
    blocked = decide(client, weighted, token)
    assert (blocked["quality_verdict"], blocked["operational_status"]) == ("INCONCLUSIVE", "HOLD")
    # Recovery is explicit; this second attempt belongs to a new Brain.
    client, _, _, token, _, inspection = begin_with_other_brain(qr_api)
    _, weighted = record_weight(client, inspection, token, "205.001")
    unavailable = damage(client, weighted, token, assessment="UNAVAILABLE")
    assert (unavailable["quality_verdict"], unavailable["operational_status"]) == ("REJECT", "HOLD")


def begin_with_other_brain(qr_api):
    from test_api import machine, seed
    app, client, admin, _, _ = qr_api
    engine = app.state.sessions.kw["bind"]
    brain = seed(engine, "BRAIN")
    token = machine(client, admin, brain)["access_token"]
    return begin((app, client, admin, brain, token))


def test_camera2_damage_and_box_detector(qr_api):
    client, _, _, token, _, inspection = begin(qr_api)
    _, checked = record_weight(client, inspection, token)
    damaged = damage(client, checked, token, assessment="DAMAGED")
    assert damaged["check"]["model_version"] == "offline-camera2-v1"
    assert damaged["check"]["evidence_ref"] == "fixture:camera2"
    final = decide(client, damaged, token, "REJECT")
    assert final["quality_verdict"] == "REJECT" and final["requested_destination"] is None
    business = request(client, final, token, "sort-authorization",
                       {"destination": "B", "revision": final["revision"]})
    assert business["requested_destination"] == "B"

    client, _, _, token, _, other = begin_with_other_brain(qr_api)
    _, checked = record_weight(client, other, token)
    result = damage(client, checked, token, capability="BOX_DETECTOR")
    assert result["check"]["status"] == "UNKNOWN" and result["operational_status"] == "HOLD"


def test_unregistered_qr_rejection_with_weight_not_applicable(qr_api):
    client, _, _, token, _, inspection = begin(qr_api, registered=False)
    rejected = submit(client, token, UUID(inspection["id"]), failure="MALFORMED").json()
    _, evidence = record_weight(client, rejected, token)
    assert evidence["check"]["status"] == "NOT_APPLICABLE"
    final = decide(client, damage(client, evidence, token), token, "REJECT")
    granted = request(client, final, token, "sort-authorization",
                      {"destination": "B", "revision": final["revision"]})
    assert granted["business_authorization_current"] and final["parcel_id"] is None


@pytest.mark.parametrize("outcome", ["matching", "mismatch", "unconfirmed"])
def test_destination_evidence_and_final_state(qr_api, runtime, outcome):
    client, admin, _, token, _, inspected, key, original, grant = authorized(qr_api)
    placement = {"authorization_id": str(key), "revision": grant["revision"], "placement_completed": True}
    if outcome != "unconfirmed":
        placement |= {"destination": "A" if outcome == "matching" else "B", "source": "SIMULATED",
                      "confirmed_at": datetime.now(UTC).isoformat(), "evidence_ref": "fixture:destination"}
    receipt = request(client, inspected, token, "placement", placement)
    assert receipt["requested_destination"] == "A"
    assert receipt["confirmed_destination"] == {"matching": "A", "mismatch": "B", "unconfirmed": None}[outcome]
    assert receipt["operational_status"] == ("COMPLETED" if outcome == "matching" else "HOLD")
    replay = request(client, inspected, token, "sort-authorization", original, key=key)
    assert replay["business_authorization_current"] is False
    request(client, receipt, token, "placement", placement | {"revision": receipt["revision"]}, status=409)
    if outcome == "unconfirmed":
        reconciled = request(client, receipt, admin, "reconcile", {
            "action": "CONFIRM_PLACEMENT", "custody_confirmed": True, "reason": "OBSERVED_PLACEMENT",
            "authorization_id": str(key), "destination": "A", "source": "SIMULATED",
            "evidence_ref": "fixture:operator-observed", "revision": receipt["revision"],
        })
        assert reconciled["confirmation_source"] == "SIMULATED"
        assert reconciled["operational_status"] == "COMPLETED"
    elif outcome == "mismatch":
        assert replay["reconciliation_required"] is True
        aborted = request(client, receipt, admin, "reconcile", {
            "action": "ABORT", "custody_confirmed": True, "reason": "MISMATCH_RECONCILED",
            "revision": receipt["revision"],
        })
        assert aborted["confirmed_destination"] == "B" and aborted["operational_status"] == "ABORTED"
    with runtime.connect() as db:
        assert db.scalar(select(SystemEvent.id).where(
            SystemEvent.event_type == "PLACEMENT_RECORDED", SystemEvent.inspection_id == UUID(inspected["id"]))) is not None


def test_deactivation_reactivation_replay_and_operator_reconciliation(qr_api, runtime):
    client, admin, _, token, parcel, decision, key, original, grant = authorized(qr_api)
    before = client.get(API + f"/inspections/{decision['id']}", headers=bearer(token)).json()
    for status in ("INACTIVE", "ACTIVE"):
        assert mutate(client, f"/parcels/{parcel}/status", admin,
                      {"status": status, "reason": "Offline lifecycle"}).status_code == 200
    replay = request(client, decision, token, "sort-authorization", original, key=key)
    assert replay["authorization_id"] == grant["authorization_id"]
    assert replay["authorization_status"] == "INVALIDATED" and replay["business_authorization_current"] is False
    assert replay["reconciliation_required"] is True
    request(client, decision, token, "placement", {
        "authorization_id": str(key), "revision": before["revision"], "placement_completed": True,
    }, status=409)
    request(client, decision, token, "sort-authorization",
            {"destination": "A", "revision": before["revision"]}, status=409)
    resumed = request(client, decision, admin, "reconcile", {
        "action": "RESUME", "custody_confirmed": True, "reason": "CUSTODY_VERIFIED",
        "revision": before["revision"],
    })
    assert resumed["selected_measurement_id"] is None and resumed["requested_destination"] == "A"
    assert request(client, resumed, token, "checks", {
        "check_type": "WEIGHT", "source": "SIMULATED", "revision": resumed["revision"],
        "measurement_id": before["selected_measurement_id"],
    }, status=409)["code"] == "WEIGHT_REACQUISITION_REQUIRED"
    _, checked = record_weight(client, resumed, token)
    reviewed = decide(client, damage(client, checked, token), token)
    fresh = request(client, reviewed, token, "sort-authorization",
                    {"destination": "A", "revision": reviewed["revision"]})
    assert fresh["authorization_id"] != str(key)
    replay = request(client, decision, token, "sort-authorization", original, key=key)
    assert replay["authorization_status"] == "INVALIDATED" and not replay["business_authorization_current"]
    assert not replay["reconciliation_required"]


def test_restart_reads_only_owned_attempt_and_holds_sort_grant(qr_api):
    client, admin, _, token, _, decision, key, original, grant = authorized(qr_api)
    endpoint = API + "/inspections/unfinished"
    assert client.get(endpoint, headers=bearer(admin)).status_code == 403
    unfinished = client.get(endpoint, headers=bearer(token)).json()
    assert unfinished["id"] == decision["id"] and unfinished["stage"] == "SORT_AUTHORIZED"
    assert unfinished["operational_status"] == "IN_PROGRESS"
    held = request(client, unfinished, token, "hold", {
        "reason": "RESTART_REQUIRES_RECONCILIATION", "revision": grant["revision"],
    })
    assert held["operational_status"] == "HOLD"
    assert client.get(endpoint, headers=bearer(token)).json()["reconciliation_required"] is True
    replay = request(client, decision, token, "sort-authorization", original, key=key)
    assert not replay["business_authorization_current"] and replay["reconciliation_required"]


def test_deactivation_winning_race_prevents_new_authorization(qr_api, runtime):
    from threading import Event

    client, _, _, token, identifier, inspection = begin(qr_api)
    _, checked = record_weight(client, inspection, token)
    reviewed = decide(client, damage(client, checked, token), token)
    waiting = Event()

    def watch(conn, cursor, statement, parameters, context, executemany):
        if "FROM parcels" in statement and "FOR UPDATE" in statement:
            waiting.set()

    with ThreadPoolExecutor(max_workers=1) as workers:
        with runtime.begin() as writer:
            writer.execute(update(Parcel).where(Parcel.public_id == identifier).values(status="INACTIVE"))
            event.listen(runtime, "before_cursor_execute", watch)
            try:
                pending = workers.submit(request, client, reviewed, token, "sort-authorization",
                                         {"destination": "A", "revision": reviewed["revision"]}, status=409)
                assert waiting.wait(timeout=5)
                assert not pending.done()
            finally:
                event.remove(runtime, "before_cursor_execute", watch)
        result = pending.result(timeout=10)
    assert result["code"] == "REGISTRATION_UNAVAILABLE"
    with runtime.connect() as db:
        assert db.scalar(select(Operation.operation_id).where(
            Operation.resource_id == UUID(reviewed["id"]), Operation.authorization_status.is_not(None))) is None


def test_physical_evidence_isolation_at_api(qr_api, runtime):
    client, admin, _, token, _, inspection = begin(qr_api, mode="PHYSICAL", registered=False)
    assert request(client, inspection, token, "measurements", sample(),
                   status=409)["code"] == "MEASUREMENT_PROVENANCE_MISMATCH"
    assert damage(client, inspection, token, status=409)["code"] == "CHECK_PROVENANCE_MISMATCH"
    assert damage(client, inspection, token, source="MODEL", status=409)["code"] == "PHYSICAL_PROGRESSION_DISABLED"
    assert submit(client, token, inspection["id"], source="CAMERA", failure="MALFORMED").json()["code"] == (
        "PHYSICAL_PROGRESSION_DISABLED")
    for suffix, payload in (("decision", {"quality_verdict": "REJECT"}),
                            ("sort-authorization", {"destination": "B"})):
        assert request(client, inspection, token, suffix, payload | {"revision": 0}, status=409)["code"] == (
            "PHYSICAL_PROGRESSION_DISABLED")
    key, identifier = uuid4(), UUID(inspection["id"])
    placement = {
        "authorization_id": str(key), "revision": 0, "placement_completed": True, "destination": "B",
        "source": "SIMULATED", "confirmed_at": datetime.now(UTC).isoformat(), "evidence_ref": "offline-fixture",
    }
    assert request(client, inspection, token, "placement", placement, status=409)["code"] == (
        "DESTINATION_PROVENANCE_MISMATCH")
    assert request(client, inspection, token, "placement", placement | {"source": "SENSOR_CONFIRMED"},
                   status=409)["code"] == "PHYSICAL_PROGRESSION_DISABLED"
    held = request(client, inspection, token, "hold", {"revision": 0, "reason": "OFFLINE_HOLD"})
    recovery = {"revision": held["revision"], "reason": "CUSTODY_VERIFIED", "custody_confirmed": True}
    assert request(client, held, admin, "reconcile", recovery | {"action": "RESUME"}, status=409)["code"] == (
        "PHYSICAL_PROGRESSION_DISABLED")
    assert request(client, held, admin, "reconcile", recovery | {"action": "ABORT"})["operational_status"] == "ABORTED"
    with runtime.connect() as db:
        assert db.scalar(select(Inspection.confirmed_destination).where(Inspection.id == identifier)) is None
        assert db.scalar(select(InspectionCheck.id).where(InspectionCheck.inspection_id == identifier)) is None


@pytest.mark.parametrize(("called", "expired", "mismatch"), [
    (False, True, False), (True, True, False), (True, False, True), (True, False, False),
])
def test_client_ack_cannot_extend_original_deadline(monkeypatch, called, expired, mismatch):
    reading = sample()
    tracking, inspection, operation = uuid4(), uuid4(), uuid4()
    clock = [2.0 if not called else 0.5]
    calls = []

    def respond(url, **kwargs):
        calls.append(kwargs)
        if expired:
            clock[0] = 2.0
        result = requests.Response()
        result.status_code = 200
        result._content = json.dumps({
            **reading, "id": str(inspection), "measurement_id": str(uuid4()),
            "persisted": True, "tracking_id": tracking.hex, "inspection_id": str(inspection), "evidence_mode": "SIMULATED",
            "sample_token": uuid4().hex if mismatch else reading["sample_token"],
        }).encode()
        return result

    monkeypatch.setattr(requests, "post", respond)
    client = InspectionClient("https://api.example.test/api/v1", "test-only", clock=lambda: clock[0])
    if expired or mismatch:
        with pytest.raises(MeasurementUnavailable):
            client.persist_measurement(inspection, operation, reading, tracking_id=tracking, evidence_deadline=2.0)
    else:
        assert client.persist_measurement(
            inspection, operation, reading, tracking_id=tracking, evidence_deadline=2.0,
        )["persisted"] is True
    assert bool(calls) == called
    if called:
        assert calls[0]["timeout"] == 1.5 and calls[0]["allow_redirects"] is False
