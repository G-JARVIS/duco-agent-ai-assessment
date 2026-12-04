"""Versioned health and mock-insurer API routes."""

from fastapi import APIRouter, Depends, File, Response, UploadFile
from urllib.parse import quote

from app.agents.claims_agent import ClaimsCoordinationAgent
from app.agents.agentic_workflow import AgenticClaimsWorkflow
from app.api.dependencies import (
    get_cob_accumulator_repository,
    get_agentic_workflow,
    get_claims_agent,
    get_document_repository,
    get_insurer_registry,
    get_patient_coverage_registry,
    get_settings,
    get_workflow_document_repository,
)
from app.core.config import Settings
from app.database.cob_accumulator_repository import COBAccumulatorRepository
from app.database.document_repository import DocumentRepository
from app.database.workflow_document_repository import WorkflowDocumentRepository
from app.mock_insurers.registry import InsurerPolicy, InsurerRegistry
from app.models.claims import (
    ClaimAdjudicationResponse,
    ExplanationOfBenefitsResponse,
    PrimaryClaimRequest,
    SecondaryClaimRequest,
)
from app.models.agent_workflow import (
    WorkflowEvidenceRequest,
    WorkflowAudioScriptResponse,
    WorkflowGraphResponse,
    WorkflowApprovalRequest,
    WorkflowResponse,
    WorkflowStartRequest,
    WorkflowSummary,
)
from app.models.documents import (
    DocumentExtractionResult,
    DocumentReviewRequest,
    DocumentType,
    OCRHealthResponse,
)
from app.models.insurance import (
    BenefitsResponse,
    EligibilityRequest,
    EligibilityResponse,
    HealthResponse,
    InsurerSummary,
    PreAuthorizationRulesResponse,
    PreAuthorizationRequest,
    PreAuthorizationResponse,
)
from app.services.cob_order import PatientCoverageRecord, PatientCoverageRegistry
from app.services.document_ingestion import (
    MAX_UPLOAD_BYTES,
    apply_document_review,
    extract_document,
    ocr_health,
)
from app.services.audio_script import build_workflow_audio_script
from app.services.errors import ApplicationError
from app.services.policy_service import PolicyService
from app.services.letter_builder import (
    LetterGenerationResponse,
    WorkflowLetter,
    build_preauthorization_letters,
    build_reimbursement_letters,
    render_letter_pdf,
)


router = APIRouter()


def _configured_insurer(registry: InsurerRegistry, insurer_id: str) -> InsurerPolicy:
    insurer = registry.get(insurer_id)
    if insurer is None:
        raise ApplicationError(
            "INSURER_NOT_FOUND",
            "The requested insurer is not configured.",
            404,
        )
    return insurer


@router.get("/health", response_model=HealthResponse, tags=["health"])
def health() -> HealthResponse:
    return HealthResponse(status="ok", service="duco-agent-backend")


@router.get(
    "/api/v1/health/ocr",
    response_model=OCRHealthResponse,
    tags=["health"],
)
def ocr_health_check() -> OCRHealthResponse:
    return ocr_health()


@router.post(
    "/api/v1/documents/extract",
    response_model=DocumentExtractionResult,
    status_code=201,
    tags=["documents"],
)
def upload_document(
    file: UploadFile = File(...),
    document_type: DocumentType | None = None,
    repository: DocumentRepository = Depends(get_document_repository),
    settings: Settings = Depends(get_settings),
) -> DocumentExtractionResult:
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    result, content_type = extract_document(
        file.filename or "uploaded-document",
        content,
        settings,
        document_type,
    )
    repository.save(result, content_type)
    return result


@router.get(
    "/api/v1/documents/extractions/{extraction_id}",
    response_model=DocumentExtractionResult,
    tags=["documents"],
)
def get_document_extraction(
    extraction_id: str,
    repository: DocumentRepository = Depends(get_document_repository),
) -> DocumentExtractionResult:
    result = repository.get(extraction_id)
    if result is None:
        raise ApplicationError(
            "EXTRACTION_NOT_FOUND",
            "The requested document extraction was not found.",
            404,
        )
    return result


@router.post(
    "/api/v1/documents/extractions/{extraction_id}/review",
    response_model=DocumentExtractionResult,
    tags=["documents"],
)
def review_document_extraction(
    extraction_id: str,
    request: DocumentReviewRequest,
    repository: DocumentRepository = Depends(get_document_repository),
) -> DocumentExtractionResult:
    extraction = repository.get(extraction_id)
    if extraction is None:
        raise ApplicationError(
            "EXTRACTION_NOT_FOUND",
            "The requested document extraction was not found.",
            404,
        )
    updated = apply_document_review(extraction, request)
    repository.update(updated)
    return updated


