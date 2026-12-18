"""Request validation and explicit response fields for the M2 API."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel, BeforeValidator, ConfigDict, Field, SecretStr, StringConstraints,
    field_validator, model_validator,
)

Role = Literal["ADMIN", "OPERATOR", "BRAIN"]
ParcelStatus = Literal["ACTIVE", "INACTIVE", "RETIRED"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
Username = Annotated[
    str, BeforeValidator(lambda value: value.strip().lower() if isinstance(value, str) else value),
    StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,127}$"),
]
SKU = Annotated[
    str, BeforeValidator(lambda value: value.strip().upper() if isinstance(value, str) else value),
    StringConstraints(min_length=1, max_length=128),
]


def exact_grams(value: object) -> object:
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        raise ValueError("use a decimal string or whole grams")
    if isinstance(value, str) and len(value) > 32:
        raise ValueError("invalid decimal grams")
    return value


Grams = Annotated[
    Decimal, BeforeValidator(exact_grams),
    Field(ge=0, lt=1_000_000_000, allow_inf_nan=False),
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class View(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Login(Input):
    username: Username
    password: Annotated[SecretStr, Field(min_length=1, max_length=128)]


class PrincipalCreate(Input):
    username: Username
    role: Role
    password: Annotated[SecretStr, Field(min_length=12, max_length=128)] | None = None

    @model_validator(mode="after")
    def password_matches_role(self):
        if (self.password is None) != (self.role == "BRAIN"):
            raise ValueError("human accounts require a password")
        return self


class PrincipalView(View):
    id: UUID
    username: str
    role: Role
    enabled: bool
    created_at: datetime


class ReasonInput(Input):
    reason: Reason


class CredentialIssue(ReasonInput):
    principal_id: UUID


class CredentialView(View):
    id: UUID
    principal_id: UUID
    kind: Literal["SESSION", "MACHINE"]
    expires_at: datetime | None
    revoked_at: datetime | None


class TokenView(CredentialView):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class ProductCreate(Input):
    sku: SKU
    name: Name


class ProductChange(ReasonInput):
    name: Name | None = None
    active: bool | None = None

    @model_validator(mode="after")
    def has_change(self):
        if self.name is None and self.active is None:
            raise ValueError("provide a product change")
        return self


class ProductView(View):
    id: UUID
    sku: str
    name: str
    active: bool
    created_at: datetime
    updated_at: datetime


class SpecificationCreate(ReasonInput):
    expected_weight_g: Grams
    tolerance_g: Grams

    @field_validator("expected_weight_g", "tolerance_g")
    @classmethod
    def preserve_scale(cls, value: Decimal) -> Decimal:
        if value.as_tuple().exponent < -3:
            raise ValueError("at most three fractional digits are allowed")
        return value.quantize(Decimal("0.001"))

    @field_validator("expected_weight_g")
    @classmethod
    def positive_weight(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("expected weight must be positive")
        return value


class SpecificationView(View):
    id: UUID
    product_id: UUID
    version: int
    expected_weight_g: Decimal
    tolerance_g: Decimal
    created_by: UUID
    created_at: datetime
    reason: str


class ParcelCreate(Input):
    product_id: UUID


class ParcelChange(ReasonInput):
    status: ParcelStatus


class ParcelReassign(ReasonInput):
    product_id: UUID


class ParcelView(View):
    id: UUID
    public_id: str
    product_id: UUID
    status: ParcelStatus
    created_at: datetime
    updated_at: datetime


class ParcelLookup(View):
    public_id: str
    status: ParcelStatus
    product_name: str
    product_active: bool
    specification_version: int | None
    expected_weight_g: Decimal | None
    tolerance_g: Decimal | None


class AuditView(View):
    id: UUID
    actor_id: UUID
    action: str
    entity_type: str
    entity_id: UUID
    previous_values: dict | None
    new_values: dict | None
    reason: str
    created_at: datetime
