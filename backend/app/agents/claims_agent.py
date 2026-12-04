"""Claims coordination agent entry point."""

from app.mock_insurers.registry import InsurerPolicy
from app.models.claims import (
    ClaimAdjudicationResponse,
    ExplanationOfBenefitsResponse,
    PrimaryClaimRequest,
    SecondaryClaimRequest,
)
from app.workflows.claims_workflow import ClaimsWorkflow


class ClaimsCoordinationAgent:
    """Routes claim tasks through explicit, deterministic insurance workflows."""

    def __init__(self, workflow: ClaimsWorkflow) -> None:
        self._workflow = workflow

    def submit_primary(
        self,
        insurer: InsurerPolicy,
        request: PrimaryClaimRequest,
    ) -> ClaimAdjudicationResponse:
        return self._workflow.submit_primary(insurer, request)

    def submit_secondary(
        self,
        insurer: InsurerPolicy,
        request: SecondaryClaimRequest,
    ) -> ClaimAdjudicationResponse:
        return self._workflow.submit_secondary(insurer, request)

    def get_eob(
        self,
        insurer_id: str,
        claim_id: str,
    ) -> ExplanationOfBenefitsResponse:
        return self._workflow.get_eob(insurer_id, claim_id)