@router.post(
    "/api/v1/agent-workflows",
    response_model=WorkflowResponse,
    status_code=202,
    tags=["agent workflows"],
)
async def start_agent_workflow(
    request: WorkflowStartRequest,
    response: Response,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
) -> WorkflowResponse:
    workflow_id = await workflow.start(request)
    response.headers["Location"] = f"/api/v1/agent-workflows/{workflow_id}"
    result = workflow.get_workflow(workflow_id)
    if result is None:
        raise ApplicationError(
            "WORKFLOW_NOT_FOUND",
            "The workflow checkpoint could not be loaded after execution.",
            500,
        )
    return result


@router.get(
    "/api/v1/agent-workflows/{workflow_id}",
    response_model=WorkflowResponse,
    tags=["agent workflows"],
)
def get_agent_workflow(
    workflow_id: str,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
) -> WorkflowResponse:
    result = workflow.get_workflow(workflow_id)
    if result is None:
        raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
    return result


@router.get(
    "/api/v1/workflows/{workflow_id}/audio-script",
    response_model=WorkflowAudioScriptResponse,
    tags=["workflow documents"],
)
def get_workflow_audio_script(
    workflow_id: str,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
    registry: InsurerRegistry = Depends(get_insurer_registry),
) -> WorkflowAudioScriptResponse:
    result = workflow.get_workflow(workflow_id)
    if result is None:
        raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
    return build_workflow_audio_script(workflow_id, result.state, registry)


@router.post(
    "/api/v1/agent-workflows/{workflow_id}/approval",
    response_model=WorkflowResponse,
    tags=["agent workflows"],
)
async def approve_agent_workflow(
    workflow_id: str,
    request: WorkflowApprovalRequest,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
) -> WorkflowResponse:
    await workflow.approve(workflow_id, request.stage, request.approved)
    result = workflow.get_workflow(workflow_id)
    if result is None:
        raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
    return result


@router.post(
    "/api/v1/agent-workflows/{workflow_id}/retry",
    response_model=WorkflowResponse,
    tags=["agent workflows"],
)
async def retry_agent_workflow(
    workflow_id: str,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
) -> WorkflowResponse:
    await workflow.retry(workflow_id)
    result = workflow.get_workflow(workflow_id)
    if result is None:
        raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
    return result


@router.post(
    "/api/v1/agent-workflows/{workflow_id}/review",
    response_model=WorkflowResponse,
    tags=["agent workflows"],
)
async def review_agent_workflow(
    workflow_id: str,
    request: DocumentReviewRequest,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
) -> WorkflowResponse:
    await workflow.review_document(workflow_id, request)
    result = workflow.get_workflow(workflow_id)
    if result is None:
        raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
    return result


@router.post(
    "/api/v1/workflows/{workflow_id}/authorization-evidence",
    response_model=WorkflowResponse,
    tags=["agent workflows"],
)
async def provide_authorization_evidence(
    workflow_id: str,
    request: WorkflowEvidenceRequest,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
) -> WorkflowResponse:
    await workflow.provide_authorization_evidence(workflow_id, request)
    result = workflow.get_workflow(workflow_id)
    if result is None:
        raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
    return result


@router.get(
    "/api/v1/workflows",
    response_model=list[WorkflowSummary],
    tags=["agent workflows"],
)
def list_agent_workflows(
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
) -> list[WorkflowSummary]:
    return workflow.list_workflows()


@router.get(
    "/api/v1/workflows/{workflow_id}/graph",
    response_model=WorkflowGraphResponse,
    tags=["agent workflows"],
)
def get_agent_workflow_graph(
    workflow_id: str,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
) -> WorkflowGraphResponse:
    graph = workflow.get_workflow_graph(workflow_id)
    if graph is None:
        raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
    return WorkflowGraphResponse.model_validate(graph)


def _workflow_letter_state(
    workflow_id: str,
    workflow: AgenticClaimsWorkflow,
) -> dict[str, object]:
    result = workflow.get_workflow(workflow_id)
    if result is None:
        raise ApplicationError("WORKFLOW_NOT_FOUND", "Workflow not found.", 404)
    return result.state


