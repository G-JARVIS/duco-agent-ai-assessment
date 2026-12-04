"""Deterministic INR claim calculations and their auditable input/output types."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.services.coinsurance_service import CoinsuranceService
from app.services.deductible_service import DeductibleService

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def money(value: Decimal) -> Decimal:
    """Round INR to paise using round-half-up."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _decimal(value: Decimal | str | int, field_name: str) -> Decimal:
    if isinstance(value, float):
        raise TypeError(f"{field_name} must be Decimal, str, or int; floats are not accepted")
    result = Decimal(value) if isinstance(value, int) else Decimal(str(value))
    if not result.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return result


@dataclass(frozen=True)
class Adjustment:
    """An explicit reduction from the provider's billed amount."""

    code: str
    amount: Decimal

    def __post_init__(self) -> None:
        value = money(_decimal(self.amount, "adjustment amount"))
        if value < ZERO:
            raise ValueError("adjustment amount cannot be negative")
        object.__setattr__(self, "amount", value)


@dataclass(frozen=True)
class Claim:
    """Claim input; exclusions remain member responsibility, adjustments are write-offs."""

    claim_id: str
    patient_id: str
    service_code: str
    billed_amount: Decimal
    exclusions: tuple[Adjustment, ...] = ()
    adjustments: tuple[Adjustment, ...] = ()

    def __post_init__(self) -> None:
        if not self.claim_id.strip() or not self.patient_id.strip():
            raise ValueError("claim_id and patient_id are required")
        if not self.service_code.strip():
            raise ValueError("service_code is required")
        billed = money(_decimal(self.billed_amount, "billed_amount"))
        if billed <= ZERO:
            raise ValueError("billed_amount must be greater than zero")
        object.__setattr__(self, "billed_amount", billed)
        object.__setattr__(self, "service_code", self.service_code.strip().upper())
        total_reductions = sum(
            (item.amount for item in self.exclusions + self.adjustments), ZERO
        )
        if total_reductions > billed:
            raise ValueError("exclusions and adjustments cannot exceed billed_amount")


@dataclass(frozen=True)
class PlanRules:
    """One configurable policy schedule; None for required fields means incomplete."""

    policy_id: str
    covered_service_codes: frozenset[str] | None
    deductible_remaining: Decimal | None
    coinsurance_rate: Decimal | None
    policy_limit_remaining: Decimal | None = None
    out_of_pocket_remaining: Decimal | None = None
    secondary_max_payable: Decimal | None = None
    secondary_payment_rate: Decimal | None = None

    def __post_init__(self) -> None:
        if not self.policy_id.strip():
            raise ValueError("policy_id is required")
        if self.covered_service_codes is not None:
            object.__setattr__(
                self,
                "covered_service_codes",
                frozenset(code.strip().upper() for code in self.covered_service_codes),
            )
        for field_name in (
            "deductible_remaining",
            "policy_limit_remaining",
            "out_of_pocket_remaining",
            "secondary_max_payable",
        ):
            value = getattr(self, field_name)
            if value is not None:
                value = money(_decimal(value, field_name))
                if value < ZERO:
                    raise ValueError(f"{field_name} cannot be negative")
                object.__setattr__(self, field_name, value)
        if self.coinsurance_rate is not None:
            rate = _decimal(self.coinsurance_rate, "coinsurance_rate")
            if rate < 0 or rate > 1:
                raise ValueError("coinsurance_rate must be between 0 and 1")
            object.__setattr__(self, "coinsurance_rate", rate)
        if self.secondary_payment_rate is not None:
            rate = _decimal(self.secondary_payment_rate, "secondary_payment_rate")
            if rate < 0 or rate > 1:
                raise ValueError("secondary_payment_rate must be between 0 and 1")
            object.__setattr__(self, "secondary_payment_rate", rate)

    def missing_details(self) -> list[str]:
        missing = []
        if self.covered_service_codes is None:
            missing.append("covered_service_codes")
        if self.deductible_remaining is None:
            missing.append("deductible_remaining")
        if self.coinsurance_rate is None:
            missing.append("coinsurance_rate")
        return missing


