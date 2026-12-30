from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, EmailStr, Field, StringConstraints, field_validator

DatabaseId = Annotated[int, Field(gt=0, le=2_147_483_647)]


class RegisterIn(BaseModel):
    company: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)
    ]
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)
    ]
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class ContactIn(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)
    ]
    email: EmailStr
    message: str = Field(min_length=5, max_length=2000)
    website: str = ""


class CompanyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    tax_id: str | None = Field(default=None, max_length=32)
    industry: str | None = Field(default=None, max_length=60)


class BranchCreate(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)
    ]
    city: str = Field(default="", max_length=100)


class ProductCreate(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)
    ]
    sku: str = Field(min_length=1, max_length=60)
    category: str = Field(default="Geral", max_length=80)
    brand: str = Field(default="", max_length=80)
    barcode: str = Field(default="", max_length=80)
    cost: Decimal = Field(default=0, ge=0, le=21474836.47, allow_inf_nan=False)
    price: Decimal = Field(default=0, ge=0, le=21474836.47, allow_inf_nan=False)
    minimum: int = Field(default=0, ge=0, le=1000000)
    initial_quantity: int = Field(default=0, ge=0, le=1000000)
    branch_id: DatabaseId | None = None


class ProductUpdate(BaseModel):
    name: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)
        ]
        | None
    ) = None
    category: str | None = Field(default=None, max_length=80)
    brand: str | None = Field(default=None, max_length=80)
    barcode: str | None = Field(default=None, max_length=80)
    cost: Decimal | None = Field(
        default=None, ge=0, le=21474836.47, allow_inf_nan=False
    )
    price: Decimal | None = Field(
        default=None, ge=0, le=21474836.47, allow_inf_nan=False
    )
    minimum: int | None = Field(default=None, ge=0, le=1000000)
    active: bool | None = None


class StockRequest(BaseModel):
    product_id: DatabaseId
    branch_id: DatabaseId
    delta: int = Field(ge=-1000000, le=1000000)
    note: str = Field(default="", max_length=255)


class ContactUpdate(BaseModel):
    name: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)
        ]
        | None
    ) = None
    tax_id: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=250)
    phone: str | None = Field(default=None, max_length=40)
    kind: str | None = Field(default=None, max_length=20)
    category: str | None = Field(default=None, max_length=80)
    status: str | None = Field(default=None, max_length=20)


class FinanceRequest(BaseModel):
    direction: str
    status: str = "Pago"
    amount: Decimal = Field(gt=0, le=21474836.47, allow_inf_nan=False)
    description: str = Field(min_length=2, max_length=180)
    branch_id: DatabaseId
    category: str = Field(default="Geral", max_length=80)
    due_date: str = Field(default="", max_length=10)

    @field_validator("due_date")
    @classmethod
    def validate_due_date(cls, value: str) -> str:
        if value and date.fromisoformat(value).isoformat() != value:
            raise ValueError("Use uma data válida no formato AAAA-MM-DD.")
        return value


class RecordRequest(BaseModel):
    model_config = {"extra": "allow"}
    # Os campos aceitos dependem do tipo do registro e são filtrados na rota.
    from pydantic import model_validator

    @model_validator(mode="before")
    @classmethod
    def validate_fields(cls, value):
        if not isinstance(value, dict) or any(
            not isinstance(v, (str, int, float)) or v is None for v in value.values()
        ):
            raise ValueError("Os campos devem conter texto ou números.")
        return value


class BasicContact(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)
    ]
    tax_id: str = Field(default="", max_length=32)
    email: str = Field(default="", max_length=250)
    phone: str = Field(default="", max_length=40)
    kind: str = Field(default="Pessoa física", max_length=20)
    category: str = Field(default="Geral", max_length=80)


class SaleItemRequest(BaseModel):
    product_id: DatabaseId
    quantity: int = Field(gt=0, le=100000)


class SaleRequest(BaseModel):
    branch_id: DatabaseId
    customer_id: DatabaseId | None = None
    payment: str = Field(max_length=50)
    items: list[SaleItemRequest] = Field(min_length=1, max_length=100)
