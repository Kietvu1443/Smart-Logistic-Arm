"""Role-protected catalog and parcel administration."""

from secrets import choice
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from ..auth import Admin, Database, Human
from ..models import AuditEvent, Inspection, Parcel, Product, ProductSpecification
from ..qr_contract import PUBLIC_ALPHABET, PUBLIC_ID_PATTERN
from ..services.qr_labels import render_label
from ..schemas import (
    AuditView, ParcelChange, ParcelCreate, ParcelLookup, ParcelReassign, ParcelView, ProductChange,
    ProductCreate, ProductView, SpecificationCreate, SpecificationView,
)
from ..services.operations import OperationKey, audit, execute_once

router = APIRouter()
PublicId = Annotated[str, Path(pattern=PUBLIC_ID_PATTERN)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]


def public_id() -> str:
    return "PKG-" + "".join(choice(PUBLIC_ALPHABET) for _ in range(12))


def product_or_404(db: Database, identifier: UUID, *, lock=False) -> Product:
    statement = select(Product).where(Product.id == identifier)
    product = db.scalar(statement.with_for_update() if lock else statement)
    if product is None:
        raise HTTPException(404, "PRODUCT_NOT_FOUND")
    return product


def parcel_or_404(db: Database, identifier: str, *, lock=False) -> Parcel:
    statement = select(Parcel).where(Parcel.public_id == identifier)
    parcel = db.scalar(statement.with_for_update() if lock else statement)
    if parcel is None:
        raise HTTPException(404, "PARCEL_NOT_FOUND")
    return parcel


@router.get("/products", response_model=list[ProductView])
def products(actor: Human, db: Database, limit: Limit = 50, offset: Offset = 0):
    return db.scalars(select(Product).order_by(Product.sku).limit(limit).offset(offset)).all()


@router.post("/products", response_model=ProductView, status_code=201)
def create_product(data: ProductCreate, actor: Admin, key: OperationKey, db: Database):
    def create():
        item = Product(**data.model_dump())
        db.add(item)
        db.flush()
        view = ProductView.model_validate(item).model_dump(mode="json")
        audit(db, actor.principal.id, "PRODUCT_CREATED", "PRODUCT", item.id,
              "Product created", current=view)
        return view

    return execute_once(db, actor.principal.id, key, "create-product", data.model_dump(), create)


@router.patch("/products/{id}", response_model=ProductView)
def change_product(id: UUID, data: ProductChange, actor: Admin, key: OperationKey, db: Database):
    def change():
        item = product_or_404(db, id, lock=True)
        before = ProductView.model_validate(item).model_dump(mode="json")
        for name, value in data.model_dump(exclude={"reason"}, exclude_none=True).items():
            setattr(item, name, value)
        item.updated_at = db.scalar(select(func.now()))
        after = ProductView.model_validate(item).model_dump(mode="json")
        audit(db, actor.principal.id, "PRODUCT_CHANGED", "PRODUCT", id, data.reason,
              previous=before, current=after)
        return after

    return execute_once(db, actor.principal.id, key, "change-product",
                        {"id": str(id), **data.model_dump(exclude_none=True)}, change)


@router.get("/products/{id}/specifications", response_model=list[SpecificationView])
def specifications(id: UUID, actor: Human, db: Database, limit: Limit = 50, offset: Offset = 0):
    product_or_404(db, id)
    return db.scalars(select(ProductSpecification).where(ProductSpecification.product_id == id)
                      .order_by(ProductSpecification.version.desc()).limit(limit).offset(offset)).all()


@router.post("/products/{id}/specifications", response_model=SpecificationView, status_code=201)
def create_specification(
    id: UUID, data: SpecificationCreate, actor: Admin, key: OperationKey, db: Database,
):
    def create():
        product_or_404(db, id, lock=True)
        previous = db.scalar(select(ProductSpecification).where(ProductSpecification.product_id == id)
                             .order_by(ProductSpecification.version.desc()).limit(1))
        item = ProductSpecification(product_id=id, version=1 if previous is None else previous.version + 1,
                                    created_by=actor.principal.id, **data.model_dump())
        db.add(item)
        db.flush()
        view = SpecificationView.model_validate(item).model_dump(mode="json")
        audit(db, actor.principal.id, "SPECIFICATION_CREATED", "PRODUCT", id, data.reason,
              previous=SpecificationView.model_validate(previous).model_dump(mode="json") if previous else None,
              current=view)
        return view

    return execute_once(db, actor.principal.id, key, "create-specification",
                        {"id": str(id), **data.model_dump(mode="json")}, create)


