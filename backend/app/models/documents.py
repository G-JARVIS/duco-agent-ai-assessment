"""Pydantic schemas for medical-document extraction results."""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DocumentType(str, Enum):
    PT_INVOICE = "pt_invoice"
    MRI_REPORT = "mri_report"
    SURGICAL_ESTIMATE = "surgical_estimate"
    USER_QUERY = "user_query"


class ValidationStatus(str, Enum):
    VALID = "valid"
    REVIEW_REQUIRED = "review_required"


class CodeOrigin(str, Enum):
    EXPLICIT = "explicit"
    AI_SUGGESTED = "ai_suggested"
    HUMAN_CORRECTED = "human_corrected"


class EvidenceSource(str, Enum):
    TESSERACT = "tesseract"
    GEMINI = "gemini"
    PDF_TEXT = "pdf_text"
    PLAIN_TEXT = "plain_text"


class FieldProvenance(BaseModel):
    source: EvidenceSource
    confidence: float = Field(ge=0, le=1)
    source_text: str = Field(min_length=1, max_length=500)


class CodeSuggestion(BaseModel):
    code: str
    system: Literal["CPT", "ICD-10"]
    description: str
    origin: CodeOrigin = CodeOrigin.AI_SUGGESTED
    verified: bool = False


class UserQueryIntents(BaseModel):
    asks_which_plan_pays_first: bool = False
    asks_out_of_pocket_cost: bool = False
    requests_pre_authorization_letters: bool = False
    determine_primary_for_surgery: bool = False
    determine_primary_for_pt: bool = False
    estimate_out_of_pocket: bool = False
    generate_preauth_letters_for_both_insurers: bool = False
    insurer_names: list[str] = Field(default_factory=list)


class OCRHealthResponse(BaseModel):
    available: bool
    executable: str | None = None
    version: str | None = None
    message: str


class HumanReviewStatus(str, Enum):
    NOT_REVIEWED = "not_reviewed"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ExtractedService(BaseModel):
    description: str
    service_date: date | None = None
    amount: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    cpt_code: str | None = None
    cpt_code_origin: CodeOrigin | None = None
    cpt_code_verified: bool | None = None


class DocumentExtractionResult(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    extraction_id: str
    file_name: str
    document_type: DocumentType
    patient_name: str | None = None
    clinic_name: str | None = None
    invoice_number: str | None = None
    document_date: date | None = None
    report_date: date | None = None
    radiologist: str | None = None
    planned_date: date | None = None
    diagnosis: str | None = None
    medical_findings: list[str] = Field(default_factory=list)
    document_notes: list[str] = Field(default_factory=list)
    service_dates: list[date] = Field(default_factory=list)
    services: list[ExtractedService] = Field(default_factory=list)
    handwritten_notes: list[str] = Field(default_factory=list)
    icd10_suggestions: list[CodeSuggestion] = Field(default_factory=list)
    user_query: str | None = None
    user_query_intents: UserQueryIntents | None = None
    total_amount: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    extraction_confidence: float = Field(ge=0, le=1)
    extraction_method: str = "local"
    extraction_warnings: list[str] = Field(default_factory=list)
    extraction_flags: list[str] = Field(default_factory=list)
    field_provenance: dict[str, FieldProvenance] = Field(default_factory=dict)
    human_review_status: HumanReviewStatus = HumanReviewStatus.NOT_REVIEWED
    human_reviewed_at: datetime | None = None
    validation_status: ValidationStatus
    missing_fields: list[str] = Field(default_factory=list)
    validation_issues: list[str] = Field(default_factory=list)
    created_at: datetime


class DocumentReviewRequest(BaseModel):
    decision: Literal["save", "approve", "reject"] = "save"
    patient_name: str | None = None
    clinic_name: str | None = None
    invoice_number: str | None = None
    document_date: date | None = None
    report_date: date | None = None
    radiologist: str | None = None
    planned_date: date | None = None
    diagnosis: str | None = None
    medical_findings: list[str] | None = None
    document_notes: list[str] | None = None
    service_dates: list[date] | None = None
    services: list[ExtractedService] | None = None
    total_amount: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)

