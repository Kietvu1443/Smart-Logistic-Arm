from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from app.models import (
    AuditEvent, Credential, Inspection, InspectionCheck, Operation, Parcel, Principal, Product,
    ProductSpecification, SystemEvent, WeightMeasurement,
)


def add(db, model, **values):
    return db.execute(insert(model).values(**values).returning(model.id)).scalar_one()


def brain(db):
    return add(db, Principal, username=uuid4().hex, role="BRAIN")


def product(db):
    return add(db, Product, sku=uuid4().hex.upper(), name="Box")


def spec_values(product_id, admin_id, **extra):
    return dict(product_id=product_id, created_by=admin_id, version=1,
                expected_weight_g=Decimal("200.125"), tolerance_g=Decimal("0.001"),
                reason="M1 fixture") | extra


def admin(db):
    return add(db, Principal, username=uuid4().hex, role="ADMIN", password_hash="fixture-hash")


def measurement(db, inspection_id, **extra):
    values = dict(
        inspection_id=inspection_id, session_token="1" * 32, scale_cycle_token="2" * 32,
        sample_token="3" * 32, measured_weight_g=Decimal("200.125"), stable=True,
        evidence_source="SIMULATED", captured_at=datetime.now(timezone.utc),
    )
    return add(db, WeightMeasurement, **(values | extra))


def inspection(db, **extra):
    return add(db, Inspection, **(
        dict(brain_id=brain(db), tracking_id=uuid4(), evidence_mode="SIMULATED") | extra
    ))


def rejects(db, sqlstate, statement):
    with pytest.raises(DBAPIError) as error, db.begin_nested():
        statement()
    assert error.value.orig.sqlstate == sqlstate


@pytest.fixture
def catalog(db):
    product_id = product(db)
    values = spec_values(product_id, admin(db))
    specification_id = add(db, ProductSpecification, **values)
    parcel_id = add(db, Parcel, public_id="PKG-0123456789AB", product_id=product_id)
    return {
        "parcel_id": parcel_id, "specification_id": specification_id,
        "product_id": product_id, "specification_version": 1,
        "expected_weight_g": values["expected_weight_g"], "tolerance_g": values["tolerance_g"],
    }


