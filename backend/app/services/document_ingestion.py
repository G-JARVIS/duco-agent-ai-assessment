"""Local document text acquisition and evidence-grounded extraction."""

from __future__ import annotations

import logging
import os
import re
import shutil
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pymupdf as fitz
from PIL import Image, ImageChops, ImageFilter, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field, ValidationError
from google.genai.errors import APIError

from app.core.config import Settings
from app.models.documents import (
    CodeOrigin,
    DocumentExtractionResult,
    DocumentReviewRequest,
    DocumentType,
    EvidenceSource,
    ExtractedService,
    FieldProvenance,
    HumanReviewStatus,
    OCRHealthResponse,
    ValidationStatus,
)
from app.services.controlled_llm import ControlledGeminiService
from app.services.errors import ApplicationError

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_PDF_PAGES = 50
GEMINI_VISION_CONFIDENCE_THRESHOLD = 0.75
_MONEY_PATTERN = re.compile(
    r"(?:(?:₹|\?|INR|Rs\.?)\s*)?([\d,]+(?:\.\d{1,2})?)", re.I
)
_PATIENT_PATTERN = re.compile(r"^\s*(?:patient|name)\s*:\s*(.+?)\s*$", re.I | re.M)
_REPORT_DATE_PATTERN = re.compile(
    r"^\s*(?:report\s+date|date)\s*:\s*(.+?)\s*$", re.I | re.M
)
_ESTIMATE_DATE_PATTERN = re.compile(
    r"^\s*(?:estimate\s+date|document\s+date|date)\s*:\s*(.+?)\s*$", re.I | re.M
)


class EvidenceValue(BaseModel):
    value: str
    evidence: str


class GeminiService(BaseModel):
    description: str
    evidence: str
    service_date: str | None = None
    date_evidence: str | None = None
    amount: str | None = None
    amount_evidence: str | None = None
    explicit_cpt_code: str | None = None
    cpt_code_evidence: str | None = None


class GeminiCandidate(BaseModel):
    patient_name: EvidenceValue | None = None
    clinic_name: EvidenceValue | None = None
    invoice_number: EvidenceValue | None = None
    document_date: EvidenceValue | None = None
    report_date: EvidenceValue | None = None
    radiologist: EvidenceValue | None = None
    planned_date: EvidenceValue | None = None
    diagnosis: EvidenceValue | None = None
    medical_findings: list[EvidenceValue] = Field(default_factory=list)
    document_notes: list[EvidenceValue] = Field(default_factory=list)
    handwritten_notes: list[EvidenceValue] = Field(default_factory=list)
    service_dates: list[EvidenceValue] = Field(default_factory=list)
    services: list[GeminiService] = Field(default_factory=list)
    total_amount: EvidenceValue | None = None


class OCRResult(str):
    confidence: float

    def __new__(cls, text: str, confidence: float) -> OCRResult:
        result = super().__new__(cls, text)
        result.confidence = confidence
        return result


def _normalize(value: str) -> str:
    return " ".join(value.split()).casefold()


def _evidence_is_present(text: str, evidence: str | None) -> bool:
    return bool(evidence and _normalize(evidence) in _normalize(text))


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    value = value.strip().rstrip(".,;")
    for date_format in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(value, date_format).date()
        except ValueError:
            continue
    try:
        return datetime.strptime(value, "%d %B %Y").date()
    except ValueError:
        try:
            return datetime.strptime(value, "%d %b %Y").date()
        except ValueError:
            return None


def _parse_amount(value: str | None) -> Decimal | None:
    if not value:
        return None
    match = _MONEY_PATTERN.search(value)
    if not match:
        return None
    try:
        return Decimal(match.group(1).replace(",", ""))
    except ArithmeticError:
        return None


def _document_type(text: str) -> DocumentType:
    lowered = text.casefold()
    if any(token in lowered for token in ("physiotherapy", "pt service", "therapy invoice")):
        return DocumentType.PT_INVOICE
    if any(token in lowered for token in ("radiologist", "mri report", "magnetic resonance")):
        return DocumentType.MRI_REPORT
    if "cpt" in lowered or "surgical estimate" in lowered or "procedure estimate" in lowered:
        return DocumentType.SURGICAL_ESTIMATE
    raise ApplicationError(
        "DOCUMENT_TYPE_UNRECOGNIZED",
        "The document could not be identified as a PT invoice, MRI report, or surgical estimate.",
        422,
    )


def _document_type_from_filename(file_name: str) -> DocumentType:
    lowered = Path(file_name).stem.casefold()
    if "priya" in lowered or "invoice" in lowered or "pt" in lowered:
        return DocumentType.PT_INVOICE
    if "mri" in lowered or "report" in lowered:
        return DocumentType.MRI_REPORT
    if "estimate" in lowered or "surgeon" in lowered:
        return DocumentType.SURGICAL_ESTIMATE
    raise ApplicationError(
        "DOCUMENT_TYPE_UNRECOGNIZED",
        "The image type could not be determined without readable OCR text; provide document_type.",
        422,
    )


def _required_fields(document_type: DocumentType) -> tuple[str, ...]:
    if document_type is DocumentType.PT_INVOICE:
        return ("patient_name", "clinic_name", "service_dates", "services", "total_amount")
    if document_type is DocumentType.MRI_REPORT:
        return ("patient_name", "report_date", "diagnosis", "medical_findings")
    if document_type is DocumentType.USER_QUERY:
        return ("user_query",)
    return ("patient_name", "document_date", "services", "total_amount")


def _extract_patient(text: str) -> str | None:
    match = _PATIENT_PATTERN.search(text)
    return match.group(1).strip() if match else None


def _extract_pt_invoice(text: str) -> dict[str, Any]:
    services: list[ExtractedService] = []
    for line in text.splitlines():
        if re.match(
            r"^\s*(?:handwritten.*?\s+note|billing[-/\s]*(?:admin|administrative)(?:\s+note)?|signed)\s*:",
            line,
            re.I,
        ):
            continue
        normalized_line = line.strip().strip("|").strip()
        parts = [part.strip() for part in normalized_line.split("|")]
        if len(parts) >= 4 and "pt service" in parts[0].casefold():
            service_date = _parse_date(parts[1])
            description = parts[2]
            amount = _parse_amount(parts[3])
        else:
            row = re.match(
                r"^\s*(\d{4}-\d{2}-\d{2})\s+(.+?)\s+"
                r"(?:₹|\?|INR|Rs\.?)?\s*([\d,]+(?:\.\d{1,2})?)\s*$",
                line,
                re.I,
            )
            if not row:
                continue
            service_date = _parse_date(row.group(1))
            description = row.group(2).strip()
            amount = _parse_amount(row.group(3))
        if service_date is not None or amount is not None:
            services.append(
                ExtractedService(
                    description=description,
                    service_date=service_date,
                    amount=amount,
                )
            )

    clinic_match = re.search(r"^\s*clinic\s*:\s*(.+?)\s*$", text, re.I | re.M)
    invoice_match = re.search(
        r"^\s*invoice\s*(?:number|no\.?|#)\s*[:#-]?\s*"
        r"([A-Z0-9][A-Z0-9/-]*)\s*$",
        text,
        re.I | re.M,
    )
    total_match = re.search(r"^\s*(?:grand\s+)?total\s*:\s*(.+?)\s*$", text, re.I | re.M)
    notes = []
    for match in re.finditer(r"^\s*note\s*:\s*(.+?)\s*$", text, re.I | re.M):
        line_start = text.rfind("\n", 0, match.start()) + 1
        if re.search(r"\bhandwritten\b", text[line_start:match.start()], re.I):
            continue
        notes.append(match.group(1).strip())
    handwritten_notes = [
        match.group(1).strip()
        for match in re.finditer(
            r"^\s*(?:handwritten.*?\s+note|billing[-/\s]*(?:admin|administrative)(?:\s+note)?|signed)\s*:\s*(.+?)\s*$",
            text,
            re.I | re.M,
        )
    ]
    diagnosis_match = re.search(
        r"^\s*(?:reason for treatment|diagnosis)\s*:\s*(.+?)\s*$",
        text,
        re.I | re.M,
    )
    dates = sorted({item.service_date for item in services if item.service_date})
    return {
        "clinic_name": clinic_match.group(1).strip() if clinic_match else None,
        "invoice_number": invoice_match.group(1).strip() if invoice_match else None,
        "diagnosis": diagnosis_match.group(1).strip() if diagnosis_match else None,
        "services": services,
        "service_dates": dates,
        "total_amount": _parse_amount(total_match.group(1)) if total_match else None,
        "document_notes": notes,
        "handwritten_notes": handwritten_notes,
    }


def _extract_mri_report(text: str) -> dict[str, Any]:
    report_match = _REPORT_DATE_PATTERN.search(text)
    radiologist_match = re.search(
        r"^\s*radiologist\s*:\s*(.+?)\s*$", text, re.I | re.M
    )
    findings = [
        match.group(1).strip()
        for match in re.finditer(r"^\s*findings?\s*:\s*(.+?)\s*$", text, re.I | re.M)
    ]
    diagnosis_match = re.search(
        r"^\s*(?:impression|diagnosis)\s*:\s*(.+?)\s*$", text, re.I | re.M
    )
    return {
        "report_date": _parse_date(report_match.group(1)) if report_match else None,
        "radiologist": (
            radiologist_match.group(1).strip() if radiologist_match else None
        ),
        "diagnosis": diagnosis_match.group(1).strip() if diagnosis_match else None,
        "medical_findings": findings,
    }


def _extract_surgical_estimate(text: str) -> dict[str, Any]:
    services: list[ExtractedService] = []
    row_pattern = re.compile(
        r"^\s*(\d{5})\s*\|\s*(.+?)\s*\|\s*(?:₹|INR|Rs\.?)\s*"
        r"([\d,]+(?:\.\d{1,2})?)\s*$",
        re.I,
    )
    ocr_row_pattern = re.compile(
        r"^\s*(\d{5})\s+(.+?)\s+(?:₹|\?|INR|Rs\.?)?\s*"
        r"([\d,]+(?:\.\d{1,2})?)\s*$",
        re.I,
    )
    for line in text.splitlines():
        match = row_pattern.match(line)
        if match is None:
            match = ocr_row_pattern.match(line)
        if match:
            services.append(
                ExtractedService(
                    cpt_code=match.group(1),
                    cpt_code_origin=CodeOrigin.EXPLICIT,
                    cpt_code_verified=True,
                    description=match.group(2).strip(),
                    amount=Decimal(match.group(3).replace(",", "")),
                )
            )

    total_match = re.search(r"^\s*total\s*:\s*(.+?)\s*$", text, re.I | re.M)
    date_match = _ESTIMATE_DATE_PATTERN.search(text)
    planned_date_match = re.search(
        r"^\s*planned\s+(?:procedure|surgery)?\s*date\s*:\s*(.+?)\s*$",
        text,
        re.I | re.M,
    )
    total_amount = _parse_amount(total_match.group(1)) if total_match else None
    if total_amount is None and services:
        standalone_amount = re.search(
            r"^\s*(?:₹|\?|INR|Rs\.?)\s*([\d,]+(?:\.\d{1,2})?)\s*$",
            text,
            re.I | re.M,
        )
        if standalone_amount:
            total_amount = _parse_amount(standalone_amount.group(1))
    return {
        "services": services,
        "total_amount": total_amount,
        "document_date": _parse_date(date_match.group(1)) if date_match else None,
        "planned_date": (
            _parse_date(planned_date_match.group(1))
            if planned_date_match
            else None
        ),
    }


