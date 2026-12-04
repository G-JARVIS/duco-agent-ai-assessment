"""LangGraph workflow for document-driven, human-approved claim coordination."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
from langgraph.graph import END, START, StateGraph
from google.genai.errors import APIError
from pydantic import ValidationError

from app.database.document_repository import DocumentRepository
from app.database.cob_accumulator_repository import COBAccumulatorRepository
from app.database.workflow_repository import WorkflowRepository
from app.models.agent_workflow import (
    WorkflowStartRequest,
    WorkflowStatus,
    WorkflowSummary,
    WorkflowType,
    WorkflowEvidenceRequest,
)
from app.models.agent_workflow import WorkflowResponse
from app.models.claims import PrimaryClaimRequest, SecondaryClaimRequest
from app.models.documents import DocumentExtractionResult, DocumentReviewRequest
from app.models.insurance import EligibilityRequest, PreAuthorizationRequest
from app.services.controlled_llm import ControlledGeminiService
from app.services.document_ingestion import apply_document_review
from app.services.letter_builder import simulate_pre_authorization_cost_share
from app.services.code_lookup import suggest_cpt, suggest_icd10
from app.services.errors import ApplicationError
from app.models.documents import EvidenceSource, FieldProvenance
from app.services.financial_engine import Claim, PatientCoverage, PlanRules
from app.services.cob_engine import COBEngine
from app.services.cob_order import (
    PatientCoverageRegistry,
    determine_cob_order,
)
from app.services.mock_insurer_tools import InsurerToolError, MockInsurerAPITools
from app.services.reconciliation import (
    DiscrepancyCode,
    ReconciliationDiscrepancy,
    ReconciliationReport,
    reconcile,
)
from app.workflows.agent_state import AgentWorkflowState

MAX_API_ATTEMPTS = 3
MAX_RECONCILIATION_CORRECTIONS = 2
STAGE_NAMES = {
    "Intake Agent": "intake",
    "Extraction Agent": "extraction",
    "Validation Agent": "validation",
    "Policy Agent": "policy",
    "COB Agent": "cob",
    "Claims Agent": "claims",
    "Audit and Output Agent": "audit_output",
}
STAGE_KEYS = tuple(STAGE_NAMES.values())
NODE_NAMES = {
    **STAGE_NAMES,
    "COB Order Agent": "determine_cob_order",
    "Authorization Agent": "authorization",
    "Evidence Gathering Agent": "gather_authorization_evidence",
    "Reconciliation Agent": "reconcile_correct",
    "Human Reviewer": "human_review",
}


def _normalized_patient_name(value: str) -> str:
    return " ".join(value.casefold().split())


def _preauthorization_status(statuses: set[str]) -> str:
    for status in ("needs_info", "pending", "denied", "approved", "not_required"):
        if status in statuses:
            return status
    return "not_required"


class AgenticClaimsWorkflow:
    """Runs typed LangGraph nodes and persists every node's checkpoint."""

    def __init__(
        self,
        document_repository: DocumentRepository,
        workflow_repository: WorkflowRepository,
        insurer_tools: MockInsurerAPITools,
        llm_service: ControlledGeminiService,
        accumulator_repository: COBAccumulatorRepository | None = None,
        patient_coverage_registry: PatientCoverageRegistry | None = None,
        known_insurer_ids: set[str] | None = None,
    ) -> None:
        self._documents = document_repository
        self._repository = workflow_repository
        self.tools = insurer_tools
        self._llm = llm_service
        self._accumulators = accumulator_repository
        self._patient_coverages = patient_coverage_registry
        self._known_insurer_ids = known_insurer_ids
        self._graph = self._build_graph()

    async def start(self, request: WorkflowStartRequest) -> str:
        workflow_id = str(uuid4())
        initial: AgentWorkflowState = {
            "workflow_id": workflow_id,
            "request": request.model_dump(mode="json"),
            "status": WorkflowStatus.RUNNING.value,
            "resume_node": "intake",
            "current_node": "intake",
            "stage_statuses": {stage: "not_started" for stage in STAGE_KEYS},
            "retry_count": 0,
            "max_retries": MAX_API_ATTEMPTS,
            "validation_iterations": 0,
            "reextraction_hints": [],
            "claim_retry_attempts": {},
            "authorization_attempts": 0,
            "claim_approved": False,
            "document_approved": False,
        }
        self._repository.create(workflow_id, initial)
        await self._graph.ainvoke(initial)
        return workflow_id

    async def approve(
        self, workflow_id: str, stage: str, approved: bool
    ) -> None:
        state = self._repository.get_state(workflow_id)
        if state is None:
            raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)

        expected_status = (
            WorkflowStatus.AWAITING_CLAIM_APPROVAL.value
            if stage == "claim_submission"
            else WorkflowStatus.AWAITING_DOCUMENT_APPROVAL.value
        )
        if state["status"] != expected_status:
            raise ApplicationError(
                "APPROVAL_NOT_PENDING",
                "The requested approval stage is not currently pending.",
                409,
            )
        if not approved:
            state["status"] = WorkflowStatus.REJECTED.value
            state["error"] = f"Human reviewer rejected {stage}."
            state["transition_reason"] = "approval_rejected"
            state.setdefault("stage_statuses", {})[
                "claims" if stage == "claim_submission" else "audit_output"
            ] = "rejected"
            self._repository.save_state(workflow_id, state)
            self._repository.add_event(
                workflow_id,
                "Human Reviewer",
                "approval_rejected",
                {"stage": stage},
            )
            return

        if stage == "claim_submission":
            state["claim_approved"] = True
            state["resume_node"] = "claims"
            state.setdefault("stage_statuses", {})["claims"] = "in_progress"
        else:
            state["document_approved"] = True
            state["resume_node"] = "audit_output"
            state.setdefault("stage_statuses", {})["audit_output"] = "in_progress"
        state["status"] = WorkflowStatus.RUNNING.value
        state["transition_reason"] = "approval_granted"
        state["current_node"] = "claims" if stage == "claim_submission" else "audit_output"
        self._repository.save_state(workflow_id, state)
        self._repository.add_event(
            workflow_id,
            "Human Reviewer",
            "approval_granted",
            {"stage": stage},
        )
        await self._graph.ainvoke(state)

    async def review_document(
        self, workflow_id: str, request: DocumentReviewRequest
    ) -> None:
        state = self._repository.get_state(workflow_id)
        if state is None:
            raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
        if (
            state["status"] != WorkflowStatus.NEEDS_HUMAN_REVIEW.value
            or state.get("stage_statuses", {}).get("validation")
            != "needs_human_review"
        ):
            raise ApplicationError(
                "DOCUMENT_REVIEW_NOT_PENDING",
                "This workflow is not waiting for document validation review.",
                409,
            )

        extraction = DocumentExtractionResult.model_validate(state["document"])
        if request.decision != "reject" and any(
            not extraction.patient_name
            or not item.get("patient_name")
            or _normalized_patient_name(extraction.patient_name)
            != _normalized_patient_name(item["patient_name"])
            for item in state.get("supporting_documents", [])
        ):
            raise ApplicationError(
                "DOCUMENT_PATIENT_MISMATCH",
                "Corrected patient identity no longer matches linked documents.",
                409,
            )
        reviewed = apply_document_review(extraction, request)
        self._documents.update(reviewed)
        state["document"] = reviewed.model_dump(mode="json")
        state["normalized_claim"] = self._normalize_claim(
            state["request"], reviewed.model_dump(mode="json")
        )

        if request.decision == "reject":
            state["status"] = WorkflowStatus.REJECTED.value
            state["error"] = "Human reviewer rejected document validation."
            state.setdefault("stage_statuses", {})["validation"] = "rejected"
            self._repository.save_state(workflow_id, state)
            self._repository.add_event(
                workflow_id,
                "Human Reviewer",
                "document_review_rejected",
                {"extraction_id": reviewed.extraction_id},
            )
            return

        if request.decision == "approve" and reviewed.human_review_status.value == "approved":
            state["status"] = WorkflowStatus.RUNNING.value
            state["resume_node"] = "validation"
            state.pop("error", None)
            self._repository.save_state(workflow_id, state)
            self._repository.add_event(
                workflow_id,
                "Human Reviewer",
                "document_corrections_approved",
                {
                    "extraction_id": reviewed.extraction_id,
                    "resumed_at": "Validation Agent",
                },
            )
            await self._graph.ainvoke(state)
            return

        if request.decision == "approve":
            state["error"] = (
                "Approval was not recorded because required fields remain missing "
                "or inconsistent."
            )
        self._repository.save_state(workflow_id, state)
        self._repository.add_event(
            workflow_id,
            "Human Reviewer",
            (
                "document_approval_blocked"
                if request.decision == "approve"
                else (
                    "document_corrections_saved"
                    if request.decision == "save"
                    else "document_review_rejected"
                )
            ),
            {
                "extraction_id": reviewed.extraction_id,
                "decision": request.decision,
                "missing_fields": reviewed.missing_fields,
                "validation_issues": reviewed.validation_issues,
            },
        )

    async def retry(self, workflow_id: str) -> None:
        state = self._repository.get_state(workflow_id)
        if state is None:
            raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
        agent = state.get("current_agent")
        if state["status"] != WorkflowStatus.API_FAILURE.value or agent not in {
            "Policy Agent",
            "Claims Agent",
        }:
            raise ApplicationError(
                "STAGE_NOT_RETRYABLE",
                "Only a failed Policy or Claims stage can be retried.",
                409,
            )

        resume_node = "policy" if agent == "Policy Agent" else "claims"
        state["status"] = WorkflowStatus.RUNNING.value
        state["resume_node"] = resume_node
        state["transition_reason"] = "stage_retry_requested"
        state.setdefault("stage_statuses", {})[
            "policy" if resume_node == "policy" else "claims"
        ] = "in_progress"
        state.pop("error", None)
        if resume_node == "policy":
            state["retry_count"] = 0
        self._repository.save_state(workflow_id, state)
        self._repository.add_event(
            workflow_id,
            "Human Reviewer",
            "stage_retry_requested",
            {"agent": agent, "resumed_at": resume_node},
        )
        await self._graph.ainvoke(state)

    async def provide_authorization_evidence(
        self,
        workflow_id: str,
        request: WorkflowEvidenceRequest,
    ) -> None:
        state = self._repository.get_state(workflow_id)
        if state is None:
            raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
        if (
            state["status"] != WorkflowStatus.NEEDS_HUMAN_REVIEW.value
            or state.get("current_node") != "gather_authorization_evidence"
        ):
            raise ApplicationError(
                "AUTHORIZATION_EVIDENCE_NOT_PENDING",
                "This workflow is not waiting for authorization evidence.",
                409,
            )
        if len(request.extraction_ids) != len(set(request.extraction_ids)):
            raise ApplicationError(
                "DUPLICATE_EVIDENCE",
                "Authorization evidence IDs must be unique.",
                422,
            )

        patient_name = state["document"].get("patient_name")
        supporting_documents = list(state.get("supporting_documents", []))
        existing_ids = {
            item.get("extraction_id") for item in supporting_documents
        }
        added_documents = []
        for extraction_id in request.extraction_ids:
            if extraction_id in existing_ids:
                raise ApplicationError(
                    "DUPLICATE_EVIDENCE",
                    "The document is already attached to this workflow.",
                    409,
                )
            extraction = self._documents.get(extraction_id)
            if extraction is None:
                raise ApplicationError(
                    "DOCUMENT_NOT_FOUND",
                    "An authorization evidence extraction was not found.",
                    404,
                )
            if (
                not patient_name
                or not extraction.patient_name
                or _normalized_patient_name(patient_name)
                != _normalized_patient_name(extraction.patient_name)
            ):
                raise ApplicationError(
                    "DOCUMENT_PATIENT_MISMATCH",
                    "Authorization evidence must identify the same patient.",
                    409,
                )
            added_documents.append(extraction.model_dump(mode="json"))
        supporting_documents.extend(added_documents)
        state["supporting_documents"] = supporting_documents
        state["status"] = WorkflowStatus.RUNNING.value
        state["resume_node"] = "authorization"
        state["current_node"] = "authorization"
        state["transition_reason"] = "authorization_evidence_supplied"
        state.pop("error", None)
        self._repository.save_state(workflow_id, state)
        self._repository.add_event(
            workflow_id,
            "Human Reviewer",
            "authorization_evidence_supplied",
            {
                "extraction_ids": request.extraction_ids,
                "resumed_at": "authorization",
            },
        )
        await self._graph.ainvoke(state)

    def get_workflow(self, workflow_id: str) -> WorkflowResponse | None:
        """Return persisted workflow state and execution history."""
        return self._repository.get(workflow_id)

    def list_workflows(self) -> list[WorkflowSummary]:
        return self._repository.list()

    def get_workflow_graph(self, workflow_id: str) -> dict[str, Any] | None:
        workflow = self._repository.get(workflow_id)
        if workflow is None:
            return None
        state = workflow.state
        statuses = state.get("stage_statuses", {})
        labels = {
            "intake": "Intake",
            "extraction": "Extraction",
            "validation": "Validation",
            "determine_cob_order": "Determine COB order",
            "policy": "Policy",
            "cob": "COB",
            "claims": "Claims",
            "authorization": "Authorization",
            "gather_authorization_evidence": "Gather authorization evidence",
            "audit_output": "Audit and output",
            "reconcile_correct": "Reconcile and correct",
            "human_review": "Human review",
        }
        edges = [
            {"source": "intake", "target": "extraction"},
            {"source": "extraction", "target": "validation"},
            {"source": "validation", "target": "extraction", "condition": "retry (max 2)"},
            {"source": "validation", "target": "determine_cob_order", "condition": "passed"},
            {"source": "validation", "target": "human_review", "condition": "retry limit"},
            {"source": "determine_cob_order", "target": "policy"},
            {"source": "determine_cob_order", "target": "human_review", "condition": "coverage data missing"},
            {"source": "policy", "target": "cob"},
            {"source": "cob", "target": "claims"},
            {"source": "claims", "target": "audit_output", "condition": "reimbursement"},
            {"source": "claims", "target": "authorization", "condition": "pre-authorization"},
            {"source": "authorization", "target": "audit_output", "condition": "simulator response"},
            {"source": "authorization", "target": "gather_authorization_evidence", "condition": "NEEDS_INFO"},
            {"source": "gather_authorization_evidence", "target": "authorization", "condition": "evidence supplied"},
            {"source": "authorization", "target": "human_review", "condition": "evidence still missing"},
            {"source": "audit_output", "target": "reconcile_correct", "condition": "audit failed (max 2)"},
            {"source": "reconcile_correct", "target": "audit_output"},
            {"source": "audit_output", "target": "human_review", "condition": "correction limit"},
        ]
        node_ids = set(labels)
        for transition in self._repository.get_transitions(workflow_id):
            if transition.from_node:
                node_ids.add(transition.from_node)
            if transition.to_node:
                node_ids.add(transition.to_node)
        return {
            "workflow_id": workflow_id,
            "nodes": [
                {
                    "id": node_id,
                    "label": labels.get(node_id, node_id),
                    "status": statuses.get(node_id, "not_started"),
                    "current": node_id == state.get("current_node"),
                }
                for node_id in sorted(node_ids)
            ],
            "edges": edges,
            "transitions": [
                item.model_dump(mode="json")
                for item in self._repository.get_transitions(workflow_id)
            ],
        }

    def _build_graph(self) -> Any:
        graph = StateGraph(AgentWorkflowState)
        graph.add_node("intake", self._intake_agent)
        graph.add_node("extraction", self._extraction_agent)
        graph.add_node("validation", self._validation_agent)
        graph.add_node("determine_cob_order", self._determine_cob_order_agent)
        graph.add_node("policy", self._policy_agent)
        graph.add_node("cob", self._cob_agent)
        graph.add_node("claims", self._claims_agent)
        graph.add_node("audit_output", self._audit_output_agent)
        graph.add_node("reconcile_correct", self._reconcile_correct_agent)
        graph.add_node("human_review", self._reconciliation_human_review)
        graph.add_node("authorization", self._authorization_agent)
        graph.add_node("gather_authorization_evidence", self._gather_authorization_evidence)
        graph.add_conditional_edges(
            START,
            lambda state: state.get("resume_node", "intake"),
            {
                "intake": "intake",
                "extraction": "extraction",
                "validation": "validation",
                "determine_cob_order": "determine_cob_order",
                "policy": "policy",
                "cob": "cob",
                "claims": "claims",
                "audit_output": "audit_output",
                "authorization": "authorization",
                "gather_authorization_evidence": "gather_authorization_evidence",
            },
        )
        graph.add_conditional_edges(
            "intake",
            lambda state: "extraction" if state["status"] == "RUNNING" else END,
            {"extraction": "extraction", END: END},
        )
        graph.add_conditional_edges(
            "extraction",
            lambda state: "validation" if state["status"] == "RUNNING" else END,
            {"validation": "validation", END: END},
        )
        graph.add_conditional_edges(
            "validation",
            self._after_validation,
            {
                "extraction": "extraction",
                "determine_cob_order": "determine_cob_order",
                "human_review": "human_review",
                END: END,
            },
        )
        graph.add_conditional_edges(
            "determine_cob_order",
            self._after_cob_order,
            {"policy": "policy", "human_review": "human_review", END: END},
        )
        graph.add_conditional_edges(
            "policy",
            self._after_policy,
            {"policy": "policy", "cob": "cob", END: END},
        )
        graph.add_conditional_edges(
            "cob",
            lambda state: "claims" if state["status"] == "RUNNING" else END,
            {"claims": "claims", END: END},
        )
        graph.add_conditional_edges(
            "claims",
            self._after_claims,
            {
                "authorization": "authorization",
                "audit_output": "audit_output",
                END: END,
            },
        )
        graph.add_conditional_edges(
            "authorization",
            self._after_authorization,
            {
                "audit_output": "audit_output",
                "gather_authorization_evidence": "gather_authorization_evidence",
                "human_review": "human_review",
                END: END,
            },
        )
        graph.add_conditional_edges(
            "gather_authorization_evidence",
            lambda state: END,
            {END: END},
        )
        graph.add_conditional_edges(
            "audit_output",
            self._after_audit,
            {
                "audit_output": "audit_output",
                "reconcile_correct": "reconcile_correct",
                "human_review": "human_review",
                END: END,
            },
        )
        graph.add_conditional_edges(
            "reconcile_correct",
            lambda state: (
                "audit_output"
                if state["status"] == WorkflowStatus.RUNNING.value
                else "human_review"
                if state["status"] == WorkflowStatus.NEEDS_HUMAN_REVIEW.value
                else END
            ),
            {
                "audit_output": "audit_output",
                "human_review": "human_review",
                END: END,
            },
        )
        graph.add_edge("human_review", END)
        return graph.compile()

    @staticmethod
    def _after_policy(state: AgentWorkflowState) -> str:
        if state["status"] != "RUNNING":
            return END
        if state.get("policy_data"):
            return "cob"
        if state.get("retry_count", 0) < state.get("max_retries", MAX_API_ATTEMPTS):
            return "policy"
        return END

    @staticmethod
    def _after_audit(state: AgentWorkflowState) -> str:
        if state["status"] == WorkflowStatus.AUDIT_FAILED.value:
            if (
                state["request"].get("workflow_type")
                == WorkflowType.PRE_AUTHORIZATION.value
                or state.get("correction_iterations", 0)
                >= MAX_RECONCILIATION_CORRECTIONS
            ):
                return "human_review"
            return "reconcile_correct"
        if state["status"] == WorkflowStatus.RUNNING.value:
            return "audit_output"
        return END

    def _record(
        self,
        state: AgentWorkflowState,
        agent: str,
        decision: str,
        details: dict[str, Any],
        **updates: Any,
    ) -> AgentWorkflowState:
        updated = dict(state)
        updated.update(updates)
        updated["current_agent"] = agent
        updated["current_node"] = NODE_NAMES.get(agent, state.get("current_node"))
        updated["transition_reason"] = decision
        stage_statuses = dict(state.get("stage_statuses", {}))
        stage = STAGE_NAMES.get(agent)
        if stage:
            status = updated.get("status")
            stage_status = (
                "failed"
                if status in {WorkflowStatus.API_FAILURE.value, WorkflowStatus.AUDIT_FAILED.value}
                else "blocked"
                if status == WorkflowStatus.POLICY_DATA_MISSING.value
                else "needs_human_review"
                if status == WorkflowStatus.NEEDS_HUMAN_REVIEW.value
                else "awaiting_approval"
                if status
                in {
                    WorkflowStatus.AWAITING_CLAIM_APPROVAL.value,
                    WorkflowStatus.AWAITING_DOCUMENT_APPROVAL.value,
                }
                else "completed"
                if decision
                in {
                    "document_received",
                    "extraction_normalized",
                    "extraction_normalized_with_gemini_fallback",
                    "validation_passed",
                    "policy_validated",
                    "cob_calculated",
                    "cob_not_applicable",
                    "claims_submitted",
                    "pre_authorization_submitted",
                    "authorization_handoff",
                    "final_document_generated",
                }
                else "retrying"
                if decision in {"policy_api_retry", "claim_api_retry"}
                else "failed"
                if "failed" in decision or "error" in decision
                else "in_progress"
            )
            stage_statuses[stage] = stage_status
        stage_statuses.update(updates.get("stage_statuses", {}))
        updated["stage_statuses"] = stage_statuses
        self._repository.save_state(state["workflow_id"], updated)
        self._repository.add_event(state["workflow_id"], agent, decision, details)
        return updated

    @staticmethod
    def _after_validation(state: AgentWorkflowState) -> str:
        if state.get("status") == WorkflowStatus.NEEDS_HUMAN_REVIEW.value:
            return "human_review"
        if state.get("status") != WorkflowStatus.RUNNING.value:
            return END
        if state.get("reextraction_hints"):
            return "extraction"
        return "determine_cob_order"

    @staticmethod
    def _after_cob_order(state: AgentWorkflowState) -> str:
        if state.get("status") == WorkflowStatus.RUNNING.value:
            return "policy"
        if state.get("status") == WorkflowStatus.NEEDS_HUMAN_REVIEW.value:
            return "human_review"
        return END

    @staticmethod
    def _after_claims(state: AgentWorkflowState) -> str:
        if state.get("status") != WorkflowStatus.RUNNING.value:
            return END
        if (
            state["request"].get("workflow_type")
            == WorkflowType.PRE_AUTHORIZATION.value
        ):
            return "authorization"
        return "audit_output"

    @staticmethod
    def _after_authorization(state: AgentWorkflowState) -> str:
        if state.get("status") == WorkflowStatus.NEEDS_HUMAN_REVIEW.value:
            return "human_review"
        if state.get("authorization_missing_information"):
            return "gather_authorization_evidence"
        if state.get("status") == WorkflowStatus.RUNNING.value:
            return "audit_output"
        return END

    async def _intake_agent(self, state: AgentWorkflowState) -> AgentWorkflowState:
        extraction_id = state["request"]["extraction_id"]
        document = self._documents.get(extraction_id)
        if document is None:
            return self._record(
                state,
                "Intake Agent",
                "document_not_found",
                {"extraction_id": extraction_id},
                status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                error="The referenced document extraction does not exist.",
            )
        request = state["request"]
        patient = (
            self._patient_coverages.get(
                request["patient_id"],
                request["member_id"],
            )
            if self._patient_coverages is not None
            else None
        )
        if patient is None:
            return self._record(
                state,
                "Intake Agent",
                "patient_identity_unverified",
                {
                    "patient_id": request["patient_id"],
                    "member_id": request["member_id"],
                },
                status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                error="Patient ID and member ID do not match a configured patient record.",
            )
        if (
            not document.patient_name
            or _normalized_patient_name(document.patient_name)
            != _normalized_patient_name(patient.patient_name)
        ):
            return self._record(
                state,
                "Intake Agent",
                "patient_identity_mismatch",
                {"extraction_id": extraction_id},
                status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                error=(
                    "The document patient name does not match the configured identity "
                    "for the supplied patient and member IDs."
                ),
            )
        support_ids = state["request"].get("supporting_extraction_ids", [])
        if extraction_id in support_ids or len(support_ids) != len(set(support_ids)):
            return self._record(
                state,
                "Intake Agent",
                "document_association_invalid",
                {"reason": "A source document was listed more than once."},
                status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                error="Workflow document association is invalid.",
            )
        supporting_documents = []
        for support_id in support_ids:
            supporting = self._documents.get(support_id)
            if supporting is None:
                return self._record(
                    state,
                    "Intake Agent",
                    "supporting_document_not_found",
                    {"extraction_id": support_id},
                    status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                    error="A linked supporting document extraction does not exist.",
                )
            if (
                not document.patient_name
                or not supporting.patient_name
                or _normalized_patient_name(document.patient_name)
                != _normalized_patient_name(supporting.patient_name)
            ):
                return self._record(
                    state,
                    "Intake Agent",
                    "document_patient_mismatch",
                    {
                        "primary_extraction_id": extraction_id,
                        "supporting_extraction_id": support_id,
                    },
                    status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                    error="Linked documents do not identify the same patient.",
                )
            supporting_documents.append(supporting.model_dump(mode="json"))
        workflow_type = state["request"].get(
            "workflow_type", WorkflowType.REIMBURSEMENT.value
        )
        if workflow_type == WorkflowType.PRE_AUTHORIZATION.value and (
            document.document_type.value != "surgical_estimate"
            or not any(
                item["document_type"] == "mri_report"
                for item in supporting_documents
            )
        ):
            return self._record(
                state,
                "Intake Agent",
                "pre_authorization_evidence_missing",
                {
                    "primary_document_type": document.document_type.value,
                    "supporting_document_types": [
                        item["document_type"] for item in supporting_documents
                    ],
                },
                status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                error=(
                    "Pre-authorization requires a surgical estimate and a linked "
                    "MRI report for the same patient."
                ),
            )
        if (
            workflow_type == WorkflowType.REIMBURSEMENT.value
            and document.document_type.value != "pt_invoice"
        ):
            return self._record(
                state,
                "Intake Agent",
                "reimbursement_invoice_required",
                {"primary_document_type": document.document_type.value},
                status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                error="Retrospective reimbursement requires a PT invoice.",
            )
        query = state["request"].get("user_query")
        query_lower = query.casefold() if query else ""
        requested_tasks = [
            task
            for phrase, task in (
                ("invoice services", "extract_invoice_services_and_total"),
                ("mri findings", "summarize_only_stated_mri_findings"),
                ("cpt codes", "list_explicit_cpt_codes_and_amounts"),
            )
            if phrase in query_lower
        ]
        query_intents = (
            await asyncio.to_thread(self._llm.extract_user_query_intents, query)
            if query
            else None
        )
        intent_values = (
            query_intents.model_dump(mode="json")
            if query_intents is not None
            else {}
        )
        requested_outputs: list[str] = []
        if (
            workflow_type == WorkflowType.PRE_AUTHORIZATION.value
            and intent_values.get("determine_primary_for_surgery")
        ):
            requested_outputs.append("surgery_primary_order")
        if (
            workflow_type == WorkflowType.REIMBURSEMENT.value
            and intent_values.get("determine_primary_for_pt")
        ):
            requested_outputs.append("pt_primary_order")
        if intent_values.get("estimate_out_of_pocket"):
            requested_outputs.append("estimated_patient_cost")
        if (
            workflow_type == WorkflowType.PRE_AUTHORIZATION.value
            and intent_values.get("generate_preauth_letters_for_both_insurers")
        ):
            requested_outputs.append("preauthorization_letters")
        return self._record(
            state,
            "Intake Agent",
            "document_received",
            {
                "extraction_id": extraction_id,
                "document_type": document.document_type.value,
                "user_query_file_name": state["request"].get("user_query_file_name"),
                "user_query": query,
                "requested_tasks": requested_tasks,
                "user_query_intents": (
                    intent_values
                    if query_intents is not None
                    else None
                ),
                "requested_outputs": requested_outputs,
            },
            document=document.model_dump(mode="json"),
            supporting_documents=supporting_documents,
            user_query_intents=(
                intent_values
                if query_intents is not None
                else {}
            ),
            requested_outputs=requested_outputs,
            status=WorkflowStatus.RUNNING.value,
        )

    async def _extraction_agent(
        self, state: AgentWorkflowState
    ) -> AgentWorkflowState:
        document = {
            **state["document"],
            "services": [
                dict(item) for item in state["document"].get("services", [])
            ],
        }
        source_by_method = {
            "local_tesseract": EvidenceSource.TESSERACT.value,
            "pdf_text": EvidenceSource.PDF_TEXT.value,
            "gemini_vision": EvidenceSource.GEMINI.value,
            "tesseract+gemini_vision": EvidenceSource.TESSERACT.value,
            "local": EvidenceSource.PLAIN_TEXT.value,
        }
        default_source = source_by_method.get(
            document.get("extraction_method"), EvidenceSource.PLAIN_TEXT.value
        )
        provenance = document.setdefault("field_provenance", {})
        for index, service in enumerate(document["services"]):
            if not service.get("cpt_code"):
                suggestion = suggest_cpt(service.get("description", ""))
                if suggestion is not None:
                    service["cpt_code"] = suggestion.code
                    service["cpt_code_origin"] = suggestion.origin.value
                    service["cpt_code_verified"] = False
                    description_field = f"services[{index}].description"
                    description_provenance = provenance.get(description_field, {})
                    provenance[f"services[{index}].cpt_code"] = FieldProvenance(
                        source=description_provenance.get("source", default_source),
                        confidence=min(
                            0.6,
                            description_provenance.get("confidence", 0.6),
                        ),
                        source_text=description_provenance.get(
                            "source_text", service["description"]
                        ),
                    ).model_dump(mode="json")
        diagnosis = document.get("diagnosis")
        document["icd10_suggestions"] = [
            item.model_dump(mode="json") for item in suggest_icd10(diagnosis)
        ]
        flags = list(document.get("extraction_flags", []))
        if not diagnosis and "diagnosis_missing" not in flags:
            flags.append("diagnosis_missing")
        document["extraction_flags"] = flags
        if diagnosis:
            diagnosis_source = provenance.get("diagnosis", {})
            for index, suggestion in enumerate(document["icd10_suggestions"]):
                provenance[f"icd10_suggestions[{index}].code"] = FieldProvenance(
                    source=diagnosis_source.get("source", default_source),
                    confidence=min(
                        0.6,
                        diagnosis_source.get("confidence", 0.6),
                    ),
                    source_text=diagnosis_source.get("source_text", diagnosis),
                ).model_dump(mode="json")
        metadata = {
            "document_type": document["document_type"],
            "validation_status": document["validation_status"],
            "missing_fields": document["missing_fields"],
            "validation_issues": document["validation_issues"],
            "extraction_confidence": document["extraction_confidence"],
        }
        review = None
        review_error: str | None = None
        try:
            review = await asyncio.to_thread(self._llm.review_extraction, metadata)
        except (APIError, httpx.HTTPError, ValidationError, ValueError, RuntimeError) as error:
            review_error = str(error)
            self._repository.add_event(
                state["workflow_id"],
                "Extraction Agent",
                "gemini_review_failed_deterministic_fallback",
                {"error": review_error},
            )

        request = state["request"]
        normalized_claim = self._normalize_claim(request, document)

        return self._record(
            state,
            "Extraction Agent",
            (
                "extraction_normalized_with_gemini_fallback"
                if review_error
                else "extraction_normalized"
            ),
            {
                "amount_present": normalized_claim["billed_amount"] is not None,
                "service_date_present": normalized_claim["service_date"] is not None,
                "llm_review_executed": review is not None,
                "gemini_review_error": review_error,
                "reextraction_hints": list(state.get("reextraction_hints", [])),
            },
            document=document,
            normalized_claim=normalized_claim,
            llm_review=review,
            last_reextraction_hints=list(state.get("reextraction_hints", [])),
            reextraction_hints=[],
            status=WorkflowStatus.RUNNING.value,
        )

    @staticmethod
    def _normalize_claim(
        request: dict[str, Any], document: dict[str, Any]
    ) -> dict[str, Any]:
        amount = document.get("total_amount")
        if amount is None:
            amounts = [
                Decimal(item["amount"])
                for item in document.get("services", [])
                if item.get("amount") is not None
            ]
            if amounts:
                amount = str(sum(amounts, Decimal(0)))
        service_date = request.get("service_date")
        if request.get("workflow_type") != WorkflowType.PRE_AUTHORIZATION.value:
            service_date = service_date or (
                document.get("service_dates") or [None]
            )[0]
            if service_date is None:
                service_date = next(
                    (
                        item.get("service_date")
                        for item in document.get("services", [])
                        if item.get("service_date")
                    ),
                    None,
                )
        return {
            "patient_id": request["patient_id"],
            "member_id": request["member_id"],
            "service_code": request["service_code"].upper(),
            "service_date": service_date,
            "billed_amount": amount,
        }

    def _validation_agent(self, state: AgentWorkflowState) -> AgentWorkflowState:
        document = state["document"]
        claim = state["normalized_claim"]
        request = state["request"]
        issues = list(document["missing_fields"]) + list(document["validation_issues"])
        issues.extend(self._cross_document_validation(state))
        if document["validation_status"] != "valid" and not issues:
            issues.append("Document extraction requires review.")
        if request.get("workflow_type") == WorkflowType.PRE_AUTHORIZATION.value:
            estimate_services = document.get("services", [])
            if not any(
                item.get("document_type") == "mri_report"
                and item.get("diagnosis")
                and item.get("medical_findings")
                and item.get("validation_status") == "valid"
                for item in state.get("supporting_documents", [])
            ):
                issues.append("A valid MRI report with clinical findings is required.")
            if not estimate_services or any(
                not item.get("cpt_code") or item.get("cpt_code_origin") != "explicit"
                for item in estimate_services
            ):
                issues.append("Surgical estimate must document explicit procedure codes.")
        elif document.get("document_type") != "pt_invoice":
            issues.append("Retrospective reimbursement requires a PT invoice.")
        if (
            not claim.get("billed_amount")
            or Decimal(claim["billed_amount"]) <= Decimal("0")
        ):
            issues.append("A claim amount could not be extracted.")
        if (
            request.get("workflow_type") != WorkflowType.PRE_AUTHORIZATION.value
            and not claim.get("service_date")
        ):
            issues.append("A service date could not be identified.")
        if issues:
            iteration = state.get("validation_iterations", 0)
            hints = self._targeted_reextraction_hints(issues)
            if iteration < 2:
                return self._record(
                    state,
                    "Validation Agent",
                    "validation_reextraction_requested",
                    {
                        "iteration": iteration + 1,
                        "max_iterations": 2,
                        "issues": issues,
                        "targeted_hints": hints,
                    },
                    status=WorkflowStatus.RUNNING.value,
                    error="Cross-document validation requested targeted re-extraction.",
                    validation_iterations=iteration + 1,
                    reextraction_hints=hints,
                )
            return self._record(
                state,
                "Validation Agent",
                "validation_failed",
                {"issues": issues},
                status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                error="Document validation is incomplete or inconsistent.",
                resume_node="validation",
                reextraction_hints=[],
            )
        if state.get("validation_iterations"):
            self._repository.add_event(
                state["workflow_id"],
                "Validation Agent",
                "validation_reextraction_resolved",
                {
                    "iterations": state.get("validation_iterations", 0),
                    "hints": state.get("last_reextraction_hints", []),
                },
            )
        return self._record(
            state,
            "Validation Agent",
            "validation_passed",
            {"service_code": claim["service_code"]},
            status=WorkflowStatus.RUNNING.value,
        )

    @staticmethod
    def _cross_document_validation(state: AgentWorkflowState) -> list[str]:
        if (
            state["request"].get("workflow_type")
            != WorkflowType.PRE_AUTHORIZATION.value
        ):
            return []
        estimate = state["document"]
        mri_documents = [
            item
            for item in state.get("supporting_documents", [])
            if item.get("document_type") == "mri_report"
        ]
        issues: list[str] = []
        estimate_patient = estimate.get("patient_name")
        for mri in mri_documents:
            mri_patient = mri.get("patient_name")
            if (
                not estimate_patient
                or not mri_patient
                or _normalized_patient_name(estimate_patient)
                != _normalized_patient_name(mri_patient)
            ):
                issues.append("Patient identity differs between estimate and MRI.")

        services = estimate.get("services", [])
        amounts = [
            Decimal(str(item["amount"]))
            for item in services
            if item.get("amount") is not None
        ]
        total = estimate.get("total_amount")
        if total is None or len(amounts) != len(services):
            issues.append("Estimate total or one or more service line amounts are missing.")
        elif sum(amounts, Decimal("0")) != Decimal(str(total)):
            issues.append("Estimate total does not equal the sum of its service lines.")

        if not mri_documents:
            return issues
        diagnosis_text = " ".join(
            [
                str(mri_documents[0].get("diagnosis") or ""),
                *[
                    str(item)
                    for item in mri_documents[0].get("medical_findings", [])
                ],
            ]
        ).casefold()
        support_terms = {
            "29888": ("acl tear", "anterior cruciate ligament", "acl reconstruction"),
            "29881": ("meniscus tear", "meniscal tear", "meniscectomy"),
        }
        for service in services:
            code = service.get("cpt_code")
            terms = support_terms.get(code)
            if terms and not any(term in diagnosis_text for term in terms):
                issues.append(
                    f"MRI diagnosis/findings do not support estimate CPT {code}."
                )
            elif not mri_documents[0].get("diagnosis") and code:
                issues.append(
                    f"MRI diagnosis is missing for estimate CPT {code}."
                )
        return list(dict.fromkeys(issues))

    @staticmethod
    def _targeted_reextraction_hints(issues: list[str]) -> list[str]:
        hints: list[str] = []
        for issue in issues:
            lowered = issue.casefold()
            if "patient" in lowered:
                hints.append("Re-read patient name from the estimate and linked MRI.")
            if "diagnosis" in lowered or "cpt" in lowered or "procedure" in lowered:
                hints.append(
                    "Re-read only the printed MRI diagnosis/findings and explicit estimate CPTs."
                )
            if "total" in lowered or "line" in lowered or "amount" in lowered:
                hints.append(
                    "Re-read estimate line amounts and total; preserve exact printed currency values."
                )
            if "missing" in lowered or "required" in lowered or "could not" in lowered:
                hints.append("Re-check missing required fields against the source documents.")
        return list(dict.fromkeys(hints)) or [
            "Re-extract the fields named in the validation issues without inference."
        ]

    async def _determine_cob_order_agent(
        self,
        state: AgentWorkflowState,
    ) -> AgentWorkflowState:
        request = dict(state["request"])
        selected_insurers = [request["primary_insurer_id"]]
        if request.get("secondary_enabled") and request.get("secondary_insurer_id"):
            selected_insurers.append(request["secondary_insurer_id"])
        if self._known_insurer_ids is not None and any(
            insurer_id not in self._known_insurer_ids
            for insurer_id in selected_insurers
        ):
            return self._record(
                state,
                "COB Order Agent",
                "cob_order_deferred_to_policy_lookup",
                {
                    "insurer_ids": selected_insurers,
                    "reason": "An insurer ID is not in the mock insurer registry.",
                },
                coverage_explanation=(
                    "COB order could not be determined because insurer configuration "
                    "is missing; policy lookup will report the unavailable insurer."
                ),
                status=WorkflowStatus.RUNNING.value,
            )
        patient = (
            self._patient_coverages.get(
                request["patient_id"],
                request["member_id"],
            )
            if self._patient_coverages is not None
            else None
        )
        decision = determine_cob_order(
            patient,
            member_id=request["member_id"],
            requested_primary=request["primary_insurer_id"],
            requested_secondary=request.get("secondary_insurer_id"),
            secondary_enabled=bool(request.get("secondary_enabled")),
        )
        if decision.determined and request.get("manual_cob_override"):
            warning = (
                "A manual payer-order override was applied. Confirm the selected "
                "order with both insurers before relying on it."
            )
            decision = decision.model_copy(
                update={
                    "primary_insurer_id": request["primary_insurer_id"],
                    "secondary_insurer_id": (
                        request.get("secondary_insurer_id")
                        if request.get("secondary_enabled")
                        else None
                    ),
                    "strategy": "manual_override",
                    "rationale": (
                        "Manual payer order selected by the user. The coverage-role "
                        f"rule would otherwise be: {decision.rationale}"
                    ),
                    "confidence": min(decision.confidence, 0.5),
                    "manual_override": True,
                    "warning": warning,
                }
            )
        if not decision.determined:
            return self._record(
                state,
                "COB Order Agent",
                "cob_order_inputs_missing",
                {
                    "rationale": decision.rationale,
                    "confidence": decision.confidence,
                    "strategy": decision.strategy,
                },
                cob_order=decision.model_dump(mode="json"),
                coverage_explanation=decision.rationale,
                status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                error="Patient coverage data is insufficient to determine COB order.",
            )
        request["primary_insurer_id"] = decision.primary_insurer_id
        request["secondary_insurer_id"] = decision.secondary_insurer_id
        request["secondary_enabled"] = decision.secondary_insurer_id is not None
        return self._record(
            state,
            "COB Order Agent",
            "cob_order_determined",
            {
                "primary_insurer_id": decision.primary_insurer_id,
                "secondary_insurer_id": decision.secondary_insurer_id,
                "strategy": decision.strategy,
                "rationale": decision.rationale,
                "confidence": decision.confidence,
            },
            request=request,
            cob_order=decision.model_dump(mode="json"),
            coverage_explanation=decision.rationale,
            status=WorkflowStatus.RUNNING.value,
        )

    async def _policy_agent(self, state: AgentWorkflowState) -> AgentWorkflowState:
        request = state["request"]
        claim = state["normalized_claim"]
        attempt = state.get("retry_count", 0) + 1
        try:
            primary_id = request["primary_insurer_id"]
            primary = await self._get_policy_data(
                state["workflow_id"], primary_id, request["member_id"], claim["service_date"]
            )
            secondary = None
            if request.get("secondary_enabled"):
                secondary_id = request.get("secondary_insurer_id")
                if not secondary_id:
                    return self._record(
                        state,
                        "Policy Agent",
                        "policy_data_missing",
                        {"reason": "Secondary coverage is enabled without an insurer ID."},
                        status=WorkflowStatus.POLICY_DATA_MISSING.value,
                        error="Secondary insurer information is missing.",
                    )
                secondary = await self._get_policy_data(
                    state["workflow_id"], secondary_id, request["member_id"], claim["service_date"]
                )
            currencies = {
                primary["benefits"]["currency"],
                *(
                    [secondary["benefits"]["currency"]]
                    if secondary is not None
                    else []
                ),
            }
            if currencies != {"INR"}:
                return self._record(
                    state,
                    "Policy Agent",
                    "policy_currency_mismatch",
                    {
                        "configured_currencies": sorted(currencies),
                        "claim_currency": "INR",
                    },
                    status=WorkflowStatus.POLICY_DATA_MISSING.value,
                    error=(
                        "The configured insurer benefits are not denominated in INR. "
                        "No exchange rate or conversion rule is configured, so "
                        "calculation and claim submission were stopped."
                    ),
                )
            service_code = claim["service_code"]
            exclusion_explanation: str | None = None
            if (
                secondary is not None
                and service_code
                not in secondary["benefits"]["covered_service_codes"]
            ):
                secondary_id = request["secondary_insurer_id"]
                excluded_plan = secondary["benefits"]["plan_id"]
                exclusion_explanation = (
                    f"{excluded_plan} ({secondary_id}) excludes {service_code}; "
                    "the claim will proceed with primary coverage only."
                )
                self._repository.add_event(
                    state["workflow_id"],
                    "Policy Agent",
                    "secondary_coverage_excluded",
                    {
                        "insurer_id": secondary_id,
                        "plan_id": excluded_plan,
                        "service_code": service_code,
                        "reason": exclusion_explanation,
                    },
                )
                secondary = None
            if not primary["eligibility"]["eligible"] or (
                secondary is not None and not secondary["eligibility"]["eligible"]
            ):
                return self._record(
                    state,
                    "Policy Agent",
                    "eligibility_review_required",
                    {
                        "primary_eligible": primary["eligibility"]["eligible"],
                        "secondary_eligible": (
                            secondary["eligibility"]["eligible"] if secondary else None
                        ),
                    },
                    status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                    error="A configured insurer reported the member as ineligible.",
                )
            primary_auth_required = service_code in primary["authorization"][
                "required_service_codes"
            ]
            requested_procedure_codes = {
                item.get("cpt_code")
                for item in state["document"].get("services", [])
                if item.get("cpt_code")
            }
            primary_auth_required = primary_auth_required or bool(
                requested_procedure_codes
                & set(primary["authorization"]["required_service_codes"])
            )
            secondary_auth_required = bool(
                secondary
                and service_code
                in secondary["authorization"]["required_service_codes"]
            )
            if secondary is not None:
                secondary_auth_required = secondary_auth_required or bool(
                    requested_procedure_codes
                    & set(secondary["authorization"]["required_service_codes"])
                )
            if (
                (primary_auth_required or secondary_auth_required)
                and request.get("workflow_type")
                != WorkflowType.PRE_AUTHORIZATION.value
            ):
                return self._record(
                    state,
                    "Policy Agent",
                    "pre_authorization_review_required",
                    {
                        "primary_required": primary_auth_required,
                        "secondary_required": secondary_auth_required,
                    },
                    status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                    error="Required pre-authorization evidence was not supplied.",
                )
        except InsurerToolError as error:
            status = (
                WorkflowStatus.RUNNING.value
                if error.recoverable and attempt < MAX_API_ATTEMPTS
                else (
                    WorkflowStatus.POLICY_DATA_MISSING.value
                    if error.status_code == 404
                    else WorkflowStatus.API_FAILURE.value
                )
            )
            return self._record(
                state,
                "Policy Agent",
                "policy_api_retry" if status == "RUNNING" else "policy_api_failed",
                {
                    "attempt": attempt,
                    "max_attempts": MAX_API_ATTEMPTS,
                    "recoverable": error.recoverable,
                    "status_code": error.status_code,
                    "error": str(error),
                },
                retry_count=attempt,
                status=status,
                error=str(error),
            )
        except (ValueError, TypeError) as error:
            return self._record(
                state,
                "Policy Agent",
                "policy_data_missing",
                {"error": str(error)},
                status=WorkflowStatus.POLICY_DATA_MISSING.value,
                error="Required insurer policy information is missing or invalid.",
            )

        effective_request = dict(request)
        coverage_explanation = state.get("coverage_explanation", "")
        if exclusion_explanation:
            effective_request["secondary_requested"] = True
            effective_request["secondary_enabled"] = False
            coverage_explanation = " ".join(
                item for item in (coverage_explanation, exclusion_explanation) if item
            )
        return self._record(
            state,
            "Policy Agent",
            "policy_validated",
            {
                "primary_insurer_id": primary_id,
                "secondary_enabled": secondary is not None,
                "secondary_exclusion": exclusion_explanation,
            },
            request=effective_request,
            policy_data={"primary": primary, "secondary": secondary},
            coverage_explanation=coverage_explanation,
            retry_count=0,
            status=WorkflowStatus.RUNNING.value,
        )

    async def _get_policy_data(
        self,
        workflow_id: str,
        insurer_id: str,
        member_id: str,
        service_date: str | None,
    ) -> dict[str, Any]:
        eligibility = await self.tools.eligibility(
            workflow_id,
            insurer_id,
            EligibilityRequest(
                member_id=member_id,
                service_date=date.fromisoformat(service_date) if service_date else None,
            ),
        )
        benefits = await self.tools.benefits(workflow_id, insurer_id)
        authorization = await self.tools.authorization_rules(workflow_id, insurer_id)
        if not benefits.covered_service_codes or benefits.deductible_remaining is None:
            raise ValueError(f"Insurer {insurer_id} did not return complete benefits.")
        return {
            "eligibility": eligibility.model_dump(mode="json"),
            "benefits": benefits.model_dump(mode="json"),
            "authorization": authorization.model_dump(mode="json"),
        }

    def _cob_agent(self, state: AgentWorkflowState) -> AgentWorkflowState:
        if state["request"].get("workflow_type") == WorkflowType.PRE_AUTHORIZATION.value:
            return self._record(
                state,
                "COB Agent",
                "cob_not_applicable",
                {"reason": "A pre-authorization estimate is not an incurred claim."},
                status=WorkflowStatus.AWAITING_CLAIM_APPROVAL.value,
                resume_node="claims",
                stage_statuses={
                    "cob": "not_applicable",
                    "claims": "awaiting_approval",
                },
            )
        policy_data = state["policy_data"]
        primary = policy_data["primary"]["benefits"]
        secondary_data = policy_data.get("secondary")
        primary_rules = self._to_plan_rules(primary)
        secondary_rules = (
            self._to_plan_rules(secondary_data["benefits"])
            if secondary_data is not None
            else None
        )
        claim_data = state["normalized_claim"]
        claim = Claim(
            claim_id=str(uuid4()),
            patient_id=claim_data["patient_id"],
            service_code=claim_data["service_code"],
            billed_amount=Decimal(claim_data["billed_amount"]),
        )
        result = COBEngine(
            {
                claim.patient_id: PatientCoverage(
                    primary_policy=primary_rules,
                    secondary_policy=secondary_rules,
                    secondary_enabled=secondary_rules is not None,
                )
            },
            self._accumulators,
            persist_accumulators=False,
        ).process_claim(
            claim,
            plan_year=(
                date.fromisoformat(claim_data["service_date"]).year
                if claim_data.get("service_date")
                else date.today().year
            ),
        )
        if result.status != "processed":
            return self._record(
                state,
                "COB Agent",
                "policy_data_missing",
                {"review_reasons": list(result.review_reasons)},
                financial_result=result.to_dict(),
                status=WorkflowStatus.POLICY_DATA_MISSING.value,
                error="The deterministic COB engine requires additional policy information.",
            )
        return self._record(
            state,
            "COB Agent",
            "cob_calculated",
            {
                "claim_id": claim.claim_id,
                "engine": "COBEngine",
                "primary_payment": str(result.primary_payment),
                "secondary_payment": str(result.secondary_payment),
            },
            financial_result=result.to_dict(),
            status=WorkflowStatus.AWAITING_CLAIM_APPROVAL.value,
            resume_node="claims",
            stage_statuses={"cob": "completed", "claims": "awaiting_approval"},
        )

    async def _claims_agent(self, state: AgentWorkflowState) -> AgentWorkflowState:
        if not state.get("claim_approved"):
            return self._record(
                state,
                "Claims Agent",
                "claim_approval_required",
                {},
                status=WorkflowStatus.AWAITING_CLAIM_APPROVAL.value,
                resume_node="claims",
            )
        claim_data = state["normalized_claim"]
        if state["request"].get("workflow_type") == WorkflowType.PRE_AUTHORIZATION.value:
            return self._record(
                state,
                "Claims Agent",
                "authorization_handoff",
                {"resume_node": "authorization"},
                resume_node="authorization",
                status=WorkflowStatus.RUNNING.value,
            )
        try:
            primary_request = PrimaryClaimRequest(
                member_id=claim_data["member_id"],
                service_code=claim_data["service_code"],
                service_date=date.fromisoformat(claim_data["service_date"]),
                billed_amount=Decimal(claim_data["billed_amount"]),
                currency="INR",
            )
            primary_request = primary_request.model_copy(
                update={
                    "idempotency_key": self._claim_idempotency_key(
                        state["workflow_id"],
                        "primary",
                        primary_request.model_dump(mode="json"),
                    )
                }
            )
            primary = await self._claim_api_with_retries(
                state,
                "primary",
                lambda: self.tools.submit_primary(
                    state["workflow_id"],
                    state["request"]["primary_insurer_id"],
                    primary_request,
                ),
            )
            primary_eob = await self._claim_api_with_retries(
                state,
                "eob",
                lambda: self.tools.get_eob(
                    state["workflow_id"],
                    state["request"]["primary_insurer_id"],
                    primary["claim_id"],
                ),
            )
            secondary = None
            if state["request"].get("secondary_enabled"):
                secondary_request = SecondaryClaimRequest(
                    primary_claim_id=primary["claim_id"],
                    member_id=claim_data["member_id"],
                    currency="INR",
                )
                secondary_request = secondary_request.model_copy(
                    update={
                        "idempotency_key": self._claim_idempotency_key(
                            state["workflow_id"],
                            "secondary",
                            secondary_request.model_dump(mode="json"),
                        )
                    }
                )
                secondary = await self._claim_api_with_retries(
                    state,
                    "secondary",
                    lambda: self.tools.submit_secondary(
                        state["workflow_id"],
                        state["request"]["secondary_insurer_id"],
                        secondary_request,
                    ),
                )
        except InsurerToolError as error:
            return self._record(
                state,
                "Claims Agent",
                "claim_api_failed",
                {
                    "recoverable": error.recoverable,
                    "status_code": error.status_code,
                    "error": str(error),
                },
                status=WorkflowStatus.API_FAILURE.value,
                error=str(error),
            )
        return self._record(
            state,
            "Claims Agent",
            "claims_submitted",
            {
                "primary_claim_id": primary["claim_id"],
                "secondary_claim_id": secondary.get("claim_id") if secondary else None,
            },
            claim_results={
                "primary": primary,
                "primary_eob": primary_eob,
                "secondary": secondary,
            },
            status=WorkflowStatus.RUNNING.value,
        )

    async def _authorization_agent(
        self, state: AgentWorkflowState
    ) -> AgentWorkflowState:
        attempt = state.get("authorization_attempts", 0) + 1
        claim = state["normalized_claim"]
        service_code = claim["service_code"]
        insurer_targets = [
            (
                "primary",
                state["request"]["primary_insurer_id"],
                state["policy_data"]["primary"],
            )
        ]
        if (
            state["request"].get("secondary_enabled")
            and state["request"].get("secondary_insurer_id")
            and state["policy_data"].get("secondary")
        ):
            insurer_targets.append(
                (
                    "secondary",
                    state["request"]["secondary_insurer_id"],
                    state["policy_data"]["secondary"],
                )
            )
        estimate_services = state["document"].get("services", [])
        procedures = [
            {
                "code": item["cpt_code"],
                "amount": Decimal(item["amount"]),
            }
            for item in estimate_services
            if item.get("cpt_code") and item.get("amount") is not None
        ]
        if not procedures:
            procedures = [
                {
                    "code": service_code,
                    "amount": Decimal(claim["billed_amount"]),
                }
            ]
        mri = next(
            (
                item
                for item in state.get("supporting_documents", [])
                if item.get("document_type") == "mri_report"
            ),
            {},
        )
        results: list[dict[str, Any]] = []
        missing_information: set[str] = set()
        try:
            for role, insurer_id, coverage in insurer_targets:
                required_codes = set(
                    coverage["authorization"]["required_service_codes"]
                )
                for procedure in procedures:
                    code = procedure["code"]
                    required = service_code in required_codes or code in required_codes
                    if not required:
                        results.append(
                            {
                                "insurer_id": insurer_id,
                                "plan_id": coverage["benefits"]["plan_id"],
                                "role": role,
                                "procedure_code": code,
                                "required": False,
                                "status": "not_required",
                                "simulated": True,
                            }
                        )
                        self._repository.add_event(
                            state["workflow_id"],
                            "Authorization Agent",
                            "pre_authorization_not_required",
                            {
                                "insurer_id": insurer_id,
                                "role": role,
                                "procedure_code": code,
                                "reason": (
                                    "The configured policy rules do not require "
                                    "authorization."
                                ),
                            },
                        )
                        continue
                    authorization_request = PreAuthorizationRequest(
                        member_id=claim["member_id"],
                        service_code=service_code,
                        procedure_codes=[code],
                        requested_amount=procedure["amount"],
                        diagnosis=mri.get("diagnosis"),
                        medical_findings=mri.get("medical_findings", []),
                        currency="INR",
                    )
                    response = await self.tools.submit_pre_authorization(
                        state["workflow_id"],
                        insurer_id,
                        authorization_request,
                    )
                    response["role"] = role
                    results.append(response)
                    missing_information.update(
                        response.get("missing_information", [])
                    )
                    self._repository.add_event(
                        state["workflow_id"],
                        "Authorization Agent",
                        "pre_authorization_result_received",
                        {
                            "attempt": attempt,
                            "insurer_id": insurer_id,
                            "plan_id": coverage["benefits"]["plan_id"],
                            "role": role,
                            "procedure_code": code,
                            "requested_amount": str(procedure["amount"]),
                            "decision": response["status"],
                            "simulated": response["simulated"],
                            "missing_information": response.get(
                                "missing_information", []
                            ),
                        },
                    )
        except InsurerToolError as error:
            return self._record(
                state,
                "Authorization Agent",
                "pre_authorization_api_failed",
                {
                    "attempt": attempt,
                    "recoverable": error.recoverable,
                    "status_code": error.status_code,
                    "error": str(error),
                },
                authorization_attempts=attempt,
                status=WorkflowStatus.API_FAILURE.value,
                error=str(error),
            )

        insurer_results = []
        for role, insurer_id, coverage in insurer_targets:
            authorizations = [
                item for item in results if item.get("insurer_id") == insurer_id
            ]
            insurer_results.append(
                {
                    "role": role,
                    "insurer_id": insurer_id,
                    "plan_id": coverage["benefits"]["plan_id"],
                    "status": _preauthorization_status(
                        {item["status"] for item in authorizations}
                    ),
                    "simulated": all(
                        item.get("simulated", True) is True
                        for item in authorizations
                    ),
                    "missing_information": sorted(
                        {
                            missing
                            for item in authorizations
                            for missing in item.get("missing_information", [])
                        }
                    ),
                    "authorizations": authorizations,
                }
            )
        overall_status = _preauthorization_status(
            {item["status"] for item in results}
        )
        aggregate = {
            "status": overall_status,
            "simulated": all(
                item.get("simulated", True) is True for item in results
            ),
            "insurer_id": state["request"]["primary_insurer_id"],
            "plan_id": state["policy_data"]["primary"]["benefits"]["plan_id"],
            "insurer_results": insurer_results,
            "currency": "INR",
            "service_code": service_code,
            "procedure_codes": [
                procedure["code"] for procedure in procedures
            ],
            "requested_amount": claim["billed_amount"],
            "request_id": next(
                (item.get("request_id") for item in results if item.get("request_id")),
                None,
            ),
            "authorizations": results,
            "missing_information": sorted(missing_information),
            "disclaimer": (
                "Simulated assessment only. It is not an actual insurer "
                "authorization or guarantee of payment."
            ),
        }
        missing_list = sorted(missing_information)
        if missing_list:
            cannot_retry = attempt >= MAX_API_ATTEMPTS
            return self._record(
                state,
                "Authorization Agent",
                (
                    "authorization_human_review_required"
                    if cannot_retry
                    else "authorization_needs_information"
                ),
                {
                    "attempt": attempt,
                    "reason": "The simulator requested additional clinical evidence.",
                    "missing_information": missing_list,
                    "before": {
                        "supporting_document_count": len(
                            state.get("supporting_documents", [])
                        )
                    },
                    "after": {
                        "authorization_status": overall_status,
                        "supporting_document_count": len(
                            state.get("supporting_documents", [])
                        ),
                    },
                },
                authorization_attempts=attempt,
                authorization_missing_information=missing_list,
                pre_authorization_result=aggregate,
                status=(
                    WorkflowStatus.NEEDS_HUMAN_REVIEW.value
                    if cannot_retry
                    else WorkflowStatus.RUNNING.value
                ),
                error=(
                    "The insurer simulator still requires additional evidence."
                    if cannot_retry
                    else None
                ),
            )
        return self._record(
            state,
            "Authorization Agent",
            "pre_authorization_completed",
            {
                "attempt": attempt,
                "decision": overall_status,
                "simulated": aggregate["simulated"],
                "procedure_count": len(results),
            },
            authorization_attempts=attempt,
            authorization_missing_information=[],
            pre_authorization_result=aggregate,
            status=WorkflowStatus.RUNNING.value,
        )

    def _gather_authorization_evidence(
        self, state: AgentWorkflowState
    ) -> AgentWorkflowState:
        missing = state.get("authorization_missing_information", [])
        return self._record(
            state,
            "Evidence Gathering Agent",
            "authorization_evidence_requested",
            {
                "reason": "The insurer simulator requested additional information.",
                "missing_information": missing,
                "before": {
                    "supporting_document_count": len(
                        state.get("supporting_documents", [])
                    )
                },
                "after": {"awaiting_user_evidence": True},
            },
            resume_node="authorization",
            status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
            error=(
                "Provide the requested evidence through the authorization-evidence "
                "endpoint to resume the simulated pre-authorization."
            ),
        )

    @staticmethod
    def _claim_idempotency_key(
        workflow_id: str,
        claim_role: str,
        payload: dict[str, Any],
    ) -> str:
        canonical_payload = {
            key: value for key, value in payload.items() if key != "idempotency_key"
        }
        digest = hashlib.sha256(
            json.dumps(
                canonical_payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()[:40]
        return f"{workflow_id}:{claim_role}:{digest}"

    async def _claim_api_with_retries(
        self,
        state: AgentWorkflowState,
        role: str,
        operation: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        for attempt in range(1, MAX_API_ATTEMPTS + 1):
            self._repository.add_event(
                state["workflow_id"],
                "Claims Agent",
                "claim_api_attempt_started",
                {
                    "claim_role": role,
                    "attempt": attempt,
                    "max_attempts": MAX_API_ATTEMPTS,
                },
            )
            try:
                result = await operation()
            except InsurerToolError as error:
                state.setdefault("claim_retry_attempts", {})[role] = attempt
                self._repository.add_event(
                    state["workflow_id"],
                    "Claims Agent",
                    "claim_api_attempt_failed",
                    {
                        "claim_role": role,
                        "attempt": attempt,
                        "max_attempts": MAX_API_ATTEMPTS,
                        "recoverable": error.recoverable,
                        "status_code": error.status_code,
                        "error": str(error),
                    },
                )
                if not error.recoverable or attempt == MAX_API_ATTEMPTS:
                    raise
                await asyncio.sleep(0.1 * (2 ** (attempt - 1)))
            else:
                state.setdefault("claim_retry_attempts", {})[role] = attempt
                self._repository.add_event(
                    state["workflow_id"],
                    "Claims Agent",
                    "claim_api_attempt_succeeded",
                    {"claim_role": role, "attempt": attempt},
                )
                return result
        raise RuntimeError(f"Claim API retry loop exhausted unexpectedly for {role}.")

    def _audit_output_agent(self, state: AgentWorkflowState) -> AgentWorkflowState:
        if not state.get("document_approved"):
            is_pre_authorization = (
                state["request"].get("workflow_type")
                == WorkflowType.PRE_AUTHORIZATION.value
            )
            report: ReconciliationReport | None = None
            if is_pre_authorization:
                audit_errors = self._audit_pre_authorization(state)
                if not audit_errors:
                    financial_result, estimate_basis, report = (
                        simulate_pre_authorization_cost_share(
                            state,
                            self._accumulators,
                        )
                    )
                    audit_errors.extend(
                        item.message for item in report.discrepancies
                    )
                    if report.passed:
                        state = {
                            **state,
                            "financial_result": financial_result,
                            "reconciliation_report": report.model_dump(
                                mode="json"
                            ),
                            "financial_estimate_basis": estimate_basis,
                        }
            else:
                report = self._reconciliation_report(state)
                audit_errors = self._audit(state)
                audit_errors.extend(
                    item.message for item in report.discrepancies
                )
                audit_errors = list(dict.fromkeys(audit_errors))
                known_messages = {
                    item.message for item in report.discrepancies
                }
                additional_issues = [
                    issue for issue in audit_errors if issue not in known_messages
                ]
                if additional_issues:
                    report = report.model_copy(
                        update={
                            "passed": False,
                            "discrepancies": [
                                *report.discrepancies,
                                *[
                                    ReconciliationDiscrepancy(
                                        code=DiscrepancyCode.LEDGER_MISMATCH,
                                        object_name="financial_ledger",
                                        message=issue,
                                    )
                                    for issue in additional_issues
                                ],
                            ],
                        }
                    )
            if audit_errors or (report is not None and not report.passed):
                failed_state = dict(state)
                failed_state.pop("generated_document", None)
                details: dict[str, Any] = {"issues": audit_errors}
                updates: dict[str, Any] = {}
                if report is not None:
                    report_dict = report.model_dump(mode="json")
                    details["reconciliation_report"] = report_dict
                    updates["reconciliation_report"] = report_dict
                return self._record(
                    failed_state,
                    "Audit and Output Agent",
                    "audit_failed",
                    details,
                    status=WorkflowStatus.AUDIT_FAILED.value,
                    error="Financial ledger and claim consistency checks failed.",
                    **updates,
                )
            if not is_pre_authorization and not state.get(
                "cob_accumulators_persisted"
            ):
                self._persist_accepted_cob(state)
            audited_state = dict(state)
            if report is not None:
                audited_state["reconciliation_report"] = report.model_dump(
                    mode="json"
                )
            return self._record(
                audited_state,
                "Audit and Output Agent",
                "document_approval_required",
                {
                    "checks_passed": (
                        [
                            "authorization_consistency",
                            "financial_estimate_reconciliation",
                        ]
                        if is_pre_authorization
                        else ["financial_ledger", "claim_consistency"]
                    )
                },
                status=WorkflowStatus.AWAITING_DOCUMENT_APPROVAL.value,
                resume_node="audit_output",
                cob_accumulators_persisted=(
                    True
                    if not is_pre_authorization
                    else state.get("cob_accumulators_persisted", False)
                ),
            )

        document = {
            "workflow_id": state["workflow_id"],
            "status": "completed",
            "claim": state["normalized_claim"],
            "financial_breakdown": state.get("financial_result"),
            "claim_adjudications": state.get("claim_results"),
            "pre_authorization": state.get("pre_authorization_result"),
            "coverage_explanation": state.get("coverage_explanation"),
            "requested_outputs": state.get("requested_outputs", []),
            "audit": {"status": "passed"},
        }
        return self._record(
            state,
            "Audit and Output Agent",
            "final_document_generated",
            {"document_sections": list(document.keys())},
            generated_document=document,
            status=WorkflowStatus.COMPLETED.value,
        )

    def _reconciliation_report(
        self, state: AgentWorkflowState
    ) -> ReconciliationReport:
        results = state["claim_results"]
        report = reconcile(
            state["financial_result"],
            results["primary_eob"],
            results.get("secondary"),
            results["primary"],
        )
        return report

    def _persist_accepted_cob(self, state: AgentWorkflowState) -> None:
        if self._accumulators is None:
            return
        claim_data = state["normalized_claim"]
        primary_rules = self._to_plan_rules(
            state["policy_data"]["primary"]["benefits"]
        )
        secondary_data = state["policy_data"].get("secondary")
        secondary_rules = (
            self._to_plan_rules(secondary_data["benefits"])
            if secondary_data is not None
            else None
        )
        claim = Claim(
            claim_id=state["financial_result"]["claim_id"],
            patient_id=claim_data["patient_id"],
            service_code=claim_data["service_code"],
            billed_amount=Decimal(claim_data["billed_amount"]),
        )
        plan_year = (
            date.fromisoformat(claim_data["service_date"]).year
            if claim_data.get("service_date")
            else date.today().year
        )
        COBEngine(
            {
                claim.patient_id: PatientCoverage(
                    primary_policy=primary_rules,
                    secondary_policy=secondary_rules,
                    secondary_enabled=secondary_rules is not None,
                )
            },
            self._accumulators,
        ).process_claim(
            claim,
            plan_year=plan_year,
            authoritative_primary_payment=Decimal(
                state["claim_results"]["primary_eob"]["payer_paid"]
            ),
        )

    async def _reconcile_correct_agent(
        self, state: AgentWorkflowState
    ) -> AgentWorkflowState:
        iteration = state.get("correction_iterations", 0) + 1
        discrepancy_report = state.get("reconciliation_report", {})
        reasons = [
            item.get("message", "COB reconciliation discrepancy")
            for item in discrepancy_report.get("discrepancies", [])
        ]
        before = {
            "primary_payment": state["financial_result"]["primary_payment"],
            "secondary_payment": state["financial_result"]["secondary_payment"],
            "patient_responsibility": state["financial_result"][
                "final_out_of_pocket"
            ],
        }
        state = self._record(
            state,
            "Reconciliation Agent",
            "correction_started",
            {
                "iteration": iteration,
                "reason": reasons,
                "before": before,
                "authoritative_primary_payment": state["claim_results"][
                    "primary_eob"
                ]["payer_paid"],
            },
            correction_iterations=iteration,
            status=WorkflowStatus.RUNNING.value,
        )
        claim_data = state["normalized_claim"]
        primary_rules = self._to_plan_rules(
            state["policy_data"]["primary"]["benefits"]
        )
        secondary_data = state["policy_data"].get("secondary")
        secondary_rules = (
            self._to_plan_rules(secondary_data["benefits"])
            if secondary_data is not None
            else None
        )
        claim = Claim(
            claim_id=state["financial_result"]["claim_id"],
            patient_id=claim_data["patient_id"],
            service_code=claim_data["service_code"],
            billed_amount=Decimal(claim_data["billed_amount"]),
        )
        plan_year = (
            date.fromisoformat(claim_data["service_date"]).year
            if claim_data.get("service_date")
            else date.today().year
        )
        try:
            result = COBEngine(
                {
                    claim.patient_id: PatientCoverage(
                        primary_policy=primary_rules,
                        secondary_policy=secondary_rules,
                        secondary_enabled=secondary_rules is not None,
                    )
                },
                self._accumulators,
                persist_accumulators=False,
            ).process_claim(
                claim,
                plan_year=plan_year,
                authoritative_primary_payment=Decimal(
                    state["claim_results"]["primary_eob"]["payer_paid"]
                ),
            )
        except ValueError as error:
            return self._record(
                state,
                "Reconciliation Agent",
                "correction_manual_review_required",
                {
                    "iteration": iteration,
                    "reason": reasons,
                    "before": before,
                    "error": str(error),
                    "reconciliation_report": discrepancy_report,
                },
                status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                error="The primary EOB cannot be safely reconciled with COB rules.",
            )
        secondary = None
        if state["request"].get("secondary_enabled"):
            try:
                secondary_request = SecondaryClaimRequest(
                    primary_claim_id=state["claim_results"]["primary"]["claim_id"],
                    member_id=claim_data["member_id"],
                    currency="INR",
                )
                secondary_request = secondary_request.model_copy(
                    update={
                        "idempotency_key": self._claim_idempotency_key(
                            state["workflow_id"],
                            "secondary",
                            secondary_request.model_dump(mode="json"),
                        )
                    }
                )
                secondary = await self._claim_api_with_retries(
                    state,
                    "secondary",
                    lambda: self.tools.submit_secondary(
                        state["workflow_id"],
                        state["request"]["secondary_insurer_id"],
                        secondary_request,
                    ),
                )
            except InsurerToolError as error:
                return self._record(
                    state,
                    "Reconciliation Agent",
                    "correction_api_failed",
                    {
                        "iteration": iteration,
                        "reason": reasons,
                        "error": str(error),
                        "recoverable": error.recoverable,
                        "status_code": error.status_code,
                        "reconciliation_report": discrepancy_report,
                    },
                    status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
                    error="Insurer re-adjudication failed during reconciliation.",
                )
        results = dict(state["claim_results"])
        results["secondary"] = secondary
        financial_result = result.to_dict()
        after = {
            "primary_payment": financial_result["primary_payment"],
            "secondary_payment": financial_result["secondary_payment"],
            "patient_responsibility": financial_result["final_out_of_pocket"],
        }
        return self._record(
            state,
            "Reconciliation Agent",
            "correction_completed",
            {
                "iteration": iteration,
                "reason": reasons,
                "before": before,
                "after": after,
                "authoritative_primary_payment": state["claim_results"][
                    "primary_eob"
                ]["payer_paid"],
            },
            financial_result=financial_result,
            claim_results=results,
            status=WorkflowStatus.RUNNING.value,
        )

    def _reconciliation_human_review(
        self, state: AgentWorkflowState
    ) -> AgentWorkflowState:
        decision = (
            "reconciliation_review_required"
            if state.get("status") == WorkflowStatus.AUDIT_FAILED.value
            else "human_review_required"
        )
        return self._record(
            state,
            "Human Reviewer",
            decision,
            {
                "correction_iterations": state.get("correction_iterations", 0),
                "reconciliation_report": state.get("reconciliation_report", {}),
                "issues": (
                    list(state.get("document", {}).get("missing_fields", []))
                    + list(state.get("document", {}).get("validation_issues", []))
                    + self._cross_document_validation(state)
                ),
                "previous_agent": state.get("current_agent"),
                "reason": state.get("error"),
                "targeted_hints": state.get("reextraction_hints", []),
                "missing_authorization_information": state.get(
                    "authorization_missing_information", []
                ),
            },
            status=WorkflowStatus.NEEDS_HUMAN_REVIEW.value,
            stage_statuses=(
                {"audit_output": "needs_human_review"}
                if state.get("status") == WorkflowStatus.AUDIT_FAILED.value
                else {}
            ),
            error=state.get("error") or "Manual review is required.",
        )

    @staticmethod
    def _audit_pre_authorization(state: AgentWorkflowState) -> list[str]:
        result = state.get("pre_authorization_result")
        if not result:
            return ["No simulated insurer pre-authorization response was returned."]
        errors: list[str] = []
        if result.get("simulated") is not True:
            errors.append("Pre-authorization result is not marked as simulated.")
        if result.get("currency") != "INR":
            errors.append("Pre-authorization result currency is not INR.")
        if Decimal(result["requested_amount"]) != Decimal(
            state["normalized_claim"]["billed_amount"]
        ):
            errors.append("Pre-authorization amount does not match the estimate.")
        if result.get("service_code") != state["normalized_claim"]["service_code"]:
            errors.append("Pre-authorization service code does not match the request.")
        expected_amounts = {
            item["cpt_code"]: Decimal(item["amount"])
            for item in state["document"].get("services", [])
            if item.get("cpt_code") and item.get("amount") is not None
        }
        authorizations = result.get("authorizations") or [result]
        allowed_statuses = {
            "approved",
            "denied",
            "pending",
            "needs_info",
            "not_required",
        }
        for authorization in authorizations:
            status = authorization.get("status")
            if status not in allowed_statuses:
                errors.append("Pre-authorization has an unsupported simulator status.")
                continue
            if status == "not_required":
                continue
            if authorization.get("simulated") is not True:
                errors.append(
                    "A pre-authorization decision is not marked as simulated."
                )
            if authorization.get("currency") != "INR":
                errors.append("A pre-authorization decision is not denominated in INR.")
            if authorization.get("service_code") != state["normalized_claim"][
                "service_code"
            ]:
                errors.append("A pre-authorization service code does not match.")
            procedure_codes = authorization.get("procedure_codes", [])
            if len(procedure_codes) != 1:
                errors.append(
                    "Each pre-authorization decision must identify one procedure CPT."
                )
            elif procedure_codes[0] in expected_amounts and Decimal(
                authorization["requested_amount"]
            ) != expected_amounts[procedure_codes[0]]:
                errors.append(
                    "Pre-authorization amount does not match its estimate line."
                )
        return errors

    @staticmethod
    def _to_plan_rules(benefits: dict[str, Any]) -> PlanRules:
        currency = benefits.get("currency")
        if currency != "INR":
            raise ValueError(
                f"Plan {benefits.get('plan_id', '<unknown>')} currency must be INR; "
                f"received {currency!r}."
            )
        return PlanRules(
            policy_id=benefits["plan_id"],
            covered_service_codes=frozenset(benefits["covered_service_codes"]),
            deductible_remaining=Decimal(benefits["deductible_remaining"]),
            coinsurance_rate=Decimal(benefits["coinsurance_rate"]),
            policy_limit_remaining=(
                Decimal(benefits["policy_limit_remaining"])
                if benefits.get("policy_limit_remaining") is not None
                else None
            ),
            out_of_pocket_remaining=Decimal(
                benefits["out_of_pocket_remaining"]
            ),
            secondary_max_payable=(
                Decimal(benefits["secondary_max_payable"])
                if benefits.get("secondary_max_payable") is not None
                else None
            ),
            secondary_payment_rate=Decimal(benefits["secondary_payment_rate"]),
        )

    @staticmethod
    def _audit(state: AgentWorkflowState) -> list[str]:
        errors: list[str] = []
        breakdown = state["financial_result"]
        claim = state["normalized_claim"]
        if breakdown["currency"] != "INR":
            errors.append("COB calculation currency is not INR.")
        primary_paid = Decimal(breakdown["primary_payment"])
        secondary_paid = Decimal(breakdown["secondary_payment"])
        eligible = Decimal(breakdown["eligible_expense"])
        if primary_paid < 0 or secondary_paid < 0 or primary_paid + secondary_paid > eligible:
            errors.append("COB payer payments exceed eligible expense.")
        expected_responsibility = max(
            Decimal("0"),
            Decimal(breakdown["billed_amount"])
            - Decimal(breakdown["adjustments"])
            - primary_paid
            - secondary_paid,
        )
        if Decimal(breakdown["final_out_of_pocket"]) != expected_responsibility:
            errors.append("COB final patient responsibility does not reconcile.")
        ledger = breakdown["ledger"]
        ledger_stages: dict[str, Decimal] = {}
        for entry in ledger:
            ledger_stages[entry["stage"]] = ledger_stages.get(
                entry["stage"], Decimal(0)
            ) + Decimal(entry["amount"])
        if ledger_stages.get("billed") != Decimal(breakdown["billed_amount"]):
            errors.append("Billed amount does not match the financial ledger.")
        if ledger_stages.get("eligible") != eligible:
            errors.append("Eligible expense does not match the financial ledger.")
        if ledger_stages.get("adjustment", Decimal(0)) != Decimal(
            breakdown["adjustments"]
        ):
            errors.append("Provider adjustments do not match the financial ledger.")
        if ledger_stages.get("exclusion", Decimal(0)) != Decimal(
            breakdown["exclusions"]
        ):
            errors.append("Excluded expense does not match the financial ledger.")
        if ledger_stages.get("primary_payment", Decimal(0)) != primary_paid:
            errors.append("Primary payment does not match the financial ledger.")
        if ledger_stages.get("secondary_payment", Decimal(0)) != secondary_paid:
            errors.append("Secondary payment does not match the financial ledger.")

        results = state["claim_results"]
        primary = results["primary"]
        eob = results["primary_eob"]
        if (
            primary["claim_type"] != "primary"
            or primary["insurer_id"] != state["request"]["primary_insurer_id"]
            or Decimal(primary["billed_amount"]) != Decimal(claim["billed_amount"])
            or primary["currency"] != breakdown["currency"]
            or eob["claim_id"] != primary["claim_id"]
            or eob["insurer_id"] != primary["insurer_id"]
            or Decimal(eob["billed_amount"]) != Decimal(claim["billed_amount"])
            or Decimal(eob["payer_paid"]) != Decimal(primary["payer_paid"])
            or eob["currency"] != breakdown["currency"]
        ):
            errors.append("Primary claim and its EOB do not match the submitted claim.")
        if Decimal(primary["payer_paid"]) != primary_paid:
            errors.append("Primary insurer payment does not match the COB calculation.")
        secondary = results.get("secondary")
        if secondary:
            if (
                secondary["claim_type"] != "secondary"
                or secondary["insurer_id"] != state["request"]["secondary_insurer_id"]
                or secondary["primary_claim_id"] != primary["claim_id"]
                or Decimal(secondary["billed_amount"])
                != Decimal(primary["patient_responsibility"])
                or secondary["currency"] != breakdown["currency"]
            ):
                errors.append("Secondary claim linkage, currency, or balance is inconsistent.")
            if Decimal(secondary["payer_paid"]) != secondary_paid:
                errors.append("Secondary insurer payment does not match the COB calculation.")
            actual_patient_responsibility = Decimal(secondary["patient_responsibility"])
        else:
            if secondary_paid != Decimal("0"):
                errors.append("COB includes a secondary payment without a secondary claim.")
            actual_patient_responsibility = Decimal(primary["patient_responsibility"])
        if actual_patient_responsibility != Decimal(breakdown["final_out_of_pocket"]):
            errors.append("Final patient responsibility does not match insurer EOBs.")
        return errors
