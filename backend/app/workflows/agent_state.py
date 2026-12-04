"""Typed state shared by the LangGraph agents."""

from typing import Any, TypedDict


class AgentWorkflowState(TypedDict, total=False):
    workflow_id: str
    request: dict[str, Any]
    status: str
    current_agent: str
    resume_node: str
    document: dict[str, Any]
    supporting_documents: list[dict[str, Any]]
    normalized_claim: dict[str, Any]
    policy_data: dict[str, Any]
    financial_result: dict[str, Any]
    claim_results: dict[str, Any]
    pre_authorization_result: dict[str, Any]
    user_query_intents: dict[str, Any]
    requested_outputs: list[str]
    generated_document: dict[str, Any]
    stage_statuses: dict[str, str]
    llm_review: dict[str, Any] | None
    error: str
    retry_count: int
    max_retries: int
    correction_iterations: int
    validation_iterations: int
    reextraction_hints: list[str]
    cob_order: dict[str, Any]
    coverage_explanation: str
    claim_retry_attempts: dict[str, int]
    authorization_attempts: int
    authorization_missing_information: list[str]
    reconciliation_report: dict[str, Any]
    cob_accumulators_persisted: bool
    claim_approved: bool
    document_approved: bool
