"""Load and validate insurer policy configuration from JSON."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.insurance import InsurerSummary


class EligibilityPolicy(BaseModel):
    """Configurable eligibility criteria for a plan."""

    model_config = ConfigDict(extra="forbid")

    active: bool
    member_id_prefixes: list[str] = Field(default_factory=list)


class BenefitsPolicy(BaseModel):
    """Configurable benefit and claim calculation parameters."""

    model_config = ConfigDict(extra="forbid")

    covered_service_codes: list[str]
    deductible_remaining: Decimal = Field(ge=0)
    coinsurance_rate: Decimal = Field(ge=0, le=1)
    out_of_pocket_remaining: Decimal = Field(ge=0)
    policy_limit_remaining: Decimal | None = Field(default=None, ge=0)
    allowed_amount_multiplier: Decimal = Field(gt=0, le=1)
    currency: str = Field(min_length=3, max_length=3)
    secondary_payment_rate: Decimal = Field(ge=0, le=1)
    secondary_max_payable: Decimal | None = Field(default=None, ge=0)


class PreAuthorizationPolicy(BaseModel):
    """Service codes requiring prior authorization."""

    model_config = ConfigDict(extra="forbid")

    required_service_codes: list[str]


class InsurerPolicy(BaseModel):
    """Complete configuration for a mock insurer and its plan."""

    model_config = ConfigDict(extra="forbid")

    insurer_id: str
    insurer_name: str
    plan_id: str
    plan_name: str
    data_classification: Literal["simulated_assessment"]
    eligibility: EligibilityPolicy
    benefits: BenefitsPolicy
    pre_authorization: PreAuthorizationPolicy

    def summary(self) -> InsurerSummary:
        return InsurerSummary(
            insurer_id=self.insurer_id,
            insurer_name=self.insurer_name,
            plan_id=self.plan_id,
            plan_name=self.plan_name,
            data_classification=self.data_classification,
        )


class InsurerRegistry:
    """Validated in-memory view of insurer policy configuration."""

    def __init__(self, config_path: Path) -> None:
        with config_path.open(encoding="utf-8") as config_file:
            config = json.load(config_file)
        entries = config.get("insurers")
        if not isinstance(entries, list) or not entries:
            raise ValueError("Insurer configuration must contain a non-empty insurers list")
        policies = [InsurerPolicy.model_validate(entry) for entry in entries]
        self._policies = {policy.insurer_id: policy for policy in policies}
        if len(self._policies) != len(policies):
            raise ValueError("Insurer identifiers must be unique")

    def get(self, insurer_id: str) -> InsurerPolicy | None:
        """Return a policy by identifier, or None when it is not configured."""

        return self._policies.get(insurer_id)

    def list(self) -> list[InsurerSummary]:
        """Return public summaries of all configured insurers."""

        return [policy.summary() for policy in self._policies.values()]
