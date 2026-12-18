"""Shared inspection reads, serialization and lock ordering."""

from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..auth import Identity
from ..models import Inspection, Operation, Parcel, Product, SystemEvent

TERMINAL = ("COMPLETED", "ABORTED")
SORT_ACTION = "sort-authorization"


def inspection_query(id: UUID, actor: Identity):
    query = select(Inspection).where(Inspection.id == id)
    if actor.principal.role == "BRAIN":
        query = query.where(Inspection.brain_id == actor.principal.id)
    return query


def find_inspection(db: Session, id: UUID, actor: Identity) -> Inspection:
    inspection = db.scalar(inspection_query(id, actor))
    if inspection is None:
        raise HTTPException(404, "INSPECTION_NOT_FOUND")
    return inspection


def lock_inspection(db: Session, id: UUID, actor: Identity):
    current = db.execute(inspection_query(id, actor).with_only_columns(Inspection.parcel_id)).one_or_none()
    if current is None:
        raise HTTPException(404, "INSPECTION_NOT_FOUND")
    parcel, product = None, None
    if current.parcel_id is not None:
        parcel = db.scalar(select(Parcel).where(Parcel.id == current.parcel_id).with_for_update())
        if parcel is not None:
            product = db.scalar(select(Product).where(Product.id == parcel.product_id).with_for_update())
    inspection = db.scalar(inspection_query(id, actor).with_for_update().execution_options(populate_existing=True))
    if inspection is None or inspection.parcel_id != current.parcel_id:
        raise HTTPException(409, "INSPECTION_CHANGED_RETRY")
    return inspection, parcel, product


def registered(parcel: Parcel | None, product: Product | None) -> bool:
    return parcel is not None and parcel.status == "ACTIVE" and product is not None and product.active


def require_simulated(inspection: Inspection) -> None:
    if inspection.evidence_mode != "SIMULATED":
        raise HTTPException(409, "PHYSICAL_PROGRESSION_DISABLED")


def ensure_open(inspection: Inspection, revision: int | None = None, *, allow_hold: bool = False):
    if revision is not None and inspection.revision != revision:
        raise HTTPException(409, "STALE_INSPECTION_REVISION")
    if inspection.operational_status in TERMINAL or (inspection.operational_status == "HOLD" and not allow_hold):
        raise HTTPException(409, "INSPECTION_NOT_IN_PROGRESS")


def advance(db: Session, inspection: Inspection) -> None:
    inspection.revision += 1
    inspection.updated_at = db.connection().scalar(select(func.clock_timestamp()))


def enter_hold(inspection: Inspection, reason: str) -> None:
    inspection.operational_status = "HOLD"
    inspection.hold_reason = reason
    if inspection.quality_verdict == "PENDING":
        inspection.quality_verdict = "INCONCLUSIVE"


def operation_scope(inspection: Inspection):
    return (Operation.resource_id == inspection.id, Operation.principal_id == inspection.brain_id,
            Operation.action == SORT_ACTION)


def invalidate(db: Session, inspection: Inspection, reason: str) -> None:
    db.execute(update(Operation).where(*operation_scope(inspection),
               Operation.authorization_status == "AUTHORIZED").values(
                   authorization_status="INVALIDATED", invalidation_reason=reason, reconciliation_required=True,
               ))


def has_reconciliation(db: Session, inspection: Inspection) -> bool:
    return db.scalar(select(Operation.operation_id).where(*operation_scope(inspection),
                     Operation.reconciliation_required.is_(True)).limit(1)) is not None


def log_event(db: Session, inspection: Inspection, actor: Identity, key: UUID,
              kind: str, details: dict, *, severity: str = "INFO") -> SystemEvent:
    row = SystemEvent(inspection_id=inspection.id, actor_id=actor.principal.id, operation_id=key,
                      event_type=kind, severity=severity, details=details)
    db.add(row)
    return row


def json_row(row, names: str) -> dict:
    values = {}
    for name in names.split():
        value = getattr(row, name)
        values[name] = value.isoformat() if isinstance(value, datetime) else str(value) if isinstance(
            value, UUID) else value
    return values


def summary(inspection: Inspection) -> dict:
    return json_row(inspection, "id tracking_id brain_id parcel_id evidence_mode qr_status "
                    "qr_attempt_count selected_measurement_id stage revision quality_verdict "
                    "operational_status requested_destination confirmed_destination placement_operation_id "
                    "confirmation_source confirmed_at hold_reason reconciliation_event_id created_at updated_at finished_at")
