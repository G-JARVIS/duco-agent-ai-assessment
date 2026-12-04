"""Request and response models for persisted LangGraph claim workflows."""

from datetime import date, datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class WorkflowStatus(str, Enum):
    RUNNING = "RUNNING"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    POLICY_DATA_MISSING = "POLICY_DATA_MISSING"
    API_FAILURE = "API_FAILURE"
    AWAITING_CLAIM_APPROVAL = "AWAITING_CLAIM_APPROVAL"
    AWAITING_DOCUMENT_APPROVAL = "AWAITING_DOCUMENT_APPROVAL"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    AUDIT_FAILED = "AUDIT_FAILED"


class WorkflowType(str, Enum):
    REIMBURSEMENT = "reimbursement"
    PRE_AUTHORIZATION = "pre_authorization"


class WorkflowStartRequest(BaseModel):
    """Inputs linking an extracted document to configured mock-insurer plans."""

    model_config = ConfigDict(str_strip_whitespace=True)

    extraction_id: str = Field(min_length=1, max_length=36)
    supporting_extraction_ids: list[str] = Field(default_factory=list, max_length=10)
    workflow_type: WorkflowType = WorkflowType.REIMBURSEMENT
    patient_id: str = Field(min_length=1, max_length=100)
    member_id: str = Field(min_length=1, max_length=100)
    primary_insurer_id: str = Field(min_length=1, max_length=100)
    secondary_insurer_id: str | None = Field(default=None, max_length=100)
    service_code: str = Field(min_length=1, max_length=50)
    service_date: date | None = None
    secondary_enabled: bool = False
    manual_cob_override: bool = False
    user_query_file_name: str | None = Field(default=None, max_length=255)
    user_query: str | None = Field(default=None, max_length=10000)


class WorkflowApprovalRequest(BaseModel):
    """Human decision for a currently pending workflow checkpoint."""

    stage: str = Field(pattern="^(claim_submission|document_generation)$")
    approved: bool


class WorkflowEvent(BaseModel):
    """One persisted agent decision or actual tool execution."""

    event_id: int
    agent: str
    decision: str
    details: dict[str, Any]
    created_at: datetime


class WorkflowSummary(BaseModel):
    workflow_id: str
    status: WorkflowStatus
    current_agent: str | None
    created_at: datetime
    updated_at: datetime


class WorkflowStateTransition(BaseModel):
    transition_id: int
    from_node: str | None = None
    to_node: str | None = None
    from_status: str | None = None
    to_status: str
    reason: str
    created_at: datetime


class WorkflowGraphNode(BaseModel):
    id: str
    label: str
    status: str
    current: bool = False


class WorkflowGraphEdge(BaseModel):
    source: str
    target: str
    condition: str | None = None


class WorkflowGraphResponse(BaseModel):
    workflow_id: str
    nodes: list[WorkflowGraphNode]
    edges: list[WorkflowGraphEdge]
    transitions: list[WorkflowStateTransition]


class WorkflowResponse(BaseModel):
    """Workflow checkpoint and ordered execution trace."""

    workflow_id: str
    status: WorkflowStatus
    current_agent: str | None
    state: dict[str, Any]
    history: list[WorkflowEvent]
    created_at: datetime
    updated_at: datetime


class WorkflowAudioScriptResponse(BaseModel):
    workflow_id: str
    patient_name: str
    locale: Literal["en-IN"]
    audit_status: Literal["passed"]
    script: str
    financial_result: dict[str, Any]


class WorkflowEvidenceRequest(BaseModel):
    """New extraction IDs supplied to satisfy a simulator NEEDS_INFO response."""

    extraction_ids: list[str] = Field(min_length=1, max_length=10)
