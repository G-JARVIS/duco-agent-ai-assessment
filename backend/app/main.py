"""FastAPI application factory and process entry point."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.agents.claims_agent import ClaimsCoordinationAgent
from app.agents.agentic_workflow import AgenticClaimsWorkflow
from app.api.routes import router
from app.core.config import Settings
from app.core.logging import configure_logging
from app.database.connection import Database
from app.database.cob_accumulator_repository import COBAccumulatorRepository
from app.database.document_repository import DocumentRepository
from app.database.repository import ClaimRepository
from app.database.workflow_repository import WorkflowRepository
from app.database.workflow_document_repository import WorkflowDocumentRepository
from app.mock_insurers.registry import InsurerRegistry
from app.services.cob_order import PatientCoverageRegistry
from app.services.errors import ApplicationError
from app.services.document_ingestion import ocr_health
from app.services.controlled_llm import ControlledGeminiService
from app.services.mock_insurer_tools import MockInsurerAPITools
from app.workflows.claims_workflow import ClaimsWorkflow

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create an application instance with isolated configuration and persistence."""

    runtime_settings = settings or Settings.from_environment()
    configure_logging(runtime_settings.log_level)
    registry = InsurerRegistry(runtime_settings.insurer_config_path)
    patient_coverage_registry = PatientCoverageRegistry(
        runtime_settings.patient_config_path
    )
    database = Database(runtime_settings.database_path)
    document_repository = DocumentRepository(database)
    workflow_repository = WorkflowRepository(database)
    workflow_document_repository = WorkflowDocumentRepository(database)
    cob_accumulator_repository = COBAccumulatorRepository(database)
    workflow = ClaimsWorkflow(ClaimRepository(database))
    agent = ClaimsCoordinationAgent(workflow)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        status = ocr_health()
        if status.available:
            logger.info(
                "Local Tesseract OCR is available",
                extra={"executable": status.executable, "version": status.version},
            )
        else:
            logger.warning(
                "Local Tesseract OCR is unavailable",
                extra={"message": status.message},
            )
        logger.info("DuCO-Agent backend started")
        yield
        logger.info("DuCO-Agent backend stopped")

    application = FastAPI(
        title="DuCO-Agent Mock Insurance API",
        description="Configurable mock insurer APIs for coordination-of-benefits workflows.",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.insurer_registry = registry
    application.state.patient_coverage_registry = patient_coverage_registry
    application.state.settings = runtime_settings
    application.state.document_repository = document_repository
    application.state.claims_agent = agent
    application.state.workflow_repository = workflow_repository
    application.state.workflow_document_repository = workflow_document_repository
    application.state.cob_accumulator_repository = cob_accumulator_repository
    application.state.agentic_workflow = AgenticClaimsWorkflow(
        document_repository,
        workflow_repository,
        MockInsurerAPITools(application, workflow_repository),
        ControlledGeminiService(runtime_settings),
        cob_accumulator_repository,
        patient_coverage_registry,
        {insurer.insurer_id for insurer in registry.list()},
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(runtime_settings.cors_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.exception_handler(ApplicationError)
    async def handle_application_error(
        request: Request,
        error: ApplicationError,
    ) -> JSONResponse:
        logger.warning(
            "Application request failed",
            extra={
                "event": "request_error",
                "path": request.url.path,
                "code": error.code,
            },
        )
        return JSONResponse(
            status_code=error.status_code,
            content={"error": {"code": error.code, "message": error.message}},
        )

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        error: RequestValidationError,
    ) -> JSONResponse:
        logger.info(
            "Request validation failed",
            extra={"event": "validation_error", "path": request.url.path},
        )
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "The request did not match the expected schema.",
                },
                "details": jsonable_encoder(error.errors()),
            },
        )

    application.include_router(router)
    return application


app = create_app()