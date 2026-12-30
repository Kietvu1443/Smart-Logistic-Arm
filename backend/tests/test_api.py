from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier, Event
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, func, insert, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.api import catalog
from app.auth import LoginLimiter, passwords, token_hash
from app.config import database_url
from app.main import create_app
from app.models import AuditEvent, Credential, Inspection, Operation, Parcel, Principal, Product, ProductSpecification

PASSWORD = "test-only correct password"
API = "/api/v1"


@pytest.fixture
def api(runtime):
    clock = [0]
    sessions = sessionmaker(runtime)
    app = create_app(sessions=sessions, login_limiter=LoginLimiter(clock=lambda: clock[0]))
    with TestClient(app) as client:
        yield client, sessions, clock


def seed(runtime, role, *, enabled=True):
    with runtime.begin() as db:
        return db.scalar(insert(Principal).values(
            username=uuid4().hex, role=role, enabled=enabled,
            password_hash=None if role == "BRAIN" else passwords.hash(PASSWORD),
        ).returning(Principal.id))


def username(runtime, principal):
    with runtime.connect() as db:
        return db.scalar(select(Principal.username).where(Principal.id == principal))


def login(client, name, password=PASSWORD, **kwargs):
    return client.post(API + "/auth/login", json={"username": name, "password": password}, **kwargs)


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def token_for(client, runtime, role):
    principal = seed(runtime, role)
    response = login(client, username(runtime, principal))
    assert response.status_code == 200, response.json()
    assert response.headers["Cache-Control"] == "no-store"
    return principal, response.json()


def mutate(client, path, token, data, *, key=None, method="POST"):
    return client.request(method, API + path, headers={
        **bearer(token), "Idempotency-Key": str(key or uuid4()),
    }, json=data)


def product(client, token):
    sku = uuid4().hex.upper()
    result = mutate(client, "/products", token, {"sku": sku, "name": "Box"})
    assert result.status_code == 201, result.json()
    return result.json()


def machine(client, admin_token, principal):
    response = client.post(API + "/admin/credentials", headers=bearer(admin_token),
                           json={"principal_id": str(principal), "reason": "Brain test"})
    assert response.status_code == 201, response.json()
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def test_health_and_independent_authentication(api, runtime):
    client, _, _ = api
    assert client.get(API + "/health/live").json() == {"status": "ok"}
    assert client.get(API + "/health/ready").json() == {"status": "ready"}
    assert client.get(API + "/products").status_code == 401

    admin_id, administrator = token_for(client, runtime, "ADMIN")
    operator_id, operator = token_for(client, runtime, "OPERATOR")
    assert admin_id != operator_id
    assert administrator["access_token"] != operator["access_token"]
    for grant in (administrator, operator):
        assert client.get(API + "/products", headers=bearer(grant["access_token"])).status_code == 200
    with runtime.connect() as db:
        credential = db.execute(select(Credential.kind, Credential.expires_at, Credential.credential_hash)
                                .where(Credential.id == UUID(operator["id"]))).one()
        encoded = db.scalar(select(Principal.password_hash).where(Principal.id == operator_id))
    assert credential.kind == "SESSION"
    assert credential.expires_at is not None
    assert credential.credential_hash == token_hash(operator["access_token"])
    assert encoded.startswith("$argon2id$")
    assert passwords.verify(encoded, PASSWORD)
    assert "password_hash" not in operator and "credential_hash" not in operator
    assert client.post(API + "/auth/logout", headers=bearer(operator["access_token"])).status_code == 204
    assert client.get(API + "/products", headers=bearer(operator["access_token"])).status_code == 401


def test_login_limits_normalized_accounts_and_client_ip(api, runtime):
    client, _, clock = api
    identifier = seed(runtime, "OPERATOR")
    name = username(runtime, identifier)
    for _ in range(5):
        result = login(client, f" {name.upper()} ", "wrong password")
        assert result.status_code == 401
    blocked = login(client, name)
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0

    for _ in range(15):
        assert login(client, uuid4().hex, "wrong").status_code == 401
    assert login(client, uuid4().hex, "wrong").status_code == 429
    clock[0] = 61
    assert login(client, name).status_code == 200


