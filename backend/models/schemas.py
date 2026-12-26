"""Validated Pydantic models for WorkFlow Voice APIs."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

BusinessType = Literal["retail", "dairy", "pharmacy", "hardware", "wholesale", "services", "other"]


class SignupRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)
    business_name: str = Field(..., min_length=2, max_length=140)
    email: str = Field(..., min_length=5, max_length=160)
    phone: str = Field(..., min_length=7, max_length=20)
    password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)
    business_type: BusinessType = "retail"


class LoginRequest(BaseModel):
    identifier: str = Field(..., min_length=3, max_length=160, description="Email or phone number")
    password: str = Field(..., min_length=1, max_length=128)
    remember_me: bool = False


class ForgotPasswordRequest(BaseModel):
    identifier: str = Field(..., min_length=3, max_length=160)


class ResetPasswordRequest(BaseModel):
    token: str = Field(..., min_length=10, max_length=200)
    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)


class BusinessCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=140)
    business_type: BusinessType = "retail"
    currency: str = Field(default="INR", min_length=3, max_length=5)
    preferred_language: str = Field(default="en-IN", max_length=20)
    address: str = Field(default="", max_length=300)


class StarterProduct(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    unit: str = Field(default="unit", max_length=30)
    unit_price: float = Field(default=0, ge=0)
    cost_price: float = Field(default=0, ge=0)
    stock_qty: float = Field(default=0, ge=0)
    reorder_level: float = Field(default=5, ge=0)
    category: str = Field(default="General", max_length=60)
    batch_number: str = Field(default="", max_length=60)
    expiry_date: str = Field(default="", max_length=20)
    is_service: bool = False


class StarterCustomer(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    phone: str = Field(default="", max_length=20)
    balance_due: float = Field(default=0, ge=0)
    daily_supply_item: str = Field(default="", max_length=120)
    daily_supply_qty: float = Field(default=0, ge=0)


class SetupWizardRequest(BaseModel):
    business_type: BusinessType
    name: str = Field(..., min_length=2, max_length=140)
    currency: str = Field(default="INR", min_length=3, max_length=5)
    preferred_language: str = Field(default="en-IN", max_length=20)
    address: str = Field(default="", max_length=300)
    products: List[StarterProduct] = Field(default_factory=list)
    customers: List[StarterCustomer] = Field(default_factory=list)


class ProductRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    sku: str = Field(default="", max_length=60)
    category: str = Field(default="General", max_length=60)
    unit: str = Field(default="unit", max_length=30)
    unit_price: float = Field(default=0, ge=0)
    cost_price: float = Field(default=0, ge=0)
    stock_qty: float = Field(default=0, ge=0)
    reorder_level: float = Field(default=5, ge=0)
    batch_number: str = Field(default="", max_length=60)
    expiry_date: str = Field(default="", max_length=20)
    is_service: bool = False


class ProductUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    category: Optional[str] = None
    unit: Optional[str] = None
    unit_price: Optional[float] = Field(default=None, ge=0)
    cost_price: Optional[float] = Field(default=None, ge=0)
    stock_qty: Optional[float] = Field(default=None, ge=0)
    reorder_level: Optional[float] = Field(default=None, ge=0)
    batch_number: Optional[str] = None
    expiry_date: Optional[str] = None


class CustomerRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    phone: str = Field(default="", max_length=30)
    email: str = Field(default="", max_length=160)
    address: str = Field(default="", max_length=250)
    balance_due: float = Field(default=0, ge=0)
    daily_supply_item: str = Field(default="", max_length=120)
    daily_supply_qty: float = Field(default=0, ge=0)
    monthly_billing_rate: float = Field(default=0, ge=0)
    notes: str = Field(default="", max_length=400)


class CustomerUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    phone: Optional[str] = Field(default=None, max_length=30)
    email: Optional[str] = Field(default=None, max_length=160)
    address: Optional[str] = Field(default=None, max_length=250)
    daily_supply_item: Optional[str] = Field(default=None, max_length=120)
    daily_supply_qty: Optional[float] = Field(default=None, ge=0)
    monthly_billing_rate: Optional[float] = Field(default=None, ge=0)
    notes: Optional[str] = Field(default=None, max_length=400)


class TransactionRequest(BaseModel):
    tx_type: Literal["sale", "purchase", "payment", "expense", "inventory_adjust", "dairy_supply", "service_invoice"]
    amount: Optional[float] = Field(default=None, ge=0)
    paid_amount: Optional[float] = Field(default=None, ge=0)
    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    product_id: Optional[int] = None
    product_name: Optional[str] = None
    quantity: float = Field(default=0, ge=0)
    unit: str = Field(default="", max_length=30)
    unit_price: Optional[float] = Field(default=None, ge=0)
    payment_method: str = Field(default="cash", max_length=30)
    category: str = Field(default="", max_length=60)
    description: str = Field(default="", max_length=300)
    tx_date: Optional[str] = None
    idempotency_key: Optional[str] = Field(default=None, max_length=120)

    @field_validator("payment_method")
    @classmethod
    def clean_payment_method(cls, value: str) -> str:
        return value.strip().lower() or "cash"


class DairySupplyRequest(BaseModel):
    customer_id: int
    product_id: Optional[int] = None
    product_name: Optional[str] = None
    quantity: float = Field(..., gt=0)
    supply_date: Optional[str] = None
    idempotency_key: Optional[str] = None


class ServiceBookingRequest(BaseModel):
    customer_id: Optional[int] = None
    client_name: str = Field(..., min_length=1, max_length=120)
    service_name: str = Field(..., min_length=1, max_length=140)
    scheduled_date: str
    scheduled_time: str = "10:00"
    amount: float = Field(default=0, ge=0)
    notes: str = ""


class ReorderStatusRequest(BaseModel):
    status: Literal["open", "ordered", "received", "dismissed"]


class VoiceCommandRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=1000)
    session_id: Optional[int] = None
    idempotency_key: Optional[str] = Field(default=None, max_length=120)
    confirmed: bool = False
    confirmation_action: Optional[Dict[str, Any]] = None
    source: Literal["voice", "text"] = "voice"
    preferred_lang: Optional[Literal["auto", "en", "hi", "hinglish"]] = "auto"


class DeleteConfirmRequest(BaseModel):
    confirm: bool = Field(..., description="Must be explicitly true to authorize deletion.")


class TaskCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)


class TaskUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=1000)
    status: Optional[Literal["pending", "completed"]] = None