def _extract_local(text: str, document_type: DocumentType) -> dict[str, Any]:
    data: dict[str, Any] = {"patient_name": _extract_patient(text)}
    if document_type is DocumentType.PT_INVOICE:
        data.update(_extract_pt_invoice(text))
    elif document_type is DocumentType.MRI_REPORT:
        data.update(_extract_mri_report(text))
    else:
        data.update(_extract_surgical_estimate(text))
    return data


def _missing_fields(data: dict[str, Any], document_type: DocumentType) -> list[str]:
    missing: list[str] = []
    for field in _required_fields(document_type):
        value = data.get(field)
        if value is None or value == []:
            missing.append(field)
    if document_type is DocumentType.USER_QUERY:
        return missing
    services: list[ExtractedService] = data.get("services", [])
    if services and any(not service.description.strip() for service in services):
        missing.append("service_descriptions")
    if services and any(service.amount is None for service in services):
        missing.append("service_amounts")
    if (
        document_type is DocumentType.PT_INVOICE
        and services
        and any(service.service_date is None for service in services)
        and "service_dates" not in missing
    ):
        missing.append("service_dates")
    return missing


def _validation_issues(data: dict[str, Any]) -> list[str]:
    services: list[ExtractedService] = data.get("services", [])
    total: Decimal | None = data.get("total_amount")
    amounts = [service.amount for service in services if service.amount is not None]
    if (
        total is not None
        and amounts
        and len(amounts) == len(services)
        and sum(amounts, Decimal("0")) != total
    ):
        return ["Line-item amounts do not equal the stated total."]
    return []


def _resolve_ocr_amounts(data: dict[str, Any]) -> list[str]:
    """Resolve a leading currency-glyph OCR error only when the printed total proves it."""
    services: list[ExtractedService] = data.get("services", [])
    stated_total: Decimal | None = data.get("total_amount")
    if not services or stated_total is None or any(item.amount is None for item in services):
        return []
    current_total = sum(
        (item.amount for item in services if item.amount is not None),
        Decimal("0"),
    )
    if current_total == stated_total:
        return []

    choices: list[list[tuple[Decimal, bool]]] = []
    for service in services:
        assert service.amount is not None
        amount = service.amount
        options = [(amount, False)]
        amount_text = format(amount, "f")
        if (
            amount >= Decimal("10000")
            and amount_text.isdigit()
            and amount_text.startswith(("2", "7"))
        ):
            alternate = Decimal(amount_text[1:])
            if alternate > 0:
                options.append((alternate, True))
        choices.append(options)

    total_options = [(stated_total, False)]
    total_text = format(stated_total, "f")
    if total_text.isdigit() and total_text.startswith(("2", "7")):
        alternate_total = Decimal(total_text[1:])
        if alternate_total > 0:
            total_options.append((alternate_total, True))
    allowed_totals = {amount: corrected for amount, corrected in total_options}

    solutions: list[tuple[list[Decimal], Decimal, list[int]]] = []

    def search(
        index: int,
        subtotal: Decimal,
        selected: list[Decimal],
        corrected_services: list[int],
    ) -> None:
        if len(solutions) > 1:
            return
        if index == len(choices):
            if subtotal in allowed_totals:
                solutions.append((selected[:], subtotal, corrected_services[:]))
            return
        for amount, corrected in choices[index]:
            next_total = subtotal + amount
            if next_total <= max(allowed_totals):
                selected.append(amount)
                if corrected:
                    corrected_services.append(index)
                search(index + 1, next_total, selected, corrected_services)
                selected.pop()
                if corrected:
                    corrected_services.pop()

    search(0, Decimal("0"), [], [])
    if len(solutions) != 1:
        return []

    selected, selected_total, corrected_services = solutions[0]
    for service, amount in zip(services, selected):
        service.amount = amount
    data["total_amount"] = selected_total
    corrected_fields = [f"services[{index}].amount" for index in corrected_services]
    if allowed_totals[selected_total]:
        corrected_fields.append("total_amount")
    data.setdefault("_low_confidence_fields", []).extend(corrected_fields)
    return corrected_fields


def _confidence(
    data: dict[str, Any],
    document_type: DocumentType,
    issues: list[str],
) -> float:
    required = _required_fields(document_type)
    completed = len(required) - len(_missing_fields(data, document_type))
    score = 0.5 + 0.5 * (completed / len(required))
    if issues:
        score -= 0.15
    return round(max(0.0, min(1.0, score)), 2)


