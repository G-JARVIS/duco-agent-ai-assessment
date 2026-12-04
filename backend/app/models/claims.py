"""Pydantic request and response models for claims coordination."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PrimaryClaimRequest(BaseModel):
    """Data submitted to a primary insurer for adjudication."""

    model_config = ConfigDict(str_strip_whitespace=True)

    member_id: str = Field(min_length=1, max_length=100)
    service_code: str = Field(min_length=1, max_length=50)
    service_date: date
    billed_amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    diagnosis_codes: list[str] = Field(default_factory=list, max_length=30)
    idempotency_key: str | None = Field(default=None, max_length=128)
    currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")

    @field_validator("service_code")
    @classmethod
    def normalize_service_code(cls, value: str) -> str:
        return value.upper()

    @field_validator("diagnosis_codes")
    @classmethod
    def normalize_diagnosis_codes(cls, values: list[str]) -> list[str]:
        return [value.strip().upper() for value in values if value.strip()]


class SecondaryClaimRequest(BaseModel):
    """Reference to the primary EOB and member identity for secondary adjudication."""

    model_config = ConfigDict(str_strip_whitespace=True)

    primary_claim_id: str = Field(min_length=1, max_length=36)
    member_id: str = Field(min_length=1, max_length=100)
    idempotency_key: str | None = Field(default=None, max_length=128)
    currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")


class ClaimAdjudicationResponse(BaseModel):
    """Adjudication result persisted for later EOB retrieval."""

    claim_id: str
    insurer_id: str
    plan_id: str
    claim_type: str
    status: str
    billed_amount: Decimal
    allowed_amount: Decimal
    payer_paid: Decimal
    patient_responsibility: Decimal
    reason_codes: list[str]
    processed_at: datetime
    currency: str = "INR"
    primary_claim_id: str | None = None
    data_classification: Literal["simulated_assessment"] = "simulated_assessment"


class ExplanationOfBenefitsResponse(BaseModel):
    """EOB summary for a previously submitted claim."""

    claim_id: str
    insurer_id: str
    plan_id: str
    claim_type: str
    status: str
    billed_amount: Decimal
    allowed_amount: Decimal
    payer_paid: Decimal
    patient_responsibility: Decimal
    reason_codes: list[str]
    processed_at: datetime
    currency: str = "INR"
    primary_claim_id: str | None = None
    data_classification: Literal["simulated_assessment"] = "simulated_assessment"


class ErrorResponse(BaseModel):
    """Consistent API error envelope."""

    error: dict[str, str]
