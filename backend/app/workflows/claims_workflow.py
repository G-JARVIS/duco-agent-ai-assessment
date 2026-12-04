"""Orchestration for persisted primary and secondary claim processing."""

from app.database.repository import ClaimRepository
from app.mock_insurers.registry import InsurerPolicy
from app.models.claims import (
    ClaimAdjudicationResponse,
    ExplanationOfBenefitsResponse,
    PrimaryClaimRequest,
    SecondaryClaimRequest,
)
from app.services.claims_service import ClaimsService
from app.services.errors import ApplicationError


class ClaimsWorkflow:
    """Coordinates policy evaluation, claim calculation, and SQLite persistence."""

    def __init__(self, repository: ClaimRepository) -> None:
        self._repository = repository

    def submit_primary(
        self,
        insurer: InsurerPolicy,
        request: PrimaryClaimRequest,
    ) -> ClaimAdjudicationResponse:
        if request.currency and request.currency != insurer.benefits.currency:
            raise ApplicationError(
                "CURRENCY_MISMATCH",
                "The claim currency does not match the configured plan currency.",
                409,
            )
        result = ClaimsService.adjudicate_primary(insurer, request)
        return self._repository.save(
            result,
            member_id=request.member_id,
            service_code=request.service_code,
            idempotency_key=request.idempotency_key,
        )

    def submit_secondary(
        self,
        insurer: InsurerPolicy,
        request: SecondaryClaimRequest,
    ) -> ClaimAdjudicationResponse:
        primary = self._repository.get(request.primary_claim_id)
        if primary is None or primary.claim_type != "primary":
            raise ApplicationError(
                "PRIMARY_CLAIM_NOT_FOUND",
                "The referenced primary claim could not be found.",
                404,
            )
        if primary.member_id != request.member_id:
            raise ApplicationError(
                "MEMBER_MISMATCH",
                "The member identifier does not match the primary claim.",
                422,
            )
        if primary.response.currency != insurer.benefits.currency or (
            request.currency and request.currency != insurer.benefits.currency
        ):
            raise ApplicationError(
                "CURRENCY_MISMATCH",
                "Primary and secondary claim currencies must match the configured plan currency.",
                409,
            )

        primary_result = primary.response
        result = ClaimsService.adjudicate_secondary(
            insurer,
            primary_result,
            primary.service_code,
            request.member_id,
        )
        return self._repository.save(
            result,
            member_id=request.member_id,
            service_code=primary.service_code,
            primary_claim_id=request.primary_claim_id,
            idempotency_key=request.idempotency_key,
        )

    def get_eob(
        self,
        insurer_id: str,
        claim_id: str,
    ) -> ExplanationOfBenefitsResponse:
        claim = self._repository.get(claim_id)
        if claim is None or claim.insurer_id != insurer_id:
            raise ApplicationError("EOB_NOT_FOUND", "EOB not found.", 404)
        return ExplanationOfBenefitsResponse.model_validate(
            claim.response.model_dump()
        )