def _merge_candidate(
    text: str,
    data: dict[str, Any],
    candidate: GeminiCandidate,
) -> None:
    snippets: dict[str, str] = data.setdefault("_provenance_snippets", {})
    sources: dict[str, str] = data.setdefault("_provenance_sources", {})

    def remember(field: str, evidence: str) -> None:
        snippets[field] = evidence
        sources[field] = EvidenceSource.GEMINI.value

    for field in (
        "patient_name",
        "clinic_name",
        "invoice_number",
        "diagnosis",
        "document_date",
        "radiologist",
        "planned_date",
    ):
        item: EvidenceValue | None = getattr(candidate, field)
        if (
            data.get(field) is None
            and item
            and _evidence_is_present(text, item.evidence)
            and _evidence_is_present(text, item.value)
        ):
            data[field] = (
                _parse_date(item.value)
                if field in {"document_date", "planned_date"}
                else item.value.strip()
            )
            remember(field, item.evidence)

    for field in ("report_date",):
        item: EvidenceValue | None = getattr(candidate, field)
        if (
            data.get(field) is None
            and item
            and _evidence_is_present(text, item.evidence)
            and _evidence_is_present(text, item.value)
        ):
            data[field] = _parse_date(item.value)
            remember(field, item.evidence)

    if candidate.total_amount and data.get("total_amount") is None:
        item = candidate.total_amount
        if _evidence_is_present(text, item.evidence) and _evidence_is_present(
            text, item.value
        ):
            data["total_amount"] = _parse_amount(item.value)
            remember("total_amount", item.evidence)

    for index, item in enumerate(candidate.medical_findings):
        if (
            _evidence_is_present(text, item.evidence)
            and _evidence_is_present(text, item.value)
            and item.value not in data.setdefault("medical_findings", [])
        ):
            data["medical_findings"].append(item.value.strip())
            remember(f"medical_findings[{index}]", item.evidence)

    for index, item in enumerate(candidate.document_notes):
        if (
            _evidence_is_present(text, item.evidence)
            and _evidence_is_present(text, item.value)
            and item.value not in data.setdefault("document_notes", [])
        ):
            data["document_notes"].append(item.value.strip())
            remember(f"document_notes[{index}]", item.evidence)

    for index, item in enumerate(candidate.handwritten_notes):
        if (
            _evidence_is_present(text, item.evidence)
            and _evidence_is_present(text, item.value)
            and item.value not in data.setdefault("handwritten_notes", [])
        ):
            data["handwritten_notes"].append(item.value.strip())
            remember(f"handwritten_notes[{index}]", item.evidence)

    for index, item in enumerate(candidate.service_dates):
        parsed_date = _parse_date(item.value)
        if (
            parsed_date
            and _evidence_is_present(text, item.evidence)
            and _evidence_is_present(text, item.value)
        ):
            data.setdefault("service_dates", []).append(parsed_date)
            remember(f"service_dates[{index}]", item.evidence)
    if "service_dates" in data:
        data["service_dates"] = sorted(set(data["service_dates"]))

    services: list[ExtractedService] = data.setdefault("services", [])
    for item in candidate.services:
        if not _evidence_is_present(text, item.evidence) or not _evidence_is_present(
            text, item.description
        ):
            continue
        matching = next(
            (
                service
                for service in services
                if _normalize(service.description) == _normalize(item.description)
            ),
            None,
        )
        service_date = (
            _parse_date(item.service_date)
            if item.service_date
            and _evidence_is_present(text, item.date_evidence)
            and _evidence_is_present(text, item.service_date)
            else None
        )
        amount = (
            _parse_amount(item.amount)
            if item.amount
            and _evidence_is_present(text, item.amount_evidence)
            and _evidence_is_present(text, item.amount)
            else None
        )
        if matching is None:
            matching = ExtractedService(
                description=item.description.strip(),
                service_date=service_date,
                amount=amount,
            )
            services.append(matching)
            service_index = len(services) - 1
            remember(f"services[{service_index}].description", item.evidence)
            if service_date is not None and item.date_evidence:
                remember(f"services[{service_index}].service_date", item.date_evidence)
            if amount is not None and item.amount_evidence:
                remember(f"services[{service_index}].amount", item.amount_evidence)
        else:
            service_index = services.index(matching)
            if matching.service_date is None:
                matching.service_date = service_date
                if service_date is not None and item.date_evidence:
                    remember(
                        f"services[{service_index}].service_date",
                        item.date_evidence,
                    )
            if matching.amount is None:
                matching.amount = amount
                if amount is not None and item.amount_evidence:
                    remember(f"services[{service_index}].amount", item.amount_evidence)

        if matching.cpt_code is None:
            code_is_explicit = bool(
                item.explicit_cpt_code
                and item.cpt_code_evidence
                and _evidence_is_present(text, item.cpt_code_evidence)
                and _evidence_is_present(text, item.explicit_cpt_code)
            )
            if (
                code_is_explicit
                and item.explicit_cpt_code is not None
                and re.fullmatch(r"\d{5}", item.explicit_cpt_code)
            ):
                matching.cpt_code = item.explicit_cpt_code
                matching.cpt_code_origin = CodeOrigin.EXPLICIT
                matching.cpt_code_verified = True
                service_index = services.index(matching)
                if item.cpt_code_evidence:
                    remember(
                        f"services[{service_index}].cpt_code",
                        item.cpt_code_evidence,
                    )
    service_dates = set(data.get("service_dates", []))
    service_dates.update(
        service.service_date for service in services if service.service_date is not None
    )
    if service_dates:
        data["service_dates"] = sorted(service_dates)


def _gemini_candidate(text: str, settings: Settings, document_type: DocumentType) -> GeminiCandidate:
    client = None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=settings.gemini_api_key)
        prompt = (
            "Extract only information explicitly stated in this medical document. "
            "Every extracted value must include an exact verbatim evidence quote "
            "from the document. Never infer a diagnosis, service date, clinical "
            "finding, amount, or CPT code. Capture explicitly labelled handwritten "
            "notes without interpretation. Return null or an empty list for absent "
            f"values. Document type: {document_type.value}. Document text:\n{text}"
        )
        response = client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GeminiCandidate,
            ),
        )
    finally:
        if client is not None:
            client.close()
    if not response.text:
        raise ValueError("Gemini returned an empty extraction response.")
    return GeminiCandidate.model_validate_json(response.text)


