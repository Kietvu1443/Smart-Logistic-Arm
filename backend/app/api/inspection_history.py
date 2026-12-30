"""Tracking, inspection history and bounded operational events."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime
from sqlalchemy import select

from ..auth import Database, Human, Identity, authenticate
from ..inspection_contracts import EventSubmission, InspectionStart
from ..models import Inspection, InspectionCheck, SystemEvent, WeightMeasurement
from ..services.inspection_state import (
    ensure_open, find_inspection, has_reconciliation, json_row, lock_inspection, log_event, summary,
)
from ..services.operations import OperationKey, execute_once
from .inspections import Brain, FrozenSpecification
from .measurement import check_view, measurement_view

router = APIRouter()
Authenticated = Annotated[Identity, Depends(authenticate)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]


@router.post("/inspections", status_code=201)
def create_inspection(data: InspectionStart, actor: Brain, key: OperationKey, db: Database):
    def create():
        inspection = Inspection(brain_id=actor.principal.id, **data.model_dump())
        db.add(inspection)
        db.flush()
        log_event(db, inspection, actor, key, "INSPECTION_STARTED", {"evidence_mode": inspection.evidence_mode})
        return summary(inspection)

    return execute_once(db, actor.principal.id, key, "create-inspection", data.model_dump(mode="json"), create)


@router.get("/inspections")
def inspection_history(actor: Human, db: Database, limit: Limit = 50, offset: Offset = 0,
                       parcel_id: UUID | None = None, since: AwareDatetime | None = None,
                       verdict: str | None = None, operational_status: str | None = None):
    query = select(Inspection)
    for column, value in ((Inspection.parcel_id, parcel_id), (Inspection.quality_verdict, verdict),
                          (Inspection.operational_status, operational_status)):
        if value is not None:
            query = query.where(column == value)
    if since is not None:
        query = query.where(Inspection.created_at >= since)
    return [summary(row) for row in db.scalars(
        query.order_by(Inspection.created_at.desc(), Inspection.id).limit(limit).offset(offset)
    )]


@router.get("/inspections/unfinished")
def unfinished_inspection(actor: Brain, db: Database):
    inspection = db.scalar(select(Inspection).where(
        Inspection.brain_id == actor.principal.id, Inspection.operational_status.in_(("IN_PROGRESS", "HOLD")),
    ))
    if inspection is None:
        return None
    return {**summary(inspection), "reconciliation_required": (
        inspection.operational_status == "HOLD" or has_reconciliation(db, inspection)
    )}


@router.get("/inspections/{id}")
def inspection_details(id: UUID, actor: Authenticated, db: Database, limit: Limit = 50, offset: Offset = 0):
    row = find_inspection(db, id, actor)
    spec = None
    if row.specification_id is not None:
        spec = FrozenSpecification(id=row.specification_id, product_id=row.product_id,
                                   version=row.specification_version, expected_weight_g=row.expected_weight_g,
                                   tolerance_g=row.tolerance_g).model_dump(mode="json")
    checks = db.scalars(select(InspectionCheck).where(InspectionCheck.inspection_id == id)
                        .order_by(InspectionCheck.captured_at.desc(), InspectionCheck.id).limit(limit).offset(offset))
    measured = db.scalars(select(WeightMeasurement).where(WeightMeasurement.inspection_id == id)
                          .order_by(WeightMeasurement.captured_at.desc(), WeightMeasurement.id)
                          .limit(limit).offset(offset))
    return {**summary(row), "specification": spec, "checks": [check_view(check) for check in checks],
            "measurements": [measurement_view(sample) for sample in measured]}


@router.get("/inspections/{id}/events")
def inspection_events(id: UUID, actor: Authenticated, db: Database, limit: Limit = 50, offset: Offset = 0):
    find_inspection(db, id, actor)
    return [json_row(row, "id inspection_id operation_id actor_id event_type severity details created_at")
            for row in db.scalars(select(SystemEvent).where(SystemEvent.inspection_id == id)
                                  .order_by(SystemEvent.created_at.desc(), SystemEvent.id).limit(limit).offset(offset))]


@router.post("/inspections/{id}/events", status_code=201)
def record_event(id: UUID, data: EventSubmission, actor: Brain, key: OperationKey, db: Database):
    def record():
        inspection, _, _ = lock_inspection(db, id, actor)
        ensure_open(inspection, allow_hold=True)
        row = log_event(db, inspection, actor, key, data.event_type, {"reason": data.reason})
        db.flush()
        return {"id": str(id), "event_id": str(row.id)}

    return execute_once(db, actor.principal.id, key, "record-inspection-event",
                        {"id": str(id), **data.model_dump(mode="json")}, record)