def _persist_workflow_letters(
    workflow_id: str,
    document_type: str,
    letters: list[WorkflowLetter],
    repository: WorkflowDocumentRepository,
) -> LetterGenerationResponse:
    for letter in letters:
        repository.save(
            workflow_id,
            document_type,
            letter.insurer_id,
            letter.model_dump(mode="json"),
            render_letter_pdf(letter),
        )
    return LetterGenerationResponse(
        workflow_id=workflow_id,
        document_type=document_type,
        audit_status="passed",
        letters=letters,
    )


@router.post(
    "/api/v1/workflows/{workflow_id}/documents/preauthorization",
    response_model=LetterGenerationResponse,
    tags=["workflow documents"],
)
def create_preauthorization_letters(
    workflow_id: str,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
    registry: InsurerRegistry = Depends(get_insurer_registry),
    accumulators: COBAccumulatorRepository = Depends(get_cob_accumulator_repository),
    documents: WorkflowDocumentRepository = Depends(
        get_workflow_document_repository
    ),
) -> LetterGenerationResponse:
    state = _workflow_letter_state(workflow_id, workflow)
    letters = build_preauthorization_letters(
        workflow_id,
        state,
        registry,
        accumulators,
        pdf_url_for_insurer=lambda insurer_id: (
            f"/api/v1/workflows/{quote(workflow_id, safe='')}"
            f"/documents/preauthorization/pdf?insurer_id={quote(insurer_id, safe='')}"
        ),
    )
    return _persist_workflow_letters(
        workflow_id,
        "preauthorization",
        letters,
        documents,
    )


@router.post(
    "/api/v1/workflows/{workflow_id}/documents/reimbursement",
    response_model=LetterGenerationResponse,
    tags=["workflow documents"],
)
def create_reimbursement_letters(
    workflow_id: str,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
    registry: InsurerRegistry = Depends(get_insurer_registry),
    accumulators: COBAccumulatorRepository = Depends(get_cob_accumulator_repository),
    documents: WorkflowDocumentRepository = Depends(
        get_workflow_document_repository
    ),
) -> LetterGenerationResponse:
    state = _workflow_letter_state(workflow_id, workflow)
    letters = build_reimbursement_letters(
        workflow_id,
        state,
        registry,
        accumulators,
        pdf_url_for_insurer=lambda insurer_id: (
            f"/api/v1/workflows/{quote(workflow_id, safe='')}"
            f"/documents/reimbursement/pdf?insurer_id={quote(insurer_id, safe='')}"
        ),
    )
    return _persist_workflow_letters(
        workflow_id,
        "reimbursement",
        letters,
        documents,
    )


def _download_workflow_letter(
    workflow_id: str,
    document_type: str,
    insurer_id: str,
    workflow: AgenticClaimsWorkflow,
    documents: WorkflowDocumentRepository,
) -> Response:
    state = _workflow_letter_state(workflow_id, workflow)
    generated = state.get("generated_document") or {}
    audit_status = generated.get("audit", {}).get("status")
    if state.get("status") != "COMPLETED" or audit_status != "passed":
        raise ApplicationError(
            "LETTER_AUDIT_FAILED",
            "Letters are available only for completed workflows whose financial audit passed.",
            409,
        )
    saved = documents.get(workflow_id, document_type, insurer_id)
    if saved is None:
        raise ApplicationError(
            "LETTER_NOT_FOUND",
            "Generate the requested insurer letter before downloading its PDF.",
            404,
        )
    _, pdf_bytes = saved
    safe_insurer_id = "".join(
        character if character.isalnum() or character in "-_." else "_"
        for character in insurer_id
    )
    filename = f"duco-{document_type}-{safe_insurer_id}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/api/v1/workflows/{workflow_id}/documents/preauthorization/pdf",
    tags=["workflow documents"],
)
def download_preauthorization_letter_pdf(
    workflow_id: str,
    insurer_id: str,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
    documents: WorkflowDocumentRepository = Depends(
        get_workflow_document_repository
    ),
) -> Response:
    return _download_workflow_letter(
        workflow_id,
        "preauthorization",
        insurer_id,
        workflow,
        documents,
    )


@router.get(
    "/api/v1/workflows/{workflow_id}/documents/reimbursement/pdf",
    tags=["workflow documents"],
)
def download_reimbursement_letter_pdf(
    workflow_id: str,
    insurer_id: str,
    workflow: AgenticClaimsWorkflow = Depends(get_agentic_workflow),
    documents: WorkflowDocumentRepository = Depends(
        get_workflow_document_repository
    ),
) -> Response:
    return _download_workflow_letter(
        workflow_id,
        "reimbursement",
        insurer_id,
        workflow,
        documents,
    )