def _gemini_vision_candidate(
    content: bytes,
    content_type: str,
    settings: Settings,
    document_type: DocumentType,
) -> GeminiCandidate:
    client = None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=settings.gemini_api_key)
        prompt = (
            "Read this image and return structured fields using only visible, explicit "
            "source content. For every value provide a short exact verbatim source quote. "
            "Do not infer a diagnosis, clinical finding, date, service, amount, or CPT "
            "code. Separate handwritten notes from printed fields and include handwriting "
            "only in handwritten_notes. Leave absent fields null or empty. "
            f"Document type: {document_type.value}."
        )
        response = client.models.generate_content(
            model=settings.gemini_model,
            contents=[
                prompt,
                types.Part.from_bytes(data=content, mime_type=content_type),
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GeminiCandidate,
            ),
        )
    finally:
        if client is not None:
            client.close()
    if not response.text:
        raise ValueError("Gemini returned an empty vision extraction response.")
    return GeminiCandidate.model_validate_json(response.text)


def _candidate_evidence_text(candidate: GeminiCandidate) -> str:
    evidence: list[str] = []

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key.endswith("evidence") and isinstance(child, str):
                    evidence.append(child)
                else:
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(candidate.model_dump(mode="python"))
    return "\n".join(dict.fromkeys(evidence))


def _find_source_snippet(
    source_text: str,
    field: str,
    value: Any,
) -> str:
    lines = [line.strip() for line in source_text.splitlines() if line.strip()]
    value_text = str(value).strip()
    normalized_value = _normalize(value_text)
    if normalized_value:
        for line in lines:
            if normalized_value in _normalize(line):
                return line[:500]
        digits = re.sub(r"\D", "", value_text)
        if digits:
            for line in lines:
                if digits in re.sub(r"\D", "", line):
                    return line[:500]

    field_hint = field.split(".")[-1].split("[")[0].replace("_", " ")
    if field_hint in {"patient name", "clinic name", "total amount", "report date", "document date"}:
        label = {
            "patient name": r"\b(patient|name)\b",
            "clinic name": r"\b(clinic|facility|provider)\b",
            "total amount": r"\b(total|grand total|amount due)\b",
            "report date": r"\b(report date|date)\b",
            "document date": r"\b(estimate date|document date|date)\b",
        }[field_hint]
        for line in lines:
            if re.search(label, line, re.I):
                return line[:500]
    tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", normalized_value)
        if len(token) > 2
    }
    if tokens and lines:
        ranked = sorted(
            lines,
            key=lambda line: sum(
                token in _normalize(line) for token in tokens
            ),
            reverse=True,
        )
        if any(token in _normalize(ranked[0]) for token in tokens):
            return ranked[0][:500]
    return source_text.strip()[:500]


def _build_field_provenance(
    data: dict[str, Any],
    source_text: str,
    default_source: EvidenceSource,
    ocr_confidence: float,
) -> dict[str, FieldProvenance]:
    sources: dict[str, str] = data.get("_provenance_sources", {})
    snippets: dict[str, str] = data.get("_provenance_snippets", {})
    low_confidence_fields = set(data.get("_low_confidence_fields", []))
    confidence = max(0.0, min(1.0, ocr_confidence))
    provenance: dict[str, FieldProvenance] = {}

    def add(field: str, value: Any) -> None:
        if value is None or value == [] or value == "":
            return
        source = EvidenceSource(sources.get(field, default_source.value))
        field_confidence = 0.7 if source is EvidenceSource.GEMINI else confidence
        if field in low_confidence_fields:
            field_confidence = min(field_confidence, 0.6)
        snippet = snippets.get(field) or _find_source_snippet(
            source_text,
            field,
            value,
        )
        if snippet:
            provenance[field] = FieldProvenance(
                source=source,
                confidence=field_confidence,
                source_text=snippet[:500],
            )

    scalar_fields = (
        "patient_name",
        "clinic_name",
        "invoice_number",
        "document_date",
        "report_date",
        "radiologist",
        "planned_date",
        "diagnosis",
        "total_amount",
        "user_query",
    )
    for field in scalar_fields:
        add(field, data.get(field))
    for field in ("medical_findings", "document_notes", "handwritten_notes", "service_dates"):
        for index, value in enumerate(data.get(field, [])):
            add(f"{field}[{index}]", value)
    for index, service in enumerate(data.get("services", [])):
        for field in (
            "description",
            "service_date",
            "amount",
            "cpt_code",
        ):
            add(f"services[{index}].{field}", getattr(service, field, None))
    intents = data.get("user_query_intents")
    if intents is not None:
        intent_values = (
            intents.model_dump(mode="python")
            if hasattr(intents, "model_dump")
            else intents
        )
        for field, value in intent_values.items():
            add(f"user_query_intents.{field}", value)
    return provenance


def _merge_vision_data(
    data: dict[str, Any],
    vision_data: dict[str, Any],
) -> None:
    for key, value in vision_data.items():
        if key.startswith("_") or value is None or value == []:
            continue
        if key == "services":
            data[key] = value
        elif isinstance(value, list):
            data[key] = value
        else:
            data[key] = value
    for internal_key in ("_provenance_sources", "_provenance_snippets"):
        data.setdefault(internal_key, {}).update(vision_data.get(internal_key, {}))


