"""Phase 5A persistence models. Alembic owns schema changes."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint,
    Index, Integer, String, Text, UniqueConstraint, Uuid, func, text,
)
from sqlalchemy.dialects.postgresql import DOMAIN, JSONB, NUMERIC
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


# An unconstrained numeric base lets PostgreSQL reject excess scale before rounding.
grams = DOMAIN("grams_12_3", NUMERIC(), create_type=False)
timestamp = DateTime(timezone=True)
unfinished = text("operational_status IN ('IN_PROGRESS', 'HOLD')")


class Principal(Base):
    __tablename__ = "principals"
    __table_args__ = (
        CheckConstraint("role IN ('ADMIN', 'OPERATOR', 'BRAIN')", name="principal_role"),
        CheckConstraint("username <> '' AND username = lower(btrim(username))",
                        name="principal_username"),
        CheckConstraint("(role = 'BRAIN') = (password_hash IS NULL)", name="principal_password"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(String(128), unique=True)
    role: Mapped[str]
    enabled: Mapped[bool] = mapped_column(server_default=text("true"))
    password_hash: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())


class Credential(Base):
    __tablename__ = "credentials"
    __table_args__ = (
        CheckConstraint("kind IN ('SESSION', 'MACHINE')", name="credential_kind"),
        CheckConstraint("kind <> 'SESSION' OR expires_at IS NOT NULL", name="session_expiry"),
        Index("ix_credentials_principal", "principal_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"))
    kind: Mapped[str]
    credential_hash: Mapped[str] = mapped_column(unique=True)
    expires_at: Mapped[datetime | None] = mapped_column(timestamp)
    revoked_at: Mapped[datetime | None] = mapped_column(timestamp)
    created_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("sku <> '' AND sku = upper(btrim(sku))", name="normalized_sku"),
        CheckConstraint("btrim(name) <> ''", name="product_name"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    sku: Mapped[str] = mapped_column(String(128), unique=True)
    name: Mapped[str]
    active: Mapped[bool] = mapped_column(server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())


class ProductSpecification(Base):
    __tablename__ = "product_specifications"
    __table_args__ = (
        UniqueConstraint("product_id", "version", name="uq_specification_version"),
        UniqueConstraint("id", "product_id", "version", "expected_weight_g", "tolerance_g",
                         name="uq_specification_snapshot"),
        CheckConstraint("version > 0 AND expected_weight_g > 0 AND tolerance_g >= 0",
                        name="valid_specification"),
        CheckConstraint("btrim(reason) <> ''", name="specification_reason"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    version: Mapped[int]
    expected_weight_g: Mapped[Decimal] = mapped_column(grams)
    tolerance_g: Mapped[Decimal] = mapped_column(grams)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"))
    created_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())
    reason: Mapped[str] = mapped_column(Text)


class Parcel(Base):
    __tablename__ = "parcels"
    __table_args__ = (
        CheckConstraint("public_id ~ '^PKG-[0-9A-HJKMNP-TV-Z]{12}$'", name="parcel_public_id"),
        CheckConstraint("status IN ('ACTIVE', 'INACTIVE', 'RETIRED')", name="parcel_status"),
        Index("ix_parcels_product", "product_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    public_id: Mapped[str] = mapped_column(String(16), unique=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    status: Mapped[str] = mapped_column(server_default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())


class Inspection(Base):
    __tablename__ = "inspections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["specification_id", "product_id", "specification_version",
             "expected_weight_g", "tolerance_g"],
            ["product_specifications.id", "product_specifications.product_id",
             "product_specifications.version", "product_specifications.expected_weight_g",
             "product_specifications.tolerance_g"], match="FULL", name="fk_frozen_specification",
        ),
        ForeignKeyConstraint(
            ["id", "selected_measurement_id"],
            ["weight_measurements.inspection_id", "weight_measurements.id"],
            use_alter=True, name="fk_inspection_selected_measurement",
        ),
        ForeignKeyConstraint(
            ["brain_id", "placement_operation_id", "id"],
            ["operations.principal_id", "operations.operation_id", "operations.resource_id"],
            use_alter=True, name="fk_inspection_placement_operation",
        ),
        CheckConstraint("(parcel_id IS NULL) = (specification_id IS NULL)", name="bound_specification"),
        CheckConstraint("evidence_mode IN ('SIMULATED', 'PHYSICAL')", name="evidence_mode"),
        CheckConstraint("qr_attempt_count >= 0 AND revision >= 0", name="inspection_counters"),
        CheckConstraint("operational_status IN ('IN_PROGRESS', 'HOLD', 'COMPLETED', 'ABORTED')",
                        name="operational_status"),
        CheckConstraint("quality_verdict IN ('PENDING', 'PASS', 'REJECT', 'INCONCLUSIVE')",
                        name="quality_verdict"),
        CheckConstraint("requested_destination IN ('A', 'B')", name="requested_destination"),
        CheckConstraint("confirmed_destination IN ('A', 'B')", name="confirmed_destination"),
        CheckConstraint(
            "(confirmed_destination IS NULL AND confirmed_at IS NULL AND confirmation_source IS NULL)"
            " OR (confirmed_destination IS NOT NULL AND confirmed_at IS NOT NULL"
            " AND placement_operation_id IS NOT NULL AND confirmation_source IS NOT NULL"
            " AND ((evidence_mode = 'SIMULATED' AND confirmation_source = 'SIMULATED')"
            " OR (evidence_mode = 'PHYSICAL' AND confirmation_source IN"
            " ('SENSOR_CONFIRMED', 'OPERATOR_CONFIRMED'))))", name="destination_evidence",
        ),
        CheckConstraint("(operational_status IN ('COMPLETED', 'ABORTED')) = (finished_at IS NOT NULL)",
                        name="inspection_finish_time"),
        CheckConstraint(
            "operational_status <> 'COMPLETED' OR (requested_destination IS NOT NULL"
            " AND confirmed_destination IS NOT NULL AND requested_destination = confirmed_destination"
            " AND quality_verdict IN ('PASS', 'REJECT'))", name="completion_destination",
        ),
        Index("uq_unfinished_parcel", "parcel_id", unique=True, postgresql_where=unfinished),
        Index("uq_unfinished_brain", "brain_id", unique=True, postgresql_where=unfinished),
        Index("ix_inspections_parcel_history", "parcel_id", text("created_at DESC")),
        Index("ix_inspections_work_queue", "operational_status", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tracking_id: Mapped[UUID] = mapped_column(unique=True)
    brain_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"))
    parcel_id: Mapped[UUID | None] = mapped_column(ForeignKey("parcels.id"))
    qr_status: Mapped[str] = mapped_column(server_default="PENDING")
    qr_attempt_count: Mapped[int] = mapped_column(server_default="0")
    evidence_mode: Mapped[str]
    product_id: Mapped[UUID | None]
    specification_id: Mapped[UUID | None]
    specification_version: Mapped[int | None]
    expected_weight_g: Mapped[Decimal | None] = mapped_column(grams)
    tolerance_g: Mapped[Decimal | None] = mapped_column(grams)
    selected_measurement_id: Mapped[UUID | None]
    stage: Mapped[str] = mapped_column(server_default="TRACKED")
    operational_status: Mapped[str] = mapped_column(server_default="IN_PROGRESS")
    revision: Mapped[int] = mapped_column(server_default="0")
    quality_verdict: Mapped[str] = mapped_column(server_default="PENDING")
    requested_destination: Mapped[str | None]
    confirmed_destination: Mapped[str | None]
    placement_operation_id: Mapped[UUID | None]
    confirmation_source: Mapped[str | None]
    confirmed_at: Mapped[datetime | None] = mapped_column(timestamp)
    hold_reason: Mapped[str | None]
    reconciliation_event_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("system_events.id", use_alter=True, name="fk_reconciliation_event"),
    )
    created_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(timestamp)


class WeightMeasurement(Base):
    __tablename__ = "weight_measurements"
    __table_args__ = (
        UniqueConstraint("inspection_id", "id", name="uq_inspection_measurement"),
        UniqueConstraint("inspection_id", "session_token", "scale_cycle_token", "sample_token",
                         name="uq_firmware_sample"),
        CheckConstraint(
            "session_token ~ '^[0-9a-f]{32}$' AND scale_cycle_token ~ '^[0-9a-f]{32}$'"
            " AND sample_token ~ '^[0-9a-f]{32}$'", name="firmware_tokens",
        ),
        CheckConstraint("measured_weight_g >= 0", name="nonnegative_measurement"),
        CheckConstraint("evidence_source IN ('SIMULATED', 'SENSOR')", name="measurement_source"),
        Index("ix_measurements_history", "inspection_id", "captured_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    inspection_id: Mapped[UUID] = mapped_column(ForeignKey("inspections.id"))
    session_token: Mapped[str] = mapped_column(String(32))
    scale_cycle_token: Mapped[str] = mapped_column(String(32))
    sample_token: Mapped[str] = mapped_column(String(32))
    measured_weight_g: Mapped[Decimal] = mapped_column(grams)
    stable: Mapped[bool]
    evidence_source: Mapped[str]
    captured_at: Mapped[datetime] = mapped_column(timestamp)
    persisted_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())


class InspectionCheck(Base):
    __tablename__ = "inspection_checks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["inspection_id", "measurement_id"],
            ["weight_measurements.inspection_id", "weight_measurements.id"],
            name="fk_check_measurement",
        ),
        CheckConstraint("check_type IN ('QR', 'WEIGHT', 'DAMAGE')", name="check_type"),
        CheckConstraint("status IN ('PASS', 'FAIL', 'UNKNOWN', 'NOT_APPLICABLE')", name="check_status"),
        CheckConstraint(
            "source = 'SIMULATED' OR (check_type = 'WEIGHT' AND source = 'SENSOR')"
            " OR (check_type = 'QR' AND source = 'CAMERA')"
            " OR (check_type = 'DAMAGE' AND source IN ('MODEL', 'OPERATOR'))",
            name="check_provenance",
        ),
        CheckConstraint(
            "(measurement_id IS NULL OR check_type = 'WEIGHT')"
            " AND (check_type <> 'WEIGHT' OR status NOT IN ('PASS', 'FAIL')"
            " OR measurement_id IS NOT NULL)", name="evaluated_weight_measurement",
        ),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="check_confidence"),
        Index("ix_checks_history", "inspection_id", "captured_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    inspection_id: Mapped[UUID] = mapped_column(ForeignKey("inspections.id"))
    check_type: Mapped[str]
    status: Mapped[str]
    reason_code: Mapped[str]
    source: Mapped[str]
    measurement_id: Mapped[UUID | None]
    confidence: Mapped[Decimal | None] = mapped_column(NUMERIC())
    model_version: Mapped[str | None]
    evidence_ref: Mapped[str | None]
    details: Mapped[dict] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))
    captured_at: Mapped[datetime] = mapped_column(timestamp)


class SystemEvent(Base):
    __tablename__ = "system_events"
    __table_args__ = (
        CheckConstraint("jsonb_typeof(details) = 'object' AND octet_length(details::text) <= 16384",
                        name="bounded_event_details"),
        Index("ix_events_history", "inspection_id", "event_type", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    inspection_id: Mapped[UUID | None] = mapped_column(ForeignKey("inspections.id"))
    operation_id: Mapped[UUID | None]
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("principals.id"))
    event_type: Mapped[str]
    severity: Mapped[str]
    details: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint("btrim(reason) <> ''", name="audit_reason"),
        Index("ix_audit_entity", "entity_type", "entity_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"))
    action: Mapped[str]
    entity_type: Mapped[str]
    entity_id: Mapped[UUID]
    previous_values: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    new_values: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())


class Operation(Base):
    __tablename__ = "operations"
    __table_args__ = (
        UniqueConstraint("principal_id", "operation_id", "resource_id",
                         name="uq_operation_resource"),
        CheckConstraint(
            "(authorization_status IS NULL AND invalidation_reason IS NULL"
            " AND NOT reconciliation_required) OR"
            " (authorization_status = 'AUTHORIZED' AND resource_id IS NOT NULL"
            " AND invalidation_reason IS NULL AND NOT reconciliation_required) OR"
            " (authorization_status = 'INVALIDATED' AND resource_id IS NOT NULL"
            " AND invalidation_reason IS NOT NULL)", name="operation_authorization_state",
        ),
        Index("ix_outstanding_authorization", "resource_id",
              postgresql_where=text("authorization_status = 'AUTHORIZED'")),
    )

    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), primary_key=True)
    operation_id: Mapped[UUID] = mapped_column(primary_key=True)
    action: Mapped[str]
    request_digest: Mapped[str]
    resource_id: Mapped[UUID | None] = mapped_column(Uuid)
    response: Mapped[dict] = mapped_column(JSONB)
    completed_at: Mapped[datetime] = mapped_column(timestamp, server_default=func.now())
    authorization_status: Mapped[str | None]
    invalidation_reason: Mapped[str | None]
    reconciliation_required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
