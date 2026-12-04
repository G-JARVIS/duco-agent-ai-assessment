"""Configurable employee-primary / spouse-dependent-secondary claim orchestration."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from app.database.cob_accumulator_repository import COBAccumulatorRepository
from app.services.eob_service import EOBService
from app.services.financial_engine import (
    ZERO,
    Claim,
    EOB,
    FinancialBreakdown,
    FinancialEngine,
    LedgerEntry,
    PatientCoverage,
    PlanRules,
    money,
)


class COBEngine:
    """Processes primary then secondary coverage with independent policy accumulators."""

    def __init__(
        self,
        coverage_by_patient: dict[str, PatientCoverage],
        accumulator_repository: COBAccumulatorRepository | None = None,
        *,
        persist_accumulators: bool = True,
    ) -> None:
        self.coverage_by_patient = dict(coverage_by_patient)
        self._accumulator_repository = accumulator_repository
        self._persist_accumulators = persist_accumulators
        self._deductible_remaining: dict[tuple[str, str, int], Decimal] = {}
        self._policy_limit_remaining: dict[
            tuple[str, str, int], Decimal | None
        ] = {}
        self._out_of_pocket_remaining: dict[
            tuple[str, str, int], Decimal | None
        ] = {}
        self._processed_claims: set[str] = set()

    def process_claim(
        self,
        claim: Claim,
        *,
        plan_year: int | None = None,
        authoritative_primary_payment: Decimal | None = None,
    ) -> FinancialBreakdown:
        year = plan_year or date.today().year
        eligible, exclusions, adjustments, base_ledger = FinancialEngine.eligible_expense(
            claim
        )
        if claim.claim_id in self._processed_claims:
            return self._duplicate_result(claim, eligible, exclusions, adjustments)

        coverage = self.coverage_by_patient.get(claim.patient_id)
        if coverage is None:
            return self._review_result(
                claim,
                eligible,
                exclusions,
                adjustments,
                base_ledger,
                ["patient coverage configuration is missing"],
            )
        primary_policy = coverage.primary_policy
        if primary_policy is None:
            return self._review_result(
                claim,
                eligible,
                exclusions,
                adjustments,
                base_ledger,
                ["primary policy information is missing"],
            )
        missing = primary_policy.missing_details()
        if missing:
            return self._review_result(
                claim,
                eligible,
                exclusions,
                adjustments,
                base_ledger,
                [f"primary policy {primary_policy.policy_id} missing: {', '.join(missing)}"],
            )
        self._ensure_policy_state(primary_policy, claim.patient_id, year)
        primary_key = (primary_policy.policy_id, claim.patient_id, year)

        primary = FinancialEngine.calculate_primary(
            claim=claim,
            policy=primary_policy,
            eligible_expense=eligible,
            prior_deductible_remaining=self._deductible_remaining[primary_key],
            prior_policy_limit_remaining=self._policy_limit_remaining[primary_key],
            prior_out_of_pocket_remaining=self._out_of_pocket_remaining[primary_key],
            ledger_start=len(base_ledger) + 1,
        )
        if authoritative_primary_payment is not None:
            if authoritative_primary_payment < ZERO or authoritative_primary_payment > eligible:
                raise ValueError(
                    "authoritative primary payment must be between zero and eligible expense"
                )
            limit_remaining = self._policy_limit_remaining[primary_key]
            if limit_remaining is not None:
                limit_remaining = money(limit_remaining - authoritative_primary_payment)
            primary = replace(
                primary,
                payment=money(authoritative_primary_payment),
                policy_limit_remaining=limit_remaining,
            )
            primary = replace(
                primary,
                ledger=tuple(
                    replace(
                        entry,
                        amount=primary.payment,
                        balance_after=money(eligible - primary.payment),
                    )
                    if entry.stage == "primary_payment"
                    else entry
                    for entry in primary.ledger
                ),
            )
        self._deductible_remaining[primary_key] = primary.deductible_remaining
        self._policy_limit_remaining[primary_key] = (
            primary.policy_limit_remaining
        )
        self._out_of_pocket_remaining[primary_key] = (
            primary.out_of_pocket_remaining
        )
        self._persist_accumulator(
            primary_policy,
            claim.patient_id,
            year,
            primary_key,
            primary.deductible_applied,
            primary.deductible_applied + primary.coinsurance,
        )
        self._processed_claims.add(claim.claim_id)
        primary_ledger = tuple(base_ledger) + primary.ledger
        primary_eob = EOBService.create(
            claim_id=claim.claim_id,
            patient_id=claim.patient_id,
            service_code=claim.service_code,
            payer_role=coverage.primary_role,
            policy_id=primary_policy.policy_id,
            billed_amount=claim.billed_amount,
            eligible_expense=eligible,
            allowed_amount=primary.allowed_amount,
            deductible_applied=primary.deductible_applied,
            coinsurance=primary.coinsurance,
            payer_payment=primary.payment,
            patient_responsibility_after_payment=money(
                max(ZERO, claim.billed_amount - adjustments - primary.payment)
            ),
            ledger=primary_ledger,
        )

        secondary_eob: EOB | None = None
        secondary_payment = ZERO
        review_reasons: list[str] = []
        final_ledger = list(primary_ledger)
        if coverage.secondary_enabled:
            secondary_policy = coverage.secondary_policy
            if secondary_policy is None:
                review_reasons.append("configured spouse-dependent secondary policy is missing")
                final_ledger.append(
                    LedgerEntry(
                        len(final_ledger) + 1,
                        "review_required",
                        review_reasons[-1],
                        ZERO,
                        eligible,
                    )
                )
            else:
                missing = secondary_policy.missing_details()
                if missing:
                    review_reasons.append(
                        f"secondary policy {secondary_policy.policy_id} missing: "
                        f"{', '.join(missing)}"
                    )
                    final_ledger.append(
                        LedgerEntry(
                            len(final_ledger) + 1,
                            "review_required",
                            review_reasons[-1],
                            ZERO,
                            eligible,
                        )
                    )
                else:
                    self._ensure_policy_state(
                        secondary_policy, claim.patient_id, year
                    )
                    secondary_key = (
                        secondary_policy.policy_id,
                        claim.patient_id,
                        year,
                    )
                    secondary = FinancialEngine.calculate_secondary(
                        primary_eob=primary_eob,
                        policy=secondary_policy,
                        prior_deductible_remaining=self._deductible_remaining[
                            secondary_key
                        ],
                        prior_policy_limit_remaining=self._policy_limit_remaining[
                            secondary_key
                        ],
                        ledger_start=len(final_ledger) + 1,
                    )
                    secondary_payment = secondary.payment
                    self._deductible_remaining[secondary_key] = (
                        secondary.deductible_remaining
                    )
                    self._policy_limit_remaining[secondary_key] = (
                        secondary.policy_limit_remaining
                    )
                    secondary_patient_share = money(
                        max(ZERO, secondary.allowed_amount - secondary_payment)
                    )
                    secondary_oop_remaining = self._out_of_pocket_remaining[
                        secondary_key
                    ]
                    if secondary_oop_remaining is not None:
                        self._out_of_pocket_remaining[secondary_key] = money(
                            max(ZERO, secondary_oop_remaining - secondary_patient_share)
                        )
                    self._persist_accumulator(
                        secondary_policy,
                        claim.patient_id,
                        year,
                        secondary_key,
                        secondary.deductible_applied,
                        secondary_patient_share,
                    )
                    final_ledger.extend(secondary.ledger)
                    secondary_eob = EOBService.create(
                        claim_id=claim.claim_id,
                        patient_id=claim.patient_id,
                        service_code=claim.service_code,
                        payer_role=coverage.secondary_role,
                        policy_id=secondary_policy.policy_id,
                        billed_amount=claim.billed_amount,
                        eligible_expense=(
                            eligible
                            if claim.service_code in secondary_policy.covered_service_codes
                            else ZERO
                        ),
                        allowed_amount=secondary.allowed_amount,
                        deductible_applied=secondary.deductible_applied,
                        coinsurance=secondary.coinsurance,
                        payer_payment=secondary_payment,
                        patient_responsibility_after_payment=money(
                            max(
                                ZERO,
                                claim.billed_amount
                                - adjustments
                                - primary.payment
                                - secondary_payment,
                            )
                        ),
                        ledger=secondary.ledger,
                    )

        total_payment = money(primary.payment + secondary_payment)
        if total_payment > eligible:
            raise ArithmeticError("payer payments exceeded eligible expense")
        status = "review_required" if review_reasons else "processed"
        return FinancialBreakdown(
            claim_id=claim.claim_id,
            patient_id=claim.patient_id,
            status=status,
            billed_amount=claim.billed_amount,
            eligible_expense=eligible,
            exclusions=exclusions,
            adjustments=adjustments,
            primary_payment=primary.payment,
            secondary_payment=secondary_payment,
            final_out_of_pocket=money(
                max(ZERO, claim.billed_amount - adjustments - total_payment)
            ),
            primary_eob=primary_eob,
            secondary_eob=secondary_eob,
            ledger=tuple(final_ledger),
            review_reasons=tuple(review_reasons),
        )

    def process_claims(self, claims: list[Claim]) -> list[FinancialBreakdown]:
        """Process in caller order so accumulators advance deterministically."""
        return [self.process_claim(claim) for claim in claims]

    def process_batch_json(self, claims: list[Claim]) -> str:
        results = self.process_claims(claims)
        patients: dict[str, list[dict[str, Any]]] = {}
        for result in results:
            patients.setdefault(result.patient_id, []).append(result.to_dict())
        return EOBService.breakdown_to_json(patients)

    @staticmethod
    def _duplicate_result(
        claim: Claim,
        eligible: Decimal,
        exclusions: Decimal,
        adjustments: Decimal,
    ) -> FinancialBreakdown:
        return FinancialBreakdown(
            claim_id=claim.claim_id,
            patient_id=claim.patient_id,
            status="duplicate_claim",
            billed_amount=claim.billed_amount,
            eligible_expense=eligible,
            exclusions=exclusions,
            adjustments=adjustments,
            primary_payment=ZERO,
            secondary_payment=ZERO,
            final_out_of_pocket=money(max(ZERO, claim.billed_amount - adjustments)),
            primary_eob=None,
            secondary_eob=None,
            ledger=(
                LedgerEntry(
                    1,
                    "duplicate",
                    "Duplicate claim ID ignored; no payment or accumulator update",
                    ZERO,
                    ZERO,
                ),
            ),
            duplicate_of=claim.claim_id,
        )

    @staticmethod
    def _review_result(
        claim: Claim,
        eligible: Decimal,
        exclusions: Decimal,
        adjustments: Decimal,
        ledger: list[LedgerEntry],
        reasons: list[str],
    ) -> FinancialBreakdown:
        sequence = len(ledger) + 1
        ledger.append(
            LedgerEntry(
                sequence,
                "review_required",
                "; ".join(reasons),
                ZERO,
                eligible,
            )
        )
        return FinancialBreakdown(
            claim_id=claim.claim_id,
            patient_id=claim.patient_id,
            status="review_required",
            billed_amount=claim.billed_amount,
            eligible_expense=eligible,
            exclusions=exclusions,
            adjustments=adjustments,
            primary_payment=ZERO,
            secondary_payment=ZERO,
            final_out_of_pocket=money(max(ZERO, claim.billed_amount - adjustments)),
            primary_eob=None,
            secondary_eob=None,
            ledger=tuple(ledger),
            review_reasons=tuple(reasons),
        )

    def deductible_balance(self, policy_id: str) -> Decimal:
        return next(
            balance
            for key, balance in self._deductible_remaining.items()
            if key[0] == policy_id
        )

    def policy_limit_balance(self, policy_id: str) -> Decimal | None:
        return next(
            balance
            for key, balance in self._policy_limit_remaining.items()
            if key[0] == policy_id
        )

    def _ensure_policy_state(
        self, policy: PlanRules, patient_id: str, plan_year: int
    ) -> None:
        if policy.deductible_remaining is None:
            raise ValueError(f"policy {policy.policy_id} has no deductible configuration")
        key = (policy.policy_id, patient_id, plan_year)
        if key in self._deductible_remaining:
            return
        accumulator = (
            self._accumulator_repository.get(*key)
            if self._accumulator_repository is not None
            else None
        )
        self._deductible_remaining[key] = (
            accumulator.deductible_remaining
            if accumulator
            else policy.deductible_remaining
        )
        self._out_of_pocket_remaining[key] = (
            accumulator.out_of_pocket_remaining
            if accumulator
            else policy.out_of_pocket_remaining
        )
        self._policy_limit_remaining[key] = (
            accumulator.policy_limit_remaining
            if accumulator
            else policy.policy_limit_remaining
        )

    def _persist_accumulator(
        self,
        policy: PlanRules,
        patient_id: str,
        plan_year: int,
        key: tuple[str, str, int],
        deductible_applied: Decimal,
        out_of_pocket_applied: Decimal,
    ) -> None:
        if self._accumulator_repository is None or not self._persist_accumulators:
            return
        self._accumulator_repository.save(
            policy_id=policy.policy_id,
            patient_id=patient_id,
            plan_year=plan_year,
            deductible_remaining=self._deductible_remaining[key],
            out_of_pocket_remaining=self._out_of_pocket_remaining[key],
            policy_limit_remaining=self._policy_limit_remaining[key],
            deductible_applied=deductible_applied,
            out_of_pocket_applied=out_of_pocket_applied,
        )