def extract_document(
    file_name: str,
    content: bytes,
    settings: Settings,
    document_type_hint: DocumentType | None = None,
) -> tuple[DocumentExtractionResult, str]:
    """Extract one supported document with evidence and field-level provenance."""

    if len(content) > MAX_UPLOAD_BYTES:
        raise ApplicationError("UPLOAD_TOO_LARGE", "The uploaded file exceeds 15 MB.", 413)

    suffix = Path(file_name).suffix.casefold()
    signature_types = {
        ".png": (b"\x89PNG\r\n\x1a\n", "image/png"),
        ".jpg": (b"\xff\xd8\xff", "image/jpeg"),
        ".jpeg": (b"\xff\xd8\xff", "image/jpeg"),
        ".pdf": (b"%PDF-", "application/pdf"),
    }
    if suffix == ".txt":
        if document_type_hint not in (None, DocumentType.USER_QUERY):
            raise ApplicationError(
                "DOCUMENT_TYPE_MISMATCH",
                "Text transcripts must use document_type USER_QUERY.",
                422,
            )
        content_type = "text/plain"
        try:
            text = content.decode("utf-8-sig").strip()
        except UnicodeDecodeError as error:
            raise ApplicationError(
                "INVALID_DOCUMENT",
                "Text transcripts must be UTF-8 encoded.",
                422,
            ) from error
        document_type = DocumentType.USER_QUERY
        extraction_method = "plain_text"
        data: dict[str, Any] = {
            "user_query": text,
            "user_query_intents": ControlledGeminiService(
                settings
            ).extract_user_query_intents(text),
        }
        source = EvidenceSource.PLAIN_TEXT
        ocr_confidence = 1.0
        extraction_warnings: list[str] = []
    elif suffix not in signature_types:
        raise ApplicationError(
            "UNSUPPORTED_DOCUMENT_FORMAT",
            "Upload a PNG, JPG, PDF, or TXT document.",
            415,
        )
    else:
        signature, content_type = signature_types[suffix]
        if not content.startswith(signature):
            raise ApplicationError(
                "INVALID_DOCUMENT",
                "The file contents do not match the uploaded document format.",
                422,
            )

        extraction_method = "pdf_text"
        extraction_warnings = []
        ocr_confidence = 1.0
        if suffix == ".pdf":
            try:
                with fitz.open(stream=content, filetype="pdf") as document:
                    if len(document) > MAX_PDF_PAGES:
                        raise ApplicationError(
                            "DOCUMENT_TOO_MANY_PAGES",
                            "PDF documents may contain no more than 50 pages.",
                            413,
                        )
                    text = "\n".join(page.get_text("text") for page in document).strip()
                    if not text:
                        ocr_result = _ocr_pdf(document)
                        text = str(ocr_result)
                        ocr_confidence = getattr(ocr_result, "confidence", 1.0)
                        extraction_method = "local_tesseract"
            except ApplicationError:
                raise
            except (fitz.FileDataError, RuntimeError) as error:
                raise ApplicationError("INVALID_DOCUMENT", "The PDF could not be read.", 422) from error
            source = (
                EvidenceSource.TESSERACT
                if extraction_method == "local_tesseract"
                else EvidenceSource.PDF_TEXT
            )
        else:
            try:
                with Image.open(BytesIO(content)) as image:
                    image.verify()
                with Image.open(BytesIO(content)) as image:
                    try:
                        ocr_result = _ocr_image(image)
                        text = str(ocr_result)
                        ocr_confidence = getattr(ocr_result, "confidence", 1.0)
                        extraction_method = "local_tesseract"
                    except ApplicationError as error:
                        if error.code != "LOCAL_OCR_UNAVAILABLE":
                            raise
                        text = ""
                        ocr_confidence = 0.0
            except ApplicationError:
                raise
            except (UnidentifiedImageError, OSError) as error:
                raise ApplicationError("INVALID_DOCUMENT", "The image could not be read.", 422) from error

            had_local_text = bool(text.strip())
            if text.strip():
                try:
                    document_type = document_type_hint or _document_type(text)
                except ApplicationError:
                    if document_type_hint is not None:
                        raise
                    document_type = _document_type_from_filename(file_name)
                data = _extract_local(text, document_type)
            else:
                document_type = document_type_hint or _document_type_from_filename(file_name)
                data = {"patient_name": None}

            issues = _validation_issues(data)
            missing = _missing_fields(data, document_type)
            needs_vision = (
                ocr_confidence < GEMINI_VISION_CONFIDENCE_THRESHOLD
                or bool(issues)
                or bool(missing)
            )
            if needs_vision and settings.gemini_vision_enabled:
                if not settings.gemini_api_key:
                    extraction_warnings.append(
                        "Gemini vision is enabled but GEMINI_API_KEY is not configured; "
                        "local OCR values require human verification."
                    )
                else:
                    try:
                        candidate = _gemini_vision_candidate(
                            content,
                            content_type,
                            settings,
                            document_type,
                        )
                    except (
                        APIError,
                        httpx.HTTPError,
                        ValidationError,
                        ValueError,
                        RuntimeError,
                        OSError,
                    ) as error:
                        logger.exception("Gemini vision extraction failed")
                        if not text.strip():
                            raise ApplicationError(
                                "DOCUMENT_OCR_FAILED",
                                "Tesseract is unavailable and Gemini vision could not extract this image.",
                                503,
                            ) from error
                        extraction_warnings.append(
                            "Gemini vision fallback failed. Tesseract values were retained "
                            "for human verification."
                        )
                    else:
                        evidence_text = _candidate_evidence_text(candidate)
                        vision_data: dict[str, Any] = {"patient_name": None}
                        _merge_candidate(evidence_text, vision_data, candidate)
                        if not text.strip():
                            text = evidence_text
                        _merge_vision_data(data, vision_data)
                        extraction_method = "gemini_vision"
                        extraction_warnings.append(
                            "Gemini vision was used because Tesseract confidence or "
                            "field consistency was low. Verify extracted values against "
                            "the source image."
                        )
            if not had_local_text and extraction_method != "gemini_vision":
                raise ApplicationError(
                    "LOCAL_OCR_UNAVAILABLE",
                    "Tesseract is unavailable. Install it or enable Gemini vision with a configured API key.",
                    503,
                )
            if needs_vision and extraction_method != "gemini_vision":
                extraction_warnings.append(
                    "Tesseract confidence or extracted fields were incomplete or inconsistent; "
                    "verify the extraction against the source image."
                )
            source = EvidenceSource.TESSERACT if had_local_text else EvidenceSource.GEMINI

        if not text.strip():
            raise ApplicationError(
                "DOCUMENT_TEXT_NOT_FOUND",
                "No text could be extracted from the uploaded document.",
                422,
            )
        if suffix == ".pdf":
            document_type = document_type_hint or _document_type(text)
            data = _extract_local(text, document_type)
    if not text.strip():
        raise ApplicationError(
            "DOCUMENT_TEXT_NOT_FOUND",
            "No text could be extracted from the uploaded document.",
            422,
        )

    if suffix == ".txt":
        if not text:
            raise ApplicationError(
                "DOCUMENT_TEXT_NOT_FOUND",
                "The text transcript is empty.",
                422,
            )
    issues = _validation_issues(data)
    missing = _missing_fields(data, document_type)

    if document_type is not DocumentType.USER_QUERY:
        corrected_fields = (
            _resolve_ocr_amounts(data)
            if source is EvidenceSource.TESSERACT
            else []
        )
        if corrected_fields:
            issues = _validation_issues(data)
            missing = _missing_fields(data, document_type)
            extraction_warnings.append(
                "Some OCR amounts were corrected only to reconcile line items with "
                "the printed total; verify these fields against the source image."
            )
        if settings.gemini_api_key and suffix == ".pdf" and (
            missing or _confidence(data, document_type, issues) < 0.8
        ):
            try:
                candidate = _gemini_candidate(text, settings, document_type)
            except (
                APIError,
                httpx.HTTPError,
                ValidationError,
                ValueError,
                RuntimeError,
                OSError,
            ) as error:
                logger.exception("Gemini text enhancement failed; retaining parsed PDF data")
                extraction_warnings.append(
                    "Gemini text enhancement failed. Parsed PDF fields were retained; "
                    "verify missing or uncertain fields."
                )
            else:
                _merge_candidate(text, data, candidate)
                issues = _validation_issues(data)
                missing = _missing_fields(data, document_type)

    if data.get("handwritten_notes"):
        extraction_warnings.append(
            "Handwritten content was separated from printed service lines and needs human verification."
        )
    if data.get("document_notes") and suffix not in {".pdf", ".txt"}:
        extraction_warnings.append(
            "Document notes were transcribed separately from printed service lines; verify their wording."
        )

    flags: list[str] = []
    if document_type is not DocumentType.USER_QUERY and not data.get("diagnosis"):
        flags.append("diagnosis_missing")
    if data.get("handwritten_notes"):
        flags.append("handwritten_content_needs_human_verification")

    confidence = _confidence(data, document_type, issues)
    if source is EvidenceSource.TESSERACT:
        confidence = min(confidence, max(0.0, min(1.0, ocr_confidence)))
    elif source is EvidenceSource.GEMINI:
        confidence = min(confidence, 0.7)
    provenance = _build_field_provenance(data, text, source, ocr_confidence)

    for internal_key in (
        "_provenance_sources",
        "_provenance_snippets",
        "_low_confidence_fields",
    ):
        data.pop(internal_key, None)

    result = DocumentExtractionResult(
        extraction_id=str(uuid.uuid4()),
        file_name=Path(file_name).name,
        document_type=document_type,
        **data,
        extraction_confidence=confidence,
        extraction_method=extraction_method,
        extraction_warnings=extraction_warnings,
        extraction_flags=flags,
        field_provenance=provenance,
        validation_status=(
            ValidationStatus.REVIEW_REQUIRED
            if missing or issues or extraction_warnings
            else ValidationStatus.VALID
        ),
        missing_fields=missing,
        validation_issues=issues,
        created_at=datetime.now(timezone.utc),
    )
    return result, content_type


