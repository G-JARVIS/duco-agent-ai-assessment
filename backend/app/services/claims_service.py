"""Rule-driven primary and secondary claim adjudication."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from app.mock_insurers.registry import InsurerPolicy
from app.models.claims import (
    ClaimAdjudicationResponse,
    PrimaryClaimRequest,
)
from app.models.insurance import EligibilityRequest
from app.services.policy_service import PolicyService


class ClaimsService:
    """Calculates mock claim results using insurer policy configuration."""

    @staticmethod
    def adjudicate_primary(
        insurer: InsurerPolicy,
        request: PrimaryClaimRequest,
    ) -> ClaimAdjudicationResponse:
        eligibility = PolicyService.eligibility(
            insurer,
            EligibilityRequest(
                member_id=request.member_id,
                service_date=request.service_date,
            ),
        )
        benefits = insurer.benefits
        service_is_covered = request.service_code in benefits.covered_service_codes
        reasons: list[str] = []
        if not eligibility.eligible:
            reasons.append("MEMBER_NOT_ELIGIBLE")
        if not service_is_covered:
            reasons.append("SERVICE_NOT_COVERED")

        if reasons:
            allowed_amount = Decimal("0.00")
            payer_paid = Decimal("0.00")
            patient_responsibility = request.billed_amount
            status = "denied"
        else:
            allowed_amount = min(
                request.billed_amount,
                request.billed_amount * benefits.allowed_amount_multiplier,
            ).quantize(Decimal("0.01"))
            deductible = min(allowed_amount, benefits.deductible_remaining)
            coinsurance = (
                (allowed_amount - deductible) * benefits.coinsurance_rate
            ).quantize(Decimal("0.01"))
            patient_responsibility = min(
                deductible + coinsurance,
                benefits.out_of_pocket_remaining,
            ).quantize(Decimal("0.01"))
            payer_paid = (allowed_amount - patient_responsibility).quantize(
                Decimal("0.01")
            )
            if benefits.policy_limit_remaining is not None:
                payer_paid = min(payer_paid, benefits.policy_limit_remaining)
                patient_responsibility = (
                    allowed_amount - payer_paid
                ).quantize(Decimal("0.01"))
            status = "paid" if payer_paid > 0 else "no_payment"
            if deductible:
                reasons.append("DEDUCTIBLE_APPLIED")
            if coinsurance:
                reasons.append("COINSURANCE_APPLIED")

        return ClaimAdjudicationResponse(
            claim_id=str(uuid4()),
            insurer_id=insurer.insurer_id,
            plan_id=insurer.plan_id,
            claim_type="primary",
            status=status,
            billed_amount=request.billed_amount,
            allowed_amount=allowed_amount,
            payer_paid=payer_paid,
            patient_responsibility=patient_responsibility,
            reason_codes=reasons,
            processed_at=datetime.now(timezone.utc),
            currency=benefits.currency,
        )

    @staticmethod
    def adjudicate_secondary(
        insurer: InsurerPolicy,
        primary_claim: ClaimAdjudicationResponse,
        service_code: str,
        member_id: str,
    ) -> ClaimAdjudicationResponse:
        policy = insurer.benefits
        covered = service_code in policy.covered_service_codes
        prefix_rules = insurer.eligibility.member_id_prefixes
        member_matches = not prefix_rules or any(
            member_id.startswith(prefix) for prefix in prefix_rules
        )
        reasons: list[str] = []
        if not insurer.eligibility.active or not member_matches:
            reasons.append("MEMBER_NOT_ELIGIBLE")
        if not covered:
            reasons.append("SERVICE_NOT_COVERED")

        if reasons:
            payer_paid = Decimal("0.00")
            status = "denied"
        else:
            payer_paid = (
                primary_claim.patient_responsibility * policy.secondary_payment_rate
            ).quantize(Decimal("0.01"))
            if policy.secondary_max_payable is not None:
                payer_paid = min(payer_paid, policy.secondary_max_payable)
            if policy.policy_limit_remaining is not None:
                payer_paid = min(payer_paid, policy.policy_limit_remaining)
            status = "paid" if payer_paid > 0 else "no_payment"
            reasons.append("SECONDARY_PAYMENT_CALCULATED")

        remaining_responsibility = max(
            primary_claim.patient_responsibility - payer_paid,
            Decimal("0.00"),
        ).quantize(Decimal("0.01"))
        return ClaimAdjudicationResponse(
            claim_id=str(uuid4()),
            insurer_id=insurer.insurer_id,
            plan_id=insurer.plan_id,
            claim_type="secondary",
            status=status,
            billed_amount=primary_claim.patient_responsibility,
            allowed_amount=primary_claim.patient_responsibility,
            payer_paid=payer_paid,
            patient_responsibility=remaining_responsibility,
            reason_codes=reasons,
            processed_at=datetime.now(timezone.utc),
            currency=policy.currency,
            primary_claim_id=primary_claim.claim_id,
        )