@dataclass(frozen=True)
class PatientCoverage:
    """Configured primary and optional spouse-dependent secondary coverage."""

    primary_policy: PlanRules | None
    secondary_policy: PlanRules | None = None
    secondary_enabled: bool = False
    primary_role: str = "employee"
    secondary_role: str = "spouse_dependent"


@dataclass(frozen=True)
class LedgerEntry:
    sequence: int
    stage: str
    description: str
    amount: Decimal
    balance_after: Decimal
    policy_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "stage": self.stage,
            "description": self.description,
            "amount": str(money(self.amount)),
            "balance_after": str(money(self.balance_after)),
            "policy_id": self.policy_id,
        }


@dataclass(frozen=True)
class EOB:
    """Explanation of a single payer's adjudication."""

    claim_id: str
    patient_id: str
    service_code: str
    payer_role: str
    policy_id: str
    billed_amount: Decimal
    eligible_expense: Decimal
    allowed_amount: Decimal
    deductible_applied: Decimal
    coinsurance: Decimal
    payer_payment: Decimal
    patient_responsibility_after_payment: Decimal
    ledger: tuple[LedgerEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        amount_fields = (
            "billed_amount",
            "eligible_expense",
            "allowed_amount",
            "deductible_applied",
            "coinsurance",
            "payer_payment",
            "patient_responsibility_after_payment",
        )
        result: dict[str, Any] = {
            "claim_id": self.claim_id,
            "patient_id": self.patient_id,
            "service_code": self.service_code,
            "payer_role": self.payer_role,
            "policy_id": self.policy_id,
            "currency": "INR",
        }
        result.update(
            {name: str(money(getattr(self, name))) for name in amount_fields}
        )
        result["ledger"] = [entry.to_dict() for entry in self.ledger]
        return result


@dataclass(frozen=True)
class FinancialBreakdown:
    """Combined claim result for the primary and secondary plans."""

    claim_id: str
    patient_id: str
    status: str
    billed_amount: Decimal
    eligible_expense: Decimal
    exclusions: Decimal
    adjustments: Decimal
    primary_payment: Decimal
    secondary_payment: Decimal
    final_out_of_pocket: Decimal
    primary_eob: EOB | None
    secondary_eob: EOB | None
    ledger: tuple[LedgerEntry, ...]
    review_reasons: tuple[str, ...] = ()
    duplicate_of: str | None = None

    def to_dict(self) -> dict[str, Any]:
        amount_fields = (
            "billed_amount",
            "eligible_expense",
            "exclusions",
            "adjustments",
            "primary_payment",
            "secondary_payment",
            "final_out_of_pocket",
        )
        result: dict[str, Any] = {
            "claim_id": self.claim_id,
            "patient_id": self.patient_id,
            "status": self.status,
            "currency": "INR",
        }
        result.update(
            {name: str(money(getattr(self, name))) for name in amount_fields}
        )
        result.update(
            {
                "primary_eob": self.primary_eob.to_dict() if self.primary_eob else None,
                "secondary_eob": (
                    self.secondary_eob.to_dict() if self.secondary_eob else None
                ),
                "ledger": [entry.to_dict() for entry in self.ledger],
                "review_reasons": list(self.review_reasons),
                "duplicate_of": self.duplicate_of,
            }
        )
        return result


@dataclass(frozen=True)
class PrimaryCalculation:
    eligible_expense: Decimal
    allowed_amount: Decimal
    deductible_applied: Decimal
    deductible_remaining: Decimal
    coinsurance: Decimal
    payment: Decimal
    policy_limit_remaining: Decimal | None
    out_of_pocket_remaining: Decimal | None
    ledger: tuple[LedgerEntry, ...]


@dataclass(frozen=True)
class SecondaryCalculation:
    allowed_amount: Decimal
    deductible_applied: Decimal
    deductible_remaining: Decimal
    coinsurance: Decimal
    payment: Decimal
    policy_limit_remaining: Decimal | None
    ledger: tuple[LedgerEntry, ...]


class FinancialEngine:
    """Pure calculations; state updates and claim ordering belong to COBEngine."""

    @staticmethod
    def eligible_expense(claim: Claim) -> tuple[Decimal, Decimal, Decimal, list[LedgerEntry]]:
        exclusions = money(sum((item.amount for item in claim.exclusions), ZERO))
        adjustments = money(sum((item.amount for item in claim.adjustments), ZERO))
        eligible = money(claim.billed_amount - exclusions - adjustments)
        balance = claim.billed_amount
        entries = [
            LedgerEntry(1, "billed", "Provider billed amount", claim.billed_amount, balance)
        ]
        sequence = 2
        for item in claim.adjustments:
            balance = money(balance - item.amount)
            entries.append(
                LedgerEntry(
                    sequence,
                    "adjustment",
                    f"Provider adjustment/write-off: {item.code}",
                    item.amount,
                    balance,
                )
            )
            sequence += 1
        for item in claim.exclusions:
            balance = money(balance - item.amount)
            entries.append(
                LedgerEntry(
                    sequence,
                    "exclusion",
                    f"Excluded expense: {item.code}",
                    item.amount,
                    balance,
                )
            )
            sequence += 1
        entries.append(
            LedgerEntry(sequence, "eligible", "Eligible expense for coverage", eligible, eligible)
        )
        return eligible, exclusions, adjustments, entries

    @staticmethod
    def calculate_primary(
        claim: Claim,
        policy: PlanRules,
        eligible_expense: Decimal,
        prior_deductible_remaining: Decimal,
        prior_policy_limit_remaining: Decimal | None,
        prior_out_of_pocket_remaining: Decimal | None,
        ledger_start: int,
    ) -> PrimaryCalculation:
        if policy.missing_details():
            raise ValueError("primary policy has missing required details")
        assert policy.covered_service_codes is not None
        assert policy.deductible_remaining is not None
        assert policy.coinsurance_rate is not None
        entries: list[LedgerEntry] = []
        if claim.service_code not in policy.covered_service_codes:
            allowed = ZERO
            entries.append(
                LedgerEntry(
                    ledger_start,
                    "primary_exclusion",
                    f"{claim.service_code} is not covered by the primary policy",
                    eligible_expense,
                    ZERO,
                    policy.policy_id,
                )
            )
        else:
            allowed = eligible_expense
            allowed = money(allowed)
        deductible_result = DeductibleService.apply(allowed, prior_deductible_remaining)
        calculated_coinsurance = CoinsuranceService.member_share(
            allowed - deductible_result.applied, policy.coinsurance_rate
        )
        patient_share = deductible_result.applied + calculated_coinsurance
        if prior_out_of_pocket_remaining is not None:
            patient_share = min(patient_share, prior_out_of_pocket_remaining)
        deductible_applied = min(deductible_result.applied, patient_share)
        coinsurance = money(patient_share - deductible_applied)
        uncapped_payment = money(allowed - patient_share)
        payment = uncapped_payment
        limit_remaining = prior_policy_limit_remaining
        if limit_remaining is not None:
            payment = min(payment, limit_remaining)
            limit_remaining = money(limit_remaining - payment)
        out_of_pocket_remaining = (
            money(prior_out_of_pocket_remaining - min(patient_share, prior_out_of_pocket_remaining))
            if prior_out_of_pocket_remaining is not None
            else None
        )
        deductible_remaining = money(
            prior_deductible_remaining - deductible_applied
        )
        sequence = ledger_start + len(entries)
        entries.extend(
            [
                LedgerEntry(
                    sequence,
                    "primary_allowed",
                    "Primary allowed expense",
                    allowed,
                    allowed,
                    policy.policy_id,
                ),
                LedgerEntry(
                    sequence + 1,
                    "primary_deductible",
                    "Primary deductible applied",
                    deductible_applied,
                    deductible_remaining,
                    policy.policy_id,
                ),
                LedgerEntry(
                    sequence + 2,
                    "primary_coinsurance",
                    "Primary member coinsurance",
                    coinsurance,
                    money(allowed - deductible_applied - coinsurance),
                    policy.policy_id,
                ),
                LedgerEntry(
                    sequence + 3,
                    "primary_payment",
                    "Primary payer payment after plan limit",
                    payment,
                    money(eligible_expense - payment),
                    policy.policy_id,
                ),
            ]
        )
        return PrimaryCalculation(
            eligible_expense=eligible_expense,
            allowed_amount=allowed,
            deductible_applied=deductible_applied,
            deductible_remaining=deductible_remaining,
            coinsurance=coinsurance,
            payment=payment,
            policy_limit_remaining=limit_remaining,
            out_of_pocket_remaining=out_of_pocket_remaining,
            ledger=tuple(entries),
        )

    @staticmethod
    def calculate_secondary(
        primary_eob: EOB,
        policy: PlanRules,
        prior_deductible_remaining: Decimal,
        prior_policy_limit_remaining: Decimal | None,
        ledger_start: int,
    ) -> SecondaryCalculation:
        if policy.missing_details():
            raise ValueError("secondary policy has missing required details")
        assert policy.covered_service_codes is not None
        assert policy.deductible_remaining is not None
        assert policy.coinsurance_rate is not None

        eligible = (
            primary_eob.eligible_expense
            if primary_eob.service_code in policy.covered_service_codes
            else ZERO
        )
        if policy.secondary_payment_rate is None:
            allowed = money(eligible)
            deductible_result = DeductibleService.apply(
                allowed, prior_deductible_remaining
            )
            coinsurance = CoinsuranceService.member_share(
                allowed - deductible_result.applied, policy.coinsurance_rate
            )
            plan_payment = money(
                allowed - deductible_result.applied - coinsurance
            )
        else:
            allowed = money(
                primary_eob.patient_responsibility_after_payment
                if eligible > ZERO
                else ZERO
            )
            deductible_result = DeductibleService.apply(allowed, ZERO)
            coinsurance = ZERO
            plan_payment = money(allowed * policy.secondary_payment_rate)
        if prior_policy_limit_remaining is not None:
            plan_payment = min(plan_payment, prior_policy_limit_remaining)
            limit_remaining = money(prior_policy_limit_remaining - plan_payment)
        else:
            limit_remaining = None

        cob_ceiling = max(
            ZERO, money(primary_eob.eligible_expense - primary_eob.payer_payment)
        )
        if policy.secondary_max_payable is not None:
            cob_ceiling = min(cob_ceiling, policy.secondary_max_payable)
        payment = money(min(plan_payment, cob_ceiling))
        if prior_policy_limit_remaining is not None:
            limit_remaining = money(prior_policy_limit_remaining - payment)
        else:
            limit_remaining = None
        entries = (
            LedgerEntry(
                ledger_start,
                "secondary_allowed",
                "Secondary allowed expense",
                allowed,
                allowed,
                policy.policy_id,
            ),
            LedgerEntry(
                ledger_start + 1,
                "secondary_deductible",
                "Secondary deductible applied",
                deductible_result.applied,
                deductible_result.remaining,
                policy.policy_id,
            ),
            LedgerEntry(
                ledger_start + 2,
                "secondary_coinsurance",
                "Secondary member coinsurance",
                coinsurance,
                money(allowed - deductible_result.applied - coinsurance),
                policy.policy_id,
            ),
            LedgerEntry(
                ledger_start + 3,
                "cob_maximum",
                "Secondary payment capped by remaining eligible expense and COB maximum",
                cob_ceiling,
                money(cob_ceiling - payment),
                policy.policy_id,
            ),
            LedgerEntry(
                ledger_start + 4,
                "secondary_payment",
                (
                    "Secondary payer payment"
                    if policy.secondary_payment_rate is None
                    else (
                        "Secondary payer payment at configured rate "
                        f"{policy.secondary_payment_rate}"
                    )
                ),
                payment,
                money(max(ZERO, eligible - primary_eob.payer_payment - payment)),
                policy.policy_id,
            ),
        )
        return SecondaryCalculation(
            allowed_amount=allowed,
            deductible_applied=deductible_result.applied,
            deductible_remaining=deductible_result.remaining,
            coinsurance=coinsurance,
            payment=payment,
            policy_limit_remaining=limit_remaining,
            ledger=entries,
        )
