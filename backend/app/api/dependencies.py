"""FastAPI dependencies for shared application services."""

from fastapi import Request

from app.agents.claims_agent import ClaimsCoordinationAgent
from app.core.config import Settings
from app.database.document_repository import DocumentRepository
from app.database.cob_accumulator_repository import COBAccumulatorRepository
from app.database.workflow_document_repository import WorkflowDocumentRepository
from app.agents.agentic_workflow import AgenticClaimsWorkflow
from app.mock_insurers.registry import InsurerRegistry
from app.services.cob_order import PatientCoverageRegistry


def get_document_repository(request: Request) -> DocumentRepository:
    return request.app.state.document_repository


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_insurer_registry(request: Request) -> InsurerRegistry:
    return request.app.state.insurer_registry


def get_patient_coverage_registry(request: Request) -> PatientCoverageRegistry:
    return request.app.state.patient_coverage_registry


def get_claims_agent(request: Request) -> ClaimsCoordinationAgent:
    return request.app.state.claims_agent


def get_agentic_workflow(request: Request) -> AgenticClaimsWorkflow:
    return request.app.state.agentic_workflow


def get_workflow_document_repository(
    request: Request,
) -> WorkflowDocumentRepository:
    return request.app.state.workflow_document_repository


def get_cob_accumulator_repository(
    request: Request,
) -> COBAccumulatorRepository:
    return request.app.state.cob_accumulator_repository