"""Pydantic models for eligibility, benefits, and authorization rules."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EligibilityRequest(BaseModel):
    """Identity and service date used to check plan eligibility."""

    model_config = ConfigDict(str_strip_whitespace=True)

    member_id: str = Field(min_length=1, max_length=100)
    service_date: date | None = None


class EligibilityResponse(BaseModel):
    """Eligibility result derived from the configured insurer policy."""

    insurer_id: str
    plan_id: str
    member_id: str
    eligible: bool
    status: str
    data_classification: Literal["simulated_assessment"] = "simulated_assessment"


class BenefitsResponse(BaseModel):
    """Configured benefit schedule returned by a mock insurer."""

    insurer_id: str
    plan_id: str
    covered_service_codes: list[str]
    deductible_remaining: Decimal
    coinsurance_rate: Decimal
    out_of_pocket_remaining: Decimal
    policy_limit_remaining: Decimal | None = None
    currency: str
    allowed_amount_multiplier: Decimal = Decimal("1")
    secondary_payment_rate: Decimal = Decimal("1")
    secondary_max_payable: Decimal | None = None
    data_classification: Literal["simulated_assessment"] = "simulated_assessment"


class PreAuthorizationRulesResponse(BaseModel):
    """Services requiring pre-authorization under the selected plan."""

    insurer_id: str
    plan_id: str
    required_service_codes: list[str]
    data_classification: Literal["simulated_assessment"] = "simulated_assessment"


class PreAuthorizationRequest(BaseModel):
    """Simulated authorization request backed by documented clinical evidence."""

    model_config = ConfigDict(str_strip_whitespace=True)

    member_id: str = Field(min_length=1, max_length=100)
    service_code: str = Field(min_length=1, max_length=50)
    procedure_codes: list[str] = Field(default_factory=list, max_length=20)
    requested_amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    diagnosis: str | None = Field(default=None, max_length=1000)
    medical_findings: list[str] = Field(default_factory=list, max_length=20)
    currency: str = Field(pattern="^INR$")


class PreAuthorizationResponse(BaseModel):
    """Clearly identified assessment-simulator response; not real coverage."""

    request_id: str
    insurer_id: str
    plan_id: str
    status: Literal["approved", "denied", "pending", "needs_info"]
    service_code: str
    procedure_codes: list[str]
    requested_amount: Decimal
    currency: str
    missing_information: list[str] = Field(default_factory=list)
    simulated: Literal[True] = True
    disclaimer: str


class HealthResponse(BaseModel):
    """Basic service liveness response."""

    status: str
    service: str


class InsurerSummary(BaseModel):
    """Public identifiers and plan names for configured mock insurers."""

    insurer_id: str
    insurer_name: str
    plan_id: str
    plan_name: str
    data_classification: Literal["simulated_assessment"]