def test_migrated_schema_and_runtime_grants(db):
    tables = set(db.execute(text("""
        SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'
    """)).scalars())
    assert {
        "principals", "credentials", "products", "product_specifications", "parcels",
        "inspections", "weight_measurements", "inspection_checks", "system_events",
        "audit_events", "operations",
    } <= tables
    assert not db.scalar(text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')"))
    assert not db.scalar(text("SELECT has_table_privilege('alembic_version', 'UPDATE')"))


def test_catalog_constraints(db, catalog):
    rejects(db, "23503", lambda: add(db, Parcel, public_id="PKG-0123456789AC", product_id=uuid4()))
    rejects(db, "23505", lambda: add(db, Parcel, public_id="PKG-0123456789AB",
                                     product_id=catalog["product_id"]))
    rejects(db, "23514", lambda: add(db, Parcel, public_id="PKG-O123456789AB",
                                     product_id=catalog["product_id"]))
    rejects(db, "23514", lambda: add(db, Product, sku="lowercase", name="Box"))
    rejects(db, "23505", lambda: add(db, ProductSpecification,
                                     **spec_values(catalog["product_id"], admin(db))))
    rejects(db, "23514", lambda: db.execute(update(Parcel).values(public_id="PKG-0123456789AC")))
    db.execute(update(Parcel).where(Parcel.id == catalog["parcel_id"]).values(status="RETIRED"))
    rejects(db, "23514", lambda: db.execute(update(Parcel).values(status="ACTIVE")))


@pytest.mark.parametrize(("field", "number"), [
    ("expected_weight_g", "0"), ("expected_weight_g", "-1"), ("tolerance_g", "-0.001"),
    ("expected_weight_g", "NaN"), ("expected_weight_g", "Infinity"),
    ("expected_weight_g", "-Infinity"), ("expected_weight_g", "1000000000"),
    ("expected_weight_g", "200.0001"), ("tolerance_g", "0.0000"),
])
def test_grams_reject_invalid_inputs(db, field, number):
    values = spec_values(product(db), admin(db), **{field: Decimal(number)})
    rejects(db, "23514", lambda: add(db, ProductSpecification, **values))


def test_inspection_relationships_and_frozen_snapshot(db, catalog):
    rejects(db, "23503", lambda: inspection(db, **(catalog | {"tolerance_g": Decimal("0.002")})))
    first = inspection(db, **catalog)
    rejects(db, "23505", lambda: inspection(db, **catalog))
    first_brain = db.scalar(select(Inspection.brain_id).where(Inspection.id == first))
    rejects(db, "23505", lambda: inspection(db, brain_id=first_brain))
    rejects(db, "23514", lambda: db.execute(update(Parcel).values(product_id=product(db))))
    rejects(db, "23514", lambda: db.execute(update(Inspection).where(
        Inspection.id == first).values(tolerance_g=Decimal("0.002"))))
    other = inspection(db)
    weight_id = measurement(db, other)
    rejects(db, "23514", lambda: db.execute(update(Inspection).where(
        Inspection.id == first).values(selected_measurement_id=weight_id)))
    source_weight = measurement(db, first)
    db.execute(update(Inspection).where(Inspection.id == first).values(selected_measurement_id=source_weight))
    assert db.scalar(select(WeightMeasurement.measured_weight_g).where(
        WeightMeasurement.id == source_weight)) == Decimal("200.125")
    rejects(db, "23505", lambda: measurement(db, first))
    measurement(db, first, sample_token="4" * 32)


def test_runtime_cannot_rewrite_history(db, catalog):
    inspection_id = inspection(db, **catalog)
    weight_id = measurement(db, inspection_id)
    created_by = admin(db)
    add(db, SystemEvent, event_type="TEST", severity="INFO")
    add(db, AuditEvent, actor_id=created_by, action="TEST", entity_type="PARCEL",
        entity_id=catalog["parcel_id"], reason="M1")
    add(db, InspectionCheck, inspection_id=inspection_id, check_type="WEIGHT",
        status="PASS", reason_code="WITHIN_TOLERANCE", source="SIMULATED",
        measurement_id=weight_id, captured_at=datetime.now(timezone.utc))
    for model in (ProductSpecification, WeightMeasurement, InspectionCheck, SystemEvent, AuditEvent):
        rejects(db, "42501", lambda: db.execute(update(model).values(id=uuid4())))
        rejects(db, "42501", lambda: db.execute(delete(model)))
        rejects(db, "42501", lambda: db.execute(text(f"TRUNCATE {model.__tablename__}")))
    for model in (Inspection, Parcel, Operation):
        rejects(db, "42501", lambda: db.execute(delete(model)))
    target = update(Inspection).where(Inspection.id == inspection_id)
    db.execute(target.values(operational_status="ABORTED", finished_at=func.now()))
    rejects(db, "23514", lambda: db.execute(target.values(stage="CHANGED")))
    rejects(db, "23514", lambda: measurement(db, inspection_id, sample_token="4" * 32))


def test_physical_evidence_cannot_be_substituted(db, catalog):
    inspection_id = inspection(db, evidence_mode="PHYSICAL")
    target = update(Inspection).where(Inspection.id == inspection_id)
    rejects(db, "23514", lambda: db.execute(target.values(**catalog)))
    rejects(db, "23514", lambda: measurement(db, inspection_id))
    rejects(db, "23514", lambda: measurement(db, inspection_id, evidence_source="SENSOR"))
    rejects(db, "23514", lambda: db.execute(target.values(evidence_mode="SIMULATED")))
    principal = db.scalar(select(Inspection.brain_id).where(Inspection.id == inspection_id))
    key = uuid4()
    grant = dict(principal_id=principal, operation_id=key, resource_id=inspection_id,
                 action="sort-authorization", request_digest="digest", response={})
    rejects(db, "23514", lambda: db.execute(insert(Operation).values(**grant, authorization_status="AUTHORIZED")))
    db.execute(insert(Operation).values(**grant))
    for source in ("SIMULATED", "SENSOR_CONFIRMED", "OPERATOR_CONFIRMED"):
        rejects(db, "23514", lambda: db.execute(target.values(confirmed_destination="A", placement_operation_id=key,
            confirmed_at=datetime.now(timezone.utc), confirmation_source=source)))
    assert db.scalar(select(Inspection.confirmed_destination).where(Inspection.id == inspection_id)) is None


def test_offline_insertion_and_selection_keep_simulated_provenance(db, catalog):
    simulated = inspection(db, **catalog)
    physical = inspection(db, evidence_mode="PHYSICAL")
    rejects(db, "23514", lambda: measurement(db, simulated, evidence_source="SENSOR"))
    weight = measurement(db, simulated)
    unstable = measurement(db, simulated, stable=False, sample_token="5" * 32)
    target = update(Inspection).where(Inspection.id == simulated)
    rejects(db, "23514", lambda: db.execute(target.values(selected_measurement_id=unstable)))
    db.execute(target.values(selected_measurement_id=weight))
    for inspection_id, sources in ((physical, ("SIMULATED", "MODEL")), (simulated, ("MODEL",))):
        for source in sources:
            for status in ("PASS", "UNKNOWN", "NOT_APPLICABLE"):
                rejects(db, "23514", lambda: add(db, InspectionCheck, inspection_id=inspection_id,
                    check_type="DAMAGE", source=source, status=status, reason_code="FIXTURE",
                    captured_at=datetime.now(timezone.utc)))


def test_invalidation_is_terminal_and_original_operation_result_survives(db, catalog):
    inspection_id = inspection(db, **catalog, quality_verdict="REJECT")
    principal = db.scalar(select(Inspection.brain_id).where(Inspection.id == inspection_id))
    op_id = uuid4()
    original = {"destination": "B"}
    operation = dict(principal_id=principal, resource_id=inspection_id, action="sort-authorization",
                     authorization_status="AUTHORIZED", request_digest="digest", response=original)
    db.execute(insert(Operation).values(**operation, operation_id=op_id))
    target = update(Parcel).where(Parcel.id == catalog["parcel_id"])
    db.execute(target.values(status="INACTIVE"))
    rejects(db, "23514", lambda: db.execute(insert(Operation).values(**operation, operation_id=uuid4())))
    db.execute(target.values(status="ACTIVE"))
    key = (Operation.principal_id == principal, Operation.operation_id == op_id)
    assert db.execute(select(Operation.authorization_status, Operation.response,
                             Operation.reconciliation_required).where(*key)).one() == (
                                 "INVALIDATED", original, True)
    rejects(db, "23514", lambda: db.execute(update(Operation).where(*key).values(
        authorization_status="AUTHORIZED", invalidation_reason=None, reconciliation_required=False)))
    rejects(db, "23514", lambda: db.execute(update(Operation).where(*key).values(response={})))
    rejects(db, "23505", lambda: db.execute(insert(Operation).values(**operation, operation_id=op_id)))


def test_concurrent_registration_and_specification_versions(runtime):
    with runtime.begin() as db:
        product_id, admin_id = product(db), admin(db)
    # Encode a random suffix without Crockford's excluded characters.
    public_id = "PKG-" + uuid4().hex[:12].upper()
    start = Barrier(2, timeout=10)

    def register():
        try:
            with runtime.begin() as db:
                start.wait()
                add(db, Parcel, public_id=public_id, product_id=product_id)
            return "committed"
        except DBAPIError as error:
            return error.orig.sqlstate

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [workers.submit(register) for _ in range(2)]
        assert sorted(result.result(timeout=15) for result in results) == ["23505", "committed"]

    start = Barrier(2, timeout=10)

    def publish():
        with runtime.begin() as db:
            start.wait()
            db.execute(select(Product.id).where(Product.id == product_id).with_for_update())
            current = db.scalar(select(func.max(ProductSpecification.version)).where(
                ProductSpecification.product_id == product_id))
            add(db, ProductSpecification,
                **spec_values(product_id, admin_id, version=(current or 0) + 1))

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [workers.submit(publish) for _ in range(2)]
        for result in results:
            result.result(timeout=15)
    with runtime.connect() as db:
        assert db.scalars(select(ProductSpecification.version).where(
            ProductSpecification.product_id == product_id
        ).order_by(ProductSpecification.version)).all() == [1, 2]
        assert db.scalar(select(func.count()).select_from(Parcel).where(Parcel.public_id == public_id)) == 1


def test_credentials_keep_distinct_hashes_and_principal_reference(db):
    principal = admin(db)
    session = dict(kind="SESSION", credential_hash="hashed-fixture",
                   expires_at=datetime.now(timezone.utc))
    add(db, Credential, principal_id=principal, **session)
    rejects(db, "23505", lambda: add(db, Credential, principal_id=principal, **session))
    rejects(db, "23503", lambda: add(db, Credential, principal_id=uuid4(),
                                     **(session | {"credential_hash": "different-fixture"})))
