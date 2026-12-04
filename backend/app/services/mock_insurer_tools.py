"""HTTP tools that invoke the app's FastAPI mock-insurer endpoints."""

from __future__ import annotations

from typing import Any

import httpx

from app.database.workflow_repository import WorkflowRepository
from app.models.claims import PrimaryClaimRequest, SecondaryClaimRequest
from app.models.insurance import (
    BenefitsResponse,
    EligibilityRequest,
    EligibilityResponse,
    PreAuthorizationRequest,
    PreAuthorizationRulesResponse,
    PreAuthorizationResponse,
)


class InsurerToolError(Exception):
    """An explicit mock-insurer HTTP failure with retry classification."""

    def __init__(self, message: str, recoverable: bool, status_code: int | None = None):
        super().__init__(message)
        self.recoverable = recoverable
        self.status_code = status_code


class MockInsurerAPITools:
    """Calls mock-insurer routes over HTTP without bypassing FastAPI handlers."""

    def __init__(self, app: Any, repository: WorkflowRepository) -> None:
        self._app = app
        self._repository = repository

    async def eligibility(
        self, workflow_id: str, insurer_id: str, request: EligibilityRequest
    ) -> EligibilityResponse:
        result = await self._request(
            workflow_id,
            "Policy Agent",
            "POST",
            f"/api/v1/mock-insurers/{insurer_id}/eligibility",
            request.model_dump(mode="json"),
        )
        return EligibilityResponse.model_validate(result)

    async def benefits(
        self, workflow_id: str, insurer_id: str
    ) -> BenefitsResponse:
        result = await self._request(
            workflow_id,
            "Policy Agent",
            "GET",
            f"/api/v1/mock-insurers/{insurer_id}/benefits",
        )
        return BenefitsResponse.model_validate(result)

    async def authorization_rules(
        self, workflow_id: str, insurer_id: str
    ) -> PreAuthorizationRulesResponse:
        result = await self._request(
            workflow_id,
            "Policy Agent",
            "GET",
            f"/api/v1/mock-insurers/{insurer_id}/pre-authorization/rules",
        )
        return PreAuthorizationRulesResponse.model_validate(result)

    async def submit_pre_authorization(
        self,
        workflow_id: str,
        insurer_id: str,
        request: PreAuthorizationRequest,
    ) -> dict[str, Any]:
        result = await self._request(
            workflow_id,
            "Authorization Agent",
            "POST",
            f"/api/v1/insurers/{insurer_id}/preauthorizations",
            request.model_dump(mode="json"),
        )
        return PreAuthorizationResponse.model_validate(result).model_dump(mode="json")

    async def submit_primary(
        self,
        workflow_id: str,
        insurer_id: str,
        request: PrimaryClaimRequest,
    ) -> dict[str, Any]:
        return await self._request(
            workflow_id,
            "Claims Agent",
            "POST",
            f"/api/v1/mock-insurers/{insurer_id}/primary-claims",
            request.model_dump(mode="json"),
        )

    async def get_eob(
        self, workflow_id: str, insurer_id: str, claim_id: str
    ) -> dict[str, Any]:
        return await self._request(
            workflow_id,
            "Claims Agent",
            "GET",
            f"/api/v1/mock-insurers/{insurer_id}/claims/{claim_id}/eob",
        )

    async def submit_secondary(
        self,
        workflow_id: str,
        insurer_id: str,
        request: SecondaryClaimRequest,
    ) -> dict[str, Any]:
        return await self._request(
            workflow_id,
            "Claims Agent",
            "POST",
            f"/api/v1/mock-insurers/{insurer_id}/secondary-claims",
            request.model_dump(mode="json"),
        )

    async def _request(
        self,
        workflow_id: str,
        agent: str,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        event_details: dict[str, Any] = {
            "tool": f"{method} {path}",
            "request_fields": sorted(payload or {}),
        }
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(
                    app=self._app,
                    raise_app_exceptions=False,
                ),
                base_url="http://duco-agent.local",
                timeout=15,
            ) as client:
                response = await client.request(method, path, json=payload)
        except httpx.HTTPError as error:
            event_details.update({"outcome": "transport_error", "error": str(error)})
            self._repository.add_event(workflow_id, agent, "tool_call_failed", event_details)
            raise InsurerToolError(str(error), recoverable=True) from error

        try:
            response_body = response.json()
        except ValueError:
            response_body = response.text[:500]
        if isinstance(response_body, dict):
            response_body.pop("member_id", None)
        event_details.update(
            {"status_code": response.status_code, "response": response_body}
        )
        self._repository.add_event(
            workflow_id,
            agent,
            "tool_call",
            event_details,
        )
        if response.status_code >= 500 or response.status_code == 429:
            raise InsurerToolError(
                f"Mock insurer API returned HTTP {response.status_code}.",
                recoverable=True,
                status_code=response.status_code,
            )
        if not response.is_success:
            raise InsurerToolError(
                f"Mock insurer API returned HTTP {response.status_code}.",
                recoverable=False,
                status_code=response.status_code,
            )
        return response.json()
