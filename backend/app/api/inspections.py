"""Resolve QR identity and freeze the current specification in one transaction."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, StringConstraints, field_serializer, model_validator
from sqlalchemy import func, select

from ..auth import Database, Identity, allow
from ..models import Inspection, InspectionCheck, Parcel, Product, ProductSpecification, SystemEvent
from ..qr_contract import PUBLIC_ID_PATTERN
from ..services.inspection_state import enter_hold, invalidate, require_simulated
from ..schemas import Input, View
from ..services.operations import OperationKey, execute_once

router = APIRouter()
Brain = Annotated[Identity, Depends(allow("BRAIN"))]
QR_ATTEMPT_LIMIT = 3


class QRSubmission(Input):
    public_id: Annotated[str, StringConstraints(pattern=PUBLIC_ID_PATTERN)] | None = None
    failure: Literal["UNREADABLE", "MALFORMED", "CAMERA_UNAVAILABLE"] | None = None
    source: Literal["SIMULATED", "CAMERA"]
    frame_id: UUID | None = None
    revision: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def validate_observation(self):
        if (self.public_id is None) == (self.failure is None):
            raise ValueError("provide either a public ID or a scan failure")
        if (self.failure == "CAMERA_UNAVAILABLE") != (self.frame_id is None):
            raise ValueError("a valid capture requires a distinct frame ID")
        return self


class FrozenSpecification(View):
    id: UUID
    product_id: UUID
    version: int
    expected_weight_g: Decimal
    tolerance_g: Decimal

    @field_serializer("expected_weight_g", "tolerance_g", when_used="json")
    def serialize_grams(self, value: Decimal) -> str:
        return format(value, ".3f")


class QRResult(View):
    id: UUID
    evidence_mode: Literal["SIMULATED", "PHYSICAL"]
    source: Literal["SIMULATED", "CAMERA"]
    public_id: str | None
    qr_status: str
    specification: FrozenSpecification | None
    revision: int
    qr_attempt_count: int
    operational_status: str
    quality_verdict: str
    hold_reason: str | None


def result_for(inspection: Inspection, source: str, status: str, public_id: str | None) -> dict:
    specification = None
    if inspection.specification_id is not None:
        specification = FrozenSpecification(
            id=inspection.specification_id, product_id=inspection.product_id,
            version=inspection.specification_version, expected_weight_g=inspection.expected_weight_g,
            tolerance_g=inspection.tolerance_g,
        )
    return QRResult(
        id=inspection.id, evidence_mode=inspection.evidence_mode, source=source, public_id=public_id,
        qr_status=status, specification=specification, revision=inspection.revision,
        qr_attempt_count=inspection.qr_attempt_count, operational_status=inspection.operational_status,
        quality_verdict=inspection.quality_verdict, hold_reason=inspection.hold_reason,
    ).model_dump(mode="json")


def record_check(db: Database, inspection: Inspection, source: str, status: str, reason: str) -> None:
    db.add(InspectionCheck(inspection_id=inspection.id, check_type="QR", status=status,
                           reason_code=reason, source=source, captured_at=db.scalar(select(func.clock_timestamp()))))


def resolve_observation(
    db: Database, inspection: Inspection, data: QRSubmission, parcel: Parcel | None,
    product: Product | None, bound_id: str | None,
) -> tuple[str, str | None]:
    if inspection.parcel_id is not None:
        outcome = data.failure if data.failure == "CAMERA_UNAVAILABLE" else "IDENTITY_CONFLICT"
        enter_hold(inspection, outcome)
        invalidate(db, inspection, outcome)
        return outcome, bound_id

    if data.failure:
        outcome = data.failure
        if outcome == "CAMERA_UNAVAILABLE":
            enter_hold(inspection, outcome)
            invalidate(db, inspection, outcome)
        elif outcome == "MALFORMED" or inspection.qr_attempt_count >= QR_ATTEMPT_LIMIT:
            inspection.quality_verdict = "REJECT"
            record_check(db, inspection, data.source, "FAIL", outcome)
        return outcome, None

    if parcel is None:
        outcome = "UNKNOWN"
    elif parcel.status != "ACTIVE":
        outcome = "INACTIVE"
    elif product is None or not product.active:
        outcome = "PRODUCT_UNAVAILABLE"
    elif db.scalar(select(Inspection.id).where(
        Inspection.parcel_id == parcel.id, Inspection.id != inspection.id,
        Inspection.operational_status.in_(("IN_PROGRESS", "HOLD")),
    ).limit(1)) is not None:
        outcome = "PARCEL_INSPECTION_ACTIVE"
    else:
        spec = db.scalar(select(ProductSpecification).where(ProductSpecification.product_id == product.id)
                         .order_by(ProductSpecification.version.desc()).limit(1))
        if spec is not None:
            inspection.parcel_id = parcel.id
            inspection.product_id = product.id
            inspection.specification_id = spec.id
            inspection.specification_version = spec.version
            inspection.expected_weight_g = spec.expected_weight_g
            inspection.tolerance_g = spec.tolerance_g
            record_check(db, inspection, data.source, "PASS", "RESOLVED")
            return "RESOLVED", parcel.public_id
        outcome = "SPECIFICATION_MISSING"

    enter_hold(inspection, outcome)
    return outcome, data.public_id


@router.post("/inspections/{id}/resolve-qr", response_model=QRResult)
def resolve_qr(id: UUID, data: QRSubmission, actor: Brain, key: OperationKey, db: Database):
    def resolve():
        parcel = None
        product = None
        if data.public_id is not None:
            parcel = db.scalar(select(Parcel).where(Parcel.public_id == data.public_id).with_for_update())
            if parcel is not None:
                product = db.scalar(select(Product).where(Product.id == parcel.product_id).with_for_update())
        inspection = db.scalar(select(Inspection).where(
            Inspection.id == id, Inspection.brain_id == actor.principal.id,
        ).with_for_update())
        if inspection is None:
            raise HTTPException(404, "INSPECTION_NOT_FOUND")
        if (data.source == "SIMULATED") != (inspection.evidence_mode == "SIMULATED"):
            raise HTTPException(409, "QR_PROVENANCE_MISMATCH")
        require_simulated(inspection)

        observation = data.model_dump(mode="json", exclude={"revision"})
        if data.frame_id is not None:
            prior = db.scalar(select(SystemEvent.details).where(
                SystemEvent.inspection_id == id, SystemEvent.event_type == "QR_ATTEMPT",
                SystemEvent.details["observation"]["frame_id"].astext == str(data.frame_id),
            ).limit(1))
            if prior is not None:
                if prior["observation"] != observation:
                    raise HTTPException(409, "QR_FRAME_CONFLICT")
                return prior["result"]

        bound_id = None
        if inspection.parcel_id is not None:
            bound_id = db.scalar(select(Parcel.public_id).where(Parcel.id == inspection.parcel_id))
            if bound_id == data.public_id:
                return result_for(inspection, data.source, "RESOLVED", bound_id)
        if data.revision is not None and data.revision != inspection.revision:
            raise HTTPException(409, "STALE_INSPECTION_REVISION")
        if inspection.operational_status != "IN_PROGRESS":
            raise HTTPException(409, "INSPECTION_NOT_READY_FOR_QR")
        qr_rejected = (
            inspection.qr_status in ("MALFORMED", "UNREADABLE") and inspection.quality_verdict == "REJECT"
        )
        if qr_rejected and data.failure != "CAMERA_UNAVAILABLE":
            raise HTTPException(409, "QR_ALREADY_DECIDED")

        if data.frame_id is not None:
            inspection.qr_attempt_count += 1
        outcome, public_id = resolve_observation(db, inspection, data, parcel, product, bound_id)
        if bound_id is None and not qr_rejected:
            inspection.qr_status = outcome
        inspection.revision += 1
        inspection.updated_at = db.scalar(select(func.now()))
        result = result_for(inspection, data.source, outcome, public_id)
        db.add(SystemEvent(inspection_id=id, operation_id=key, actor_id=actor.principal.id,
                           event_type="QR_ATTEMPT", severity="WARN" if outcome != "RESOLVED" else "INFO",
                           details={"observation": observation, "result": result}))
        return result

    return execute_once(db, actor.principal.id, key, "resolve-qr",
                        {"id": str(id), **data.model_dump(mode="json")}, resolve)