@router.post("/parcels", response_model=ParcelView, status_code=201)
def register_parcel(data: ParcelCreate, actor: Human, key: OperationKey, db: Database):
    def register():
        product = product_or_404(db, data.product_id, lock=True)
        if not product.active:
            raise HTTPException(409, "PRODUCT_INACTIVE")
        for _ in range(5):
            parcel = db.scalar(insert(Parcel).values(public_id=public_id(), product_id=product.id)
                               .on_conflict_do_nothing(index_elements=[Parcel.public_id]).returning(Parcel))
            if parcel is not None:
                view = ParcelView.model_validate(parcel).model_dump(mode="json")
                audit(db, actor.principal.id, "PARCEL_REGISTERED", "PARCEL", parcel.id,
                      "Parcel registered", current=view)
                return view
        raise HTTPException(409, "PARCEL_IDENTIFIER_COLLISION")

    return execute_once(db, actor.principal.id, key, "register-parcel",
                        data.model_dump(mode="json"), register)


@router.get("/parcels/{public_id}", response_model=ParcelView)
def parcel_by_id(public_id: PublicId, actor: Human, db: Database):
    return parcel_or_404(db, public_id)


@router.get("/parcels/{public_id}/qr.png", response_class=Response,
            responses={200: {"content": {"image/png": {}}}})
def parcel_label(public_id: PublicId, request: Request, actor: Human, db: Database):
    parcel = parcel_or_404(db, public_id)
    return Response(render_label(request.app.state.qr_hostname, parcel.public_id), media_type="image/png",
                    headers={"Content-Disposition": f'inline; filename="{parcel.public_id}-sample.png"',
                             "Cache-Control": "no-store"})


@router.get("/parcels/{public_id}/lookup", response_model=ParcelLookup)
def parcel_lookup(public_id: PublicId, actor: Human, db: Database, response: Response):
    latest_version = (select(func.max(ProductSpecification.version))
                      .where(ProductSpecification.product_id == Product.id)
                      .correlate(Product).scalar_subquery())
    row = db.execute(select(
        Parcel.public_id, Parcel.status, Product.name.label("product_name"),
        Product.active.label("product_active"), ProductSpecification.version.label("specification_version"),
        ProductSpecification.expected_weight_g, ProductSpecification.tolerance_g,
    ).join(Product, Product.id == Parcel.product_id).outerjoin(
        ProductSpecification, (ProductSpecification.product_id == Product.id)
        & (ProductSpecification.version == latest_version),
    ).where(Parcel.public_id == public_id)).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "PARCEL_NOT_FOUND", headers={"Cache-Control": "no-store"})
    response.headers["Cache-Control"] = "no-store"
    return row


@router.post("/parcels/{public_id}/status", response_model=ParcelView)
def change_parcel_status(public_id: PublicId, data: ParcelChange, actor: Admin,
                         key: OperationKey, db: Database):
    def change():
        parcel = parcel_or_404(db, public_id, lock=True)
        if parcel.status == "RETIRED" and data.status != "RETIRED":
            raise HTTPException(409, "PARCEL_RETIRED")
        before = {"status": parcel.status}
        parcel.status = data.status
        parcel.updated_at = db.scalar(select(func.now()))
        audit(db, actor.principal.id, "PARCEL_STATUS_CHANGED", "PARCEL", parcel.id, data.reason,
              previous=before, current={"status": parcel.status})
        return ParcelView.model_validate(parcel).model_dump(mode="json")

    return execute_once(db, actor.principal.id, key, "change-parcel-status",
                        {"public_id": public_id, **data.model_dump()}, change)


@router.post("/parcels/{public_id}/reassign-product", response_model=ParcelView)
def reassign_product(public_id: PublicId, data: ParcelReassign, actor: Admin,
                     key: OperationKey, db: Database):
    def reassign():
        parcel = parcel_or_404(db, public_id, lock=True)
        product = product_or_404(db, data.product_id, lock=True)
        if not product.active:
            raise HTTPException(409, "PRODUCT_INACTIVE")
        unfinished = db.scalar(select(Inspection.id).where(
            Inspection.parcel_id == parcel.id, Inspection.operational_status.in_(("IN_PROGRESS", "HOLD"))
        ).limit(1))
        if unfinished is not None:
            raise HTTPException(409, "PARCEL_INSPECTION_ACTIVE")
        before = {"product_id": str(parcel.product_id)}
        parcel.product_id = product.id
        parcel.updated_at = db.scalar(select(func.now()))
        audit(db, actor.principal.id, "PARCEL_PRODUCT_REASSIGNED", "PARCEL", parcel.id, data.reason,
              previous=before, current={"product_id": str(product.id)})
        return ParcelView.model_validate(parcel).model_dump(mode="json")

    return execute_once(db, actor.principal.id, key, "reassign-parcel-product",
                        {"public_id": public_id, **data.model_dump(mode="json")}, reassign)


@router.get("/audit-events", response_model=list[AuditView])
def audit_events(actor: Admin, db: Database, limit: Limit = 50, offset: Offset = 0):
    return db.scalars(select(AuditEvent).order_by(AuditEvent.created_at.desc(), AuditEvent.id)
                      .limit(limit).offset(offset)).all()
