"""Operation-bound business authorization and destination reconciliation."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select, update

from ..auth import Database, Human
from ..inspection_contracts import HoldRequest, Placement, Reconcile, SortRequest
from ..models import Operation
from ..services.inspection_state import (
    SORT_ACTION, advance, ensure_open, enter_hold, has_reconciliation, invalidate, lock_inspection,
    log_event, operation_scope, registered, require_simulated, summary,
)
from ..services.operations import OperationKey, audit, execute_once
from .inspections import Brain
from .measurement import assessed_verdict, hold_for_camera2

router = APIRouter()


def operation_for(db: Database, inspection, operation_id: UUID) -> Operation | None:
    return db.scalar(select(Operation).where(*operation_scope(inspection), Operation.operation_id == operation_id)
                     .with_for_update().execution_options(populate_existing=True))


@router.post("/inspections/{id}/sort-authorization")
def sort_authorization(id: UUID, data: SortRequest, actor: Brain, key: OperationKey, db: Database):
    def authorize():
        inspection, parcel, product = lock_inspection(db, id, actor)
        ensure_open(inspection, data.revision)
        require_simulated(inspection)
        if has_reconciliation(db, inspection):
            raise HTTPException(409, "SORT_RECONCILIATION_REQUIRED")
        if inspection.parcel_id is not None and not registered(parcel, product):
            raise HTTPException(409, "REGISTRATION_UNAVAILABLE")
        if inspection.stage != "DECIDED":
            raise HTTPException(409, "SORT_EVIDENCE_INCOMPLETE")
        if assessed_verdict(db, inspection) != inspection.quality_verdict:
            hold_for_camera2(db, inspection, actor, key, "SORT_EVIDENCE_INCOMPLETE")
            return {"id": str(id), "error": "SORT_EVIDENCE_INCOMPLETE"}
        expected = {"PASS": "A", "REJECT": "B"}.get(inspection.quality_verdict)
        if data.destination != expected or inspection.requested_destination not in (None, expected):
            raise HTTPException(409, "SORT_DESTINATION_MISMATCH")
        inspection.requested_destination = expected
        inspection.stage = "SORT_AUTHORIZED"
        advance(db, inspection)
        log_event(db, inspection, actor, key, "SORT_AUTHORIZED",
                  {"authorization_id": str(key), "requested_destination": expected,
                   "evidence_mode": inspection.evidence_mode})
        return {"id": str(id), "authorization_id": str(key), "requested_destination": expected,
                "evidence_mode": inspection.evidence_mode, "revision": inspection.revision,
                "authorization_status": "AUTHORIZED", "invalidation_reason": None,
                "reconciliation_required": False, "business_authorization_current": True}

    def replay(original):
        inspection, parcel, product = lock_inspection(db, id, actor)
        operation = operation_for(db, inspection, key)
        active = (operation.authorization_status == "AUTHORIZED" and inspection.stage == "SORT_AUTHORIZED"
                  and inspection.operational_status == "IN_PROGRESS"
                  and inspection.evidence_mode == "SIMULATED"
                  and inspection.placement_operation_id is None
                  and (inspection.parcel_id is None or registered(parcel, product)))
        if active and assessed_verdict(db, inspection) != inspection.quality_verdict:
            hold_for_camera2(db, inspection, actor, key, "SORT_EVIDENCE_INCOMPLETE")
            db.refresh(operation)
            active = False
        return {**original, "authorization_status": operation.authorization_status,
                "invalidation_reason": operation.invalidation_reason,
                "reconciliation_required": operation.reconciliation_required,
                "business_authorization_current": active}

    result = execute_once(db, actor.principal.id, key, SORT_ACTION,
                        {"id": str(id), **data.model_dump(mode="json")}, authorize, on_replay=replay,
                        operation_fields=lambda result: {} if "error" in result else {"authorization_status": "AUTHORIZED"})
    if "error" in result:
        raise HTTPException(409, result["error"])
    return result


def check_destination_source(inspection, source: str) -> None:
    if (source == "SIMULATED") != (inspection.evidence_mode == "SIMULATED"):
        raise HTTPException(409, "DESTINATION_PROVENANCE_MISMATCH")


def confirm(inspection, destination, source, confirmed_at) -> None:
    inspection.confirmed_destination = destination
    inspection.confirmation_source = source
    inspection.confirmed_at = confirmed_at
    if destination == inspection.requested_destination:
        inspection.operational_status = "COMPLETED"
        inspection.hold_reason = None
        inspection.finished_at = confirmed_at
        inspection.stage = "PLACED"
    else:
        enter_hold(inspection, "DESTINATION_MISMATCH")
        inspection.stage = "PLACEMENT_UNCERTAIN"


@router.post("/inspections/{id}/placement")
def placement(id: UUID, data: Placement, actor: Brain, key: OperationKey, db: Database):
    def report():
        inspection, parcel, product = lock_inspection(db, id, actor)
        ensure_open(inspection, data.revision)
        if data.source is not None:
            check_destination_source(inspection, data.source)
        require_simulated(inspection)
        operation = operation_for(db, inspection, data.authorization_id)
        if (operation is None or operation.authorization_status != "AUTHORIZED"
                or inspection.stage != "SORT_AUTHORIZED" or inspection.placement_operation_id is not None):
            raise HTTPException(409, "PLACEMENT_AUTHORIZATION_INVALID")
        if inspection.parcel_id is not None and not registered(parcel, product):
            raise HTTPException(409, "REGISTRATION_UNAVAILABLE")
        if data.source is not None:
            now = db.scalar(select(func.clock_timestamp()))
            if not operation.completed_at <= data.confirmed_at <= now:
                raise HTTPException(409, "DESTINATION_TIMESTAMP_INVALID")
        inspection.placement_operation_id = operation.operation_id
        if data.source is None:
            enter_hold(inspection, "DESTINATION_UNCONFIRMED")
            inspection.stage = "PLACEMENT_UNCERTAIN"
        else:
            confirm(inspection, data.destination, data.source, data.confirmed_at)
        if inspection.operational_status == "HOLD":
            invalidate(db, inspection, inspection.hold_reason)
        advance(db, inspection)
        log_event(db, inspection, actor, key, "PLACEMENT_RECORDED", {
            **data.model_dump(mode="json"), "requested_destination": inspection.requested_destination,
            "evidence_mode": inspection.evidence_mode, "outcome": inspection.operational_status,
        })
        return summary(inspection)

    return execute_once(db, actor.principal.id, key, "record-placement",
                        {"id": str(id), **data.model_dump(mode="json")}, report)


@router.post("/inspections/{id}/hold")
def hold(id: UUID, data: HoldRequest, actor: Brain, key: OperationKey, db: Database):
    def stop():
        inspection, _, _ = lock_inspection(db, id, actor)
        ensure_open(inspection, data.revision, allow_hold=True)
        enter_hold(inspection, data.reason)
        invalidate(db, inspection, data.reason)
        advance(db, inspection)
        log_event(db, inspection, actor, key, "INSPECTION_HELD", {"reason": data.reason}, severity="WARN")
        return summary(inspection)

    return execute_once(db, actor.principal.id, key, "hold-inspection",
                        {"id": str(id), **data.model_dump(mode="json")}, stop)


@router.post("/inspections/{id}/reconcile")
def reconcile(id: UUID, data: Reconcile, actor: Human, key: OperationKey, db: Database):
    def apply():
        inspection, parcel, product = lock_inspection(db, id, actor)
        ensure_open(inspection, data.revision, allow_hold=True)
        if inspection.operational_status != "HOLD" and not has_reconciliation(db, inspection):
            raise HTTPException(409, "INSPECTION_NOT_RECONCILABLE")
        before = summary(inspection)
        now = db.scalar(select(func.clock_timestamp()))
        operation = None
        if data.action == "RESUME":
            require_simulated(inspection)
            if inspection.confirmed_destination is not None or (
                inspection.parcel_id is not None and not registered(parcel, product)
            ):
                raise HTTPException(409, "INSPECTION_CANNOT_RESUME")
        elif data.action == "CONFIRM_PLACEMENT":
            check_destination_source(inspection, data.source)
            require_simulated(inspection)
            operation = operation_for(db, inspection, data.authorization_id)
            if (operation is None or not operation.reconciliation_required or inspection.confirmed_destination is not None
                    or inspection.requested_destination is None or inspection.placement_operation_id not in (
                        None, operation.operation_id)):
                raise HTTPException(409, "PLACEMENT_NOT_RECONCILABLE")

        # Complete related writes before changing an inspection to its immutable terminal state.
        recorded = log_event(db, inspection, actor, key, "OPERATOR_RECONCILED", data.model_dump(mode="json"))
        recorded.created_at = now
        db.flush()
        invalidate(db, inspection, "OPERATOR_RECONCILIATION")
        mismatch = data.action == "CONFIRM_PLACEMENT" and data.destination != inspection.requested_destination
        db.execute(update(Operation).where(*operation_scope(inspection),
                   Operation.reconciliation_required.is_(True)).values(reconciliation_required=mismatch))

        if data.action == "RESUME":
            inspection.operational_status = "IN_PROGRESS"
            inspection.hold_reason = None
            inspection.stage = "INSPECTING"
            inspection.selected_measurement_id = None
            inspection.placement_operation_id = None
            if inspection.quality_verdict != "REJECT":
                inspection.quality_verdict = "PENDING"
        elif data.action == "CONFIRM_PLACEMENT":
            inspection.placement_operation_id = operation.operation_id
            confirm(inspection, data.destination, data.source, now)
        else:
            inspection.operational_status = "ABORTED"
            inspection.finished_at = now
        inspection.reconciliation_event_id = recorded.id
        advance(db, inspection)
        after = summary(inspection)
        audit(db, actor.principal.id, "INSPECTION_RECONCILED", "INSPECTION", id, data.reason,
              previous=before, current=after)
        return after

    return execute_once(db, actor.principal.id, key, "reconcile-inspection",
                        {"id": str(id), **data.model_dump(mode="json")}, apply)