def apply_document_review(
    extraction: DocumentExtractionResult,
    request: DocumentReviewRequest,
) -> DocumentExtractionResult:
    """Apply human corrections and approve only complete, consistent extractions."""

    updates = request.model_dump(exclude_unset=True, exclude={"decision"})
    data = extraction.model_dump(mode="python")
    data.update(updates)
    data["services"] = [
        item if isinstance(item, ExtractedService) else ExtractedService.model_validate(item)
        for item in data.get("services", [])
    ]
    issues = _validation_issues(data)
    missing = _missing_fields(data, extraction.document_type)
    now = datetime.now(timezone.utc)
    decision_status = HumanReviewStatus.PENDING

    if request.decision == "reject":
        decision_status = HumanReviewStatus.REJECTED
    elif request.decision == "approve" and not missing and not issues:
        decision_status = HumanReviewStatus.APPROVED
    elif request.decision == "approve":
        decision_status = HumanReviewStatus.PENDING

    data.update(
        validation_issues=issues,
        missing_fields=missing,
        validation_status=(
            ValidationStatus.REVIEW_REQUIRED if missing or issues
            else ValidationStatus.VALID
        ),
        human_review_status=decision_status,
        human_reviewed_at=now if decision_status in {
            HumanReviewStatus.APPROVED,
            HumanReviewStatus.REJECTED,
        } else None,
    )
    return DocumentExtractionResult.model_validate(data)