def test_expired_and_revoked_credentials_and_replay(api, runtime):
    client, _, _ = api
    _, administrator = token_for(client, runtime, "ADMIN")
    _, operator = token_for(client, runtime, "OPERATOR")
    admin_token, operator_token = administrator["access_token"], operator["access_token"]
    item = product(client, admin_token)
    key = uuid4()
    data = {"product_id": item["id"]}
    assert mutate(client, "/parcels", operator_token, data, key=key).status_code == 201
    revoke = mutate(client, f"/admin/credentials/{operator['id']}/revoke", admin_token,
                    {"reason": "Session withdrawn"})
    assert revoke.status_code == 200 and revoke.json()["revoked_at"]
    assert mutate(client, "/parcels", operator_token, data, key=key).status_code == 401

    brain = seed(runtime, "BRAIN")
    machine_grant = machine(client, admin_token, brain)
    machine_token = machine_grant["access_token"]
    assert client.get(API + "/products", headers=bearer(machine_token)).status_code == 403
    assert mutate(client, f"/admin/credentials/{machine_grant['id']}/revoke", admin_token,
                  {"reason": "Brain token withdrawn"}).status_code == 200
    assert client.get(API + "/products", headers=bearer(machine_token)).status_code == 401

    expiring = login(client, username(runtime, seed(runtime, "OPERATOR"))).json()
    with runtime.begin() as db:
        db.execute(update(Credential).where(Credential.id == UUID(expiring["id"]))
                   .values(expires_at=func.now() - text("interval '1 second'")))
    assert client.get(API + "/products", headers=bearer(expiring["access_token"])).status_code == 401


@pytest.mark.parametrize("role", ["OPERATOR", "BRAIN"])
def test_deactivation_is_atomic_and_disables_all_credentials(api, runtime, role):
    client, _, _ = api
    admin_token = token_for(client, runtime, "ADMIN")[1]["access_token"]
    principal = seed(runtime, role)
    name = username(runtime, principal)
    grants = [
        (machine(client, admin_token, principal) if role == "BRAIN" else login(client, name).json())
        for _ in range(2)
    ]
    assert mutate(client, f"/admin/principals/{principal}/deactivate", admin_token,
                  {"reason": "Account disabled"}).json()["enabled"] is False
    for grant in grants:
        assert client.get(API + "/products", headers=bearer(grant["access_token"])).status_code == 401
    with runtime.connect() as db:
        assert db.scalar(select(Principal.enabled).where(Principal.id == principal)) is False
        assert all(db.scalars(select(Credential.revoked_at).where(Credential.principal_id == principal)).all())
    disabled = login(client, f" {name.upper()} ")
    assert disabled.status_code == 401
    assert disabled.json() == login(client, uuid4().hex, "wrong").json()


def test_role_boundaries_machine_kind_and_secret_free_administration(api, runtime, caplog):
    client, _, _ = api
    admin_id, administrator = token_for(client, runtime, "ADMIN")
    operator_id, operator = token_for(client, runtime, "OPERATOR")
    admin_token, operator_token = administrator["access_token"], operator["access_token"]
    item = product(client, admin_token)
    brain = seed(runtime, "BRAIN")
    grant = machine(client, admin_token, brain)
    assert grant["kind"] == "MACHINE"
    assert grant["access_token"].startswith("bm_") and operator_token.startswith("hs_")
    assert login(client, username(runtime, brain)).status_code == 401
    assert client.post(API + "/auth/logout", headers=bearer(grant["access_token"])).status_code == 403
    assert client.get(API + "/products", headers=bearer("hs_" + grant["access_token"][3:])).status_code == 401
    assert client.post(API + "/admin/credentials", headers=bearer(admin_token), json={
        "principal_id": str(operator_id), "reason": "wrong kind",
    }).status_code == 409
    assert client.post(API + "/admin/credentials", headers=bearer(operator_token), json={
        "principal_id": str(brain), "reason": "forbidden",
    }).status_code == 403
    body = {"expected_weight_g": "200.125", "tolerance_g": "0.001", "reason": "initial"}
    for token in (operator_token, grant["access_token"]):
        assert mutate(client, f"/products/{item['id']}/specifications", token, body).status_code == 403
        assert client.get(API + "/audit-events", headers=bearer(token)).status_code == 403
        assert mutate(client, f"/admin/principals/{admin_id}/deactivate", token,
                      {"reason": "forbidden"}).status_code == 403
    assert client.get(API + f"/products/{item['id']}/specifications", headers=bearer(admin_token)).json() == []

    name = uuid4().hex
    new_password = "distinct test-only API password"
    body = {"username": name, "role": "OPERATOR", "password": new_password}
    key = uuid4()
    created = mutate(client, "/admin/principals", admin_token, body, key=key)
    assert created.status_code == 201
    assert created.json() == mutate(client, "/admin/principals", admin_token, body, key=key).json()
    assert mutate(client, "/admin/principals", admin_token,
                  body | {"password": "different test password"}, key=key).status_code == 409
    assert login(client, name, new_password).status_code == 200
    malformed = mutate(client, "/admin/principals", admin_token,
                       body | {"role": "BRAIN"})
    assert malformed.status_code == 422
    audit_records = client.get(API + "/audit-events", headers=bearer(admin_token))
    assert audit_records.status_code == 200
    with runtime.connect() as db:
        ledger = db.execute(select(Operation.response, Operation.request_digest).where(
            Operation.operation_id == key)).one()
    for secret in (new_password, admin_token, operator_token, grant["access_token"]):
        assert secret not in created.text + malformed.text + audit_records.text + str(ledger) + caplog.text
    assert "password_hash" not in audit_records.text and "credential_hash" not in audit_records.text