@router.get(
    "/api/v1/mock-insurers",
    response_model=list[InsurerSummary],
    tags=["mock insurers"],
)
def list_insurers(
    registry: InsurerRegistry = Depends(get_insurer_registry),
) -> list[InsurerSummary]:
    return registry.list()


@router.get(
    "/api/v1/mock-insurers/patients",
    response_model=list[PatientCoverageRecord],
    tags=["mock insurers"],
)
def list_patient_coverages(
    registry: PatientCoverageRegistry = Depends(get_patient_coverage_registry),
) -> list[PatientCoverageRecord]:
    return registry.list()


@router.post(
    "/api/v1/mock-insurers/{insurer_id}/eligibility",
    response_model=EligibilityResponse,
    tags=["mock insurers"],
)
def check_eligibility(
    insurer_id: str,
    request: EligibilityRequest,
    registry: InsurerRegistry = Depends(get_insurer_registry),
) -> EligibilityResponse:
    insurer = _configured_insurer(registry, insurer_id)
    return PolicyService.eligibility(insurer, request)


@router.get(
    "/api/v1/mock-insurers/{insurer_id}/benefits",
    response_model=BenefitsResponse,
    tags=["mock insurers"],
)
def get_benefits(
    insurer_id: str,
    registry: InsurerRegistry = Depends(get_insurer_registry),
) -> BenefitsResponse:
    insurer = _configured_insurer(registry, insurer_id)
    return PolicyService.benefits(insurer)


@router.get(
    "/api/v1/mock-insurers/{insurer_id}/pre-authorization/rules",
    response_model=PreAuthorizationRulesResponse,
    tags=["mock insurers"],
)
def get_pre_authorization_rules(
    insurer_id: str,
    registry: InsurerRegistry = Depends(get_insurer_registry),
) -> PreAuthorizationRulesResponse:
    insurer = _configured_insurer(registry, insurer_id)
    return PolicyService.pre_authorization_rules(insurer)


@router.post(
    "/api/v1/mock-insurers/{insurer_id}/pre-authorizations",
    response_model=PreAuthorizationResponse,
    status_code=201,
    tags=["mock insurers"],
)
def submit_pre_authorization(
    insurer_id: str,
    request: PreAuthorizationRequest,
    registry: InsurerRegistry = Depends(get_insurer_registry),
) -> PreAuthorizationResponse:
    insurer = _configured_insurer(registry, insurer_id)
    return PolicyService.pre_authorize(insurer, request)


@router.post(
    "/api/v1/insurers/{insurer_id}/preauthorizations",
    response_model=PreAuthorizationResponse,
    status_code=201,
    tags=["mock insurers"],
)
def submit_pre_authorization_compat(
    insurer_id: str,
    request: PreAuthorizationRequest,
    registry: InsurerRegistry = Depends(get_insurer_registry),
) -> PreAuthorizationResponse:
    insurer = _configured_insurer(registry, insurer_id)
    return PolicyService.pre_authorize(insurer, request)


@router.post(
    "/api/v1/mock-insurers/{insurer_id}/primary-claims",
    response_model=ClaimAdjudicationResponse,
    status_code=201,
    tags=["mock insurers"],
)
def submit_primary_claim(
    insurer_id: str,
    request: PrimaryClaimRequest,
    registry: InsurerRegistry = Depends(get_insurer_registry),
    agent: ClaimsCoordinationAgent = Depends(get_claims_agent),
) -> ClaimAdjudicationResponse:
    insurer = _configured_insurer(registry, insurer_id)
    return agent.submit_primary(insurer, request)


@router.get(
    "/api/v1/mock-insurers/{insurer_id}/claims/{claim_id}/eob",
    response_model=ExplanationOfBenefitsResponse,
    tags=["mock insurers"],
)
def get_eob(
    insurer_id: str,
    claim_id: str,
    agent: ClaimsCoordinationAgent = Depends(get_claims_agent),
) -> ExplanationOfBenefitsResponse:
    return agent.get_eob(insurer_id, claim_id)


@router.post(
    "/api/v1/mock-insurers/{insurer_id}/secondary-claims",
    response_model=ClaimAdjudicationResponse,
    status_code=201,
    tags=["mock insurers"],
)
def submit_secondary_claim(
    insurer_id: str,
    request: SecondaryClaimRequest,
    registry: InsurerRegistry = Depends(get_insurer_registry),
    agent: ClaimsCoordinationAgent = Depends(get_claims_agent),
) -> ClaimAdjudicationResponse:
    insurer = _configured_insurer(registry, insurer_id)
    return agent.submit_secondary(insurer, request)