def _ocr_pdf(document: fitz.Document) -> str:
    pages = [
        _ocr_image(page.get_pixmap(dpi=200).pil_image())
        for page in document
    ]
    confidence_values = [
        getattr(page, "confidence", 1.0) for page in pages
    ]
    return OCRResult(
        "\n".join(str(page) for page in pages),
        sum(confidence_values) / len(confidence_values) if confidence_values else 0.0,
    )


def _tesseract_path() -> str | None:
    configured_path = os.getenv("TESSERACT_CMD")
    if configured_path:
        path = Path(configured_path).expanduser()
        return str(path) if path.is_file() else None
    discovered = shutil.which("tesseract")
    if discovered:
        return discovered
    if os.name == "nt":
        program_files = os.getenv("ProgramFiles", r"C:\Program Files")
        for path in (
            Path(program_files) / "Tesseract-OCR" / "tesseract.exe",
            Path(r"C:\Program Files (x86)") / "Tesseract-OCR" / "tesseract.exe",
        ):
            if path.is_file():
                return str(path)
    return None


def check_tesseract() -> tuple[bool, str | None, str | None]:
    """Return local Tesseract availability, executable, and version or error."""
    try:
        import pytesseract
    except ImportError:
        return False, None, "pytesseract is not installed."
    executable = _tesseract_path()
    if executable is None:
        if os.getenv("TESSERACT_CMD"):
            return False, None, "TESSERACT_CMD does not point to an existing executable."
        return False, None, "Tesseract was not found on PATH or in its default Windows install path."
    pytesseract.pytesseract.tesseract_cmd = executable
    try:
        version = str(pytesseract.get_tesseract_version())
    except (OSError, RuntimeError, pytesseract.TesseractNotFoundError) as error:
        return False, executable, str(error)
    return True, executable, version


def ocr_health() -> OCRHealthResponse:
    available, executable, detail = check_tesseract()
    return OCRHealthResponse(
        available=available,
        executable=executable,
        version=detail if available else None,
        message=detail or "Tesseract is unavailable.",
    )


def _deskew(image: Image.Image) -> Image.Image:
    probe_width = min(image.width, 600)
    probe = image.resize(
        (probe_width, max(1, round(image.height * probe_width / image.width))),
        Image.Resampling.BILINEAR,
    )
    thresholded = ImageOps.autocontrast(probe).point(
        lambda value: 255 if value > 160 else 0
    )

    def projection_score(angle: float) -> int:
        rotated = thresholded.rotate(
            angle,
            resample=Image.Resampling.NEAREST,
            expand=False,
            fillcolor=255,
        )
        pixels = rotated.load()
        rows = [
            sum(1 for x in range(rotated.width) if pixels[x, y] == 0)
            for y in range(rotated.height)
        ]
        return sum(count * count for count in rows)

    coarse = [float(angle) for angle in range(-3, 4)]
    best_angle = max(coarse, key=projection_score)
    refined = [
        best_angle + offset * 0.25
        for offset in range(-3, 4)
        if -3 <= best_angle + offset * 0.25 <= 3
    ]
    best_angle = max(refined, key=projection_score)
    if abs(best_angle) < 0.25:
        return image
    return image.rotate(
        best_angle,
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=255,
    )


def preprocess_image(image: Image.Image) -> Image.Image:
    """Normalize scanned photographs before OCR using Pillow-only operations."""
    grayscale = ImageOps.grayscale(image.convert("RGB"))
    deskewed = _deskew(grayscale)
    denoised = ImageOps.autocontrast(deskewed).filter(ImageFilter.MedianFilter(3))
    radius = max(8, min(denoised.size) // 80)
    local_mean = denoised.filter(ImageFilter.BoxBlur(radius))
    darker_than_local = ImageChops.subtract(local_mean, denoised)
    thresholded = Image.eval(
        darker_than_local,
        lambda difference: 0 if difference > 10 else 255,
    )
    return thresholded.resize(
        (thresholded.width * 2, thresholded.height * 2),
        Image.Resampling.LANCZOS,
    )


def _ocr_image(image: Image.Image) -> OCRResult:
    try:
        import pytesseract
    except ImportError as error:
        raise ApplicationError(
            "LOCAL_OCR_UNAVAILABLE",
            "Install pytesseract and the local Tesseract OCR engine to process scanned documents.",
            503,
        ) from error

    executable = _tesseract_path()
    if executable is None:
        raise ApplicationError(
            "LOCAL_OCR_UNAVAILABLE",
            "The local Tesseract OCR engine was not found. Install it or set TESSERACT_CMD to its executable path.",
            503,
        )
    pytesseract.pytesseract.tesseract_cmd = executable
    try:
        result = pytesseract.image_to_data(
            preprocess_image(image),
            config="--psm 6",
            output_type=pytesseract.Output.DICT,
        )
    except pytesseract.TesseractNotFoundError as error:
        raise ApplicationError(
            "LOCAL_OCR_UNAVAILABLE",
            "The local Tesseract OCR engine was not found. Install it or set TESSERACT_CMD to its executable path.",
            503,
        ) from error
    lines: dict[tuple[str, str, str, str], list[str]] = {}
    confidences: list[float] = []
    for index, value in enumerate(result["text"]):
        word = value.strip()
        if not word:
            continue
        key = tuple(
            str(result[name][index])
            for name in ("page_num", "block_num", "par_num", "line_num")
        )
        lines.setdefault(key, []).append(word)
        confidence = float(result["conf"][index])
        if confidence >= 0:
            confidences.append(confidence)
    text = "\n".join(" ".join(words) for words in lines.values())
    confidence = (
        sum(confidences) / len(confidences) / 100
        if confidences
        else 0.0
    )
    return OCRResult(text, confidence)