def test_concurrent_idempotency_and_specification_versions(api, runtime):
    client, _, _ = api
    admin_id, administrator = token_for(client, runtime, "ADMIN")
    admin_token = administrator["access_token"]
    item = product(client, admin_token)
    path = f"/products/{item['id']}/specifications"
    body = {"expected_weight_g": "200.125", "tolerance_g": "0.001", "reason": "Initial"}
    key = uuid4()

    def submit_together(keys, bodies):
        start = Barrier(2, timeout=10)

        def submit(operation_key, payload):
            start.wait()
            return mutate(client, path, admin_token, payload, key=operation_key)

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = [workers.submit(submit, op, payload) for op, payload in zip(keys, bodies)]
            return [result.result(timeout=15) for result in results]

    replies = submit_together([key, key], [body, body])
    assert [reply.status_code for reply in replies] == [201, 201]
    assert replies[0].json() == replies[1].json()
    assert mutate(client, path, admin_token, body | {"tolerance_g": "0.002"}, key=key).status_code == 409
    replies = submit_together([uuid4(), uuid4()], [body | {"reason": "Second"},
                                                   body | {"reason": "Third"}])
    assert sorted(reply.json()["version"] for reply in replies) == [2, 3]
    assert mutate(client, path, admin_token, body | {"tolerance_g": "0.0001"}).status_code == 422
    with runtime.connect() as db:
        audits = db.scalars(select(AuditEvent.new_values)
                            .where(AuditEvent.actor_id == admin_id,
                                   AuditEvent.action == "SPECIFICATION_CREATED")).all()
    assert sorted(row["version"] for row in audits) == [1, 2, 3]
    returned = client.get(API + path, headers=bearer(admin_token)).json()
    assert [row["version"] for row in returned] == [3, 2, 1]
    assert returned[-1]["expected_weight_g"] == "200.125"


def test_parcel_identity_collision_replay_and_status(api, runtime, monkeypatch):
    client, _, _ = api
    admin_token = token_for(client, runtime, "ADMIN")[1]["access_token"]
    operator_token = token_for(client, runtime, "OPERATOR")[1]["access_token"]
    item = product(client, admin_token)
    existing = mutate(client, "/parcels", operator_token, {"product_id": item["id"]}).json()
    fresh = catalog.public_id()
    candidates = iter((existing["public_id"], fresh))
    monkeypatch.setattr(catalog, "public_id", lambda: next(candidates))
    key = uuid4()
    body = {"product_id": item["id"]}
    first = mutate(client, "/parcels", operator_token, body, key=key)
    assert first.status_code == 201 and first.json()["public_id"] == fresh
    assert mutate(client, "/parcels", operator_token, body, key=key).json() == first.json()
    state = f"/parcels/{fresh}/status"
    assert mutate(client, state, operator_token, {"status": "INACTIVE", "reason": "hold"}).status_code == 403
    for status in ("INACTIVE", "ACTIVE", "RETIRED"):
        assert mutate(client, state, admin_token, {"status": status, "reason": "change"}).json()["status"] == status
    assert mutate(client, state, admin_token, {"status": "ACTIVE", "reason": "invalid"}).status_code == 409
    assert client.get(API + f"/parcels/{fresh}", headers=bearer(operator_token)).json()["status"] == "RETIRED"

    changed = mutate(client, f"/products/{item['id']}", admin_token,
                     {"active": False, "reason": "catalog closure"}, method="PATCH")
    assert changed.status_code == 200 and changed.json()["active"] is False
    assert mutate(client, "/parcels", operator_token, body).status_code == 409


