"""Eligibility and policy query logic."""

from uuid import uuid4

from app.mock_insurers.registry import InsurerPolicy
from app.models.insurance import (
    BenefitsResponse,
    EligibilityRequest,
    EligibilityResponse,
    PreAuthorizationRequest,
    PreAuthorizationRulesResponse,
    PreAuthorizationResponse,
)


class PolicyService:
    """Derives policy API responses from loaded insurer configuration."""

    @staticmethod
    def eligibility(
        insurer: InsurerPolicy,
        request: EligibilityRequest,
    ) -> EligibilityResponse:
        prefix_rules = insurer.eligibility.member_id_prefixes
        member_matches = not prefix_rules or any(
            request.member_id.startswith(prefix) for prefix in prefix_rules
        )
        eligible = insurer.eligibility.active and member_matches
        return EligibilityResponse(
            insurer_id=insurer.insurer_id,
            plan_id=insurer.plan_id,
            member_id=request.member_id,
            eligible=eligible,
            status="eligible" if eligible else "ineligible",
        )

    @staticmethod
    def benefits(insurer: InsurerPolicy) -> BenefitsResponse:
        policy = insurer.benefits
        return BenefitsResponse(
            insurer_id=insurer.insurer_id,
            plan_id=insurer.plan_id,
            covered_service_codes=policy.covered_service_codes,
            deductible_remaining=policy.deductible_remaining,
            coinsurance_rate=policy.coinsurance_rate,
            out_of_pocket_remaining=policy.out_of_pocket_remaining,
            policy_limit_remaining=policy.policy_limit_remaining,
            currency=policy.currency,
            allowed_amount_multiplier=policy.allowed_amount_multiplier,
            secondary_payment_rate=policy.secondary_payment_rate,
            secondary_max_payable=policy.secondary_max_payable,
        )

    @staticmethod
    def pre_authorization_rules(
        insurer: InsurerPolicy,
    ) -> PreAuthorizationRulesResponse:
        return PreAuthorizationRulesResponse(
            insurer_id=insurer.insurer_id,
            plan_id=insurer.plan_id,
            required_service_codes=insurer.pre_authorization.required_service_codes,
        )

    @staticmethod
    def pre_authorize(
        insurer: InsurerPolicy,
        request: PreAuthorizationRequest,
    ) -> PreAuthorizationResponse:
        service_code = request.service_code.upper()
        covered_codes = {
            code.upper() for code in insurer.benefits.covered_service_codes
        }
        code_covered = service_code in covered_codes
        required_codes = {
            code.upper()
            for code in insurer.pre_authorization.required_service_codes
        }
        authorization_required = (
            service_code in required_codes
            or any(
                code.upper() in required_codes for code in request.procedure_codes
            )
        )
        missing_information = []
        if not request.diagnosis:
            missing_information.append("diagnosis")
        if not request.medical_findings:
            missing_information.append("medical_findings")
        status = (
            "needs_info"
            if missing_information
            else (
                "approved"
                if code_covered and authorization_required
                else "denied"
            )
        )
        return PreAuthorizationResponse(
            request_id=f"SIM-PA-{uuid4()}",
            insurer_id=insurer.insurer_id,
            plan_id=insurer.plan_id,
            status=status,
            service_code=service_code,
            procedure_codes=request.procedure_codes,
            requested_amount=request.requested_amount,
            currency=request.currency,
            missing_information=missing_information,
            simulated=True,
            disclaimer=(
                "Simulated assessment response only; not an actual insurer "
                "authorization or guarantee of payment."
            ),
        )