def test_product_correction_serializes_with_association_and_preserves_history(api, runtime):
    client, _, _ = api
    admin_token = token_for(client, runtime, "ADMIN")[1]["access_token"]
    old, new = product(client, admin_token), product(client, admin_token)
    specification = mutate(client, f"/products/{old['id']}/specifications", admin_token, {
        "expected_weight_g": "200.125", "tolerance_g": "0.001", "reason": "initial",
    }).json()
    parcel = mutate(client, "/parcels", admin_token, {"product_id": old["id"]}).json()
    path = f"/parcels/{parcel['public_id']}/reassign-product"
    body = {"product_id": new["id"], "reason": "Catalog correction"}
    brain = seed(runtime, "BRAIN")
    lock_query = Event()

    def before_execute(connection, cursor, statement, parameters, context, executemany):
        if "FROM parcels" in statement and "public_id" in statement and "FOR UPDATE" in statement:
            lock_query.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with runtime.begin() as db:
            db.execute(select(Parcel.id).where(Parcel.id == UUID(parcel["id"])).with_for_update())
            inspection = db.scalar(insert(Inspection).values(
                tracking_id=uuid4(), brain_id=brain, evidence_mode="SIMULATED",
                parcel_id=UUID(parcel["id"]), product_id=UUID(old["id"]),
                specification_id=UUID(specification["id"]), specification_version=1,
                expected_weight_g=Decimal("200.125"), tolerance_g=Decimal("0.001"),
            ).returning(Inspection.id))
            event.listen(runtime, "before_cursor_execute", before_execute)
            try:
                pending = pool.submit(mutate, client, path, admin_token, body)
                assert lock_query.wait(timeout=5)
                assert not pending.done()
            finally:
                event.remove(runtime, "before_cursor_execute", before_execute)
        result = pending.result(timeout=10)
    assert result.status_code == 409
    assert result.json()["code"] == "PARCEL_INSPECTION_ACTIVE"

    with runtime.begin() as db:
        db.execute(update(Inspection).where(Inspection.id == inspection)
                   .values(operational_status="ABORTED", finished_at=func.now()))
    assert mutate(client, path, admin_token, body).json()["product_id"] == new["id"]
    with runtime.connect() as db:
        assert db.scalar(select(Inspection.product_id).where(Inspection.id == inspection)) == UUID(old["id"])
        audit = db.execute(select(AuditEvent.previous_values, AuditEvent.new_values).where(
            AuditEvent.entity_id == UUID(parcel["id"]), AuditEvent.action == "PARCEL_PRODUCT_REASSIGNED",
        )).one()
        assert audit == ({"product_id": old["id"]}, {"product_id": new["id"]})


def test_failed_commit_has_no_success_acknowledgment_or_ledger(api, runtime):
    client, sessions, _ = api
    admin_id, administrator = token_for(client, runtime, "ADMIN")
    admin_token = administrator["access_token"]
    key, sku = uuid4(), uuid4().hex.upper()
    probe = "m2_probe_" + uuid4().hex
    owner = create_engine(database_url(test=True, migrate=True), hide_parameters=True)

    def fail_at_commit(db):
        db.flush()
        db.execute(text(f"INSERT INTO {probe}.child VALUES (1)"))

    with owner.begin() as db:
        assert db.scalar(text("SELECT current_database()")) == "kilo_arm_test"
        db.execute(text(f"CREATE SCHEMA {probe}"))
        db.execute(text(f"CREATE TABLE {probe}.parent (id int PRIMARY KEY)"))
        db.execute(text(f"CREATE TABLE {probe}.child (parent int REFERENCES "
                        f"{probe}.parent DEFERRABLE INITIALLY DEFERRED)"))
        db.execute(text(f"GRANT USAGE ON SCHEMA {probe} TO kilo_runtime"))
        db.execute(text(f"GRANT INSERT ON {probe}.child TO kilo_runtime"))
    try:
        event.listen(sessions, "before_commit", fail_at_commit, once=True)
        result = mutate(client, "/products", admin_token, {"sku": sku, "name": "Box"}, key=key)
    finally:
        with owner.begin() as db:
            db.execute(text(f"DROP SCHEMA {probe} CASCADE"))
        owner.dispose()
    assert result.status_code == 409
    assert result.json() == {"code": "DATABASE_CONFLICT", "operation_id": str(key)}
    with runtime.connect() as db:
        assert db.scalar(select(Product.id).where(Product.sku == sku)) is None
        assert db.scalar(select(Operation.operation_id).where(Operation.operation_id == key)) is None
        assert db.scalar(select(AuditEvent.id).where(AuditEvent.actor_id == admin_id)) is None
    assert mutate(client, "/products", admin_token, {"sku": sku, "name": "Box"}, key=key).status_code == 201


def test_database_outage_is_redacted_and_liveness_stays_available():
    def unavailable():
        raise OperationalError("SELECT", {"password": "test-only internal value"}, Exception("internal"))

    with TestClient(create_app(sessions=unavailable)) as client:
        assert client.get(API + "/health/live").status_code == 200
        response = client.get(API + "/health/ready")
        assert response.status_code == 503
        assert response.json() == {"code": "DATABASE_UNAVAILABLE"}
