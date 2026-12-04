"""Source-grounded insurer letters and server-generated PDF rendering."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from io import BytesIO
from typing import Any, Literal
from xml.sax.saxutils import escape as escape_xml

from pydantic import BaseModel, ConfigDict, Field
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.database.cob_accumulator_repository import COBAccumulatorRepository
from app.mock_insurers.registry import InsurerPolicy, InsurerRegistry
from app.services.cob_engine import COBEngine
from app.services.financial_engine import Claim, PatientCoverage, PlanRules
from app.services.reconciliation import reconcile
from app.services.errors import ApplicationError


class LetterLineItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    description: str
    amount: Decimal
    service_date: date | None = None
    cpt_code: str | None = None
    cpt_code_note: str | None = None


class WorkflowLetter(BaseModel):
    model_config = ConfigDict(frozen=True)

    document_type: Literal["preauthorization", "reimbursement"]
    workflow_id: str
    letter_date: date
    insurer_id: str
    insurer_name: str
    plan_id: str
    insurer_reference: str
    patient_id: str
    patient_name: str
    member_id: str
    subject: str
    invoice_number: str | None = None
    dates_of_service: list[date] = Field(default_factory=list)
    mri_date: date | None = None
    radiologist: str | None = None
    clinical_summary: str | None = None
    medical_necessity: str | None = None
    planned_date: date | None = None
    line_items: list[LetterLineItem]
    total_amount: Decimal
    currency: Literal["INR"] = "INR"
    cob_statement: str
    estimated_insurer_share: Decimal
    estimated_patient_share: Decimal
    cost_share_basis: str
    warnings: list[str] = Field(default_factory=list)
    enclosures: list[str]
    signature_block: str | None = None
    disclaimer: str
    letter_text: str
    pdf_url: str = ""


class LetterGenerationResponse(BaseModel):
    workflow_id: str
    document_type: Literal["preauthorization", "reimbursement"]
    audit_status: str
    letters: list[WorkflowLetter]


def _format_inr(amount: Decimal) -> str:
    if amount == amount.to_integral_value():
        return f"INR {amount:,.0f}"
    return f"INR {amount:,.2f}"


def _decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, float):
        raise ApplicationError(
            "LETTER_AMOUNT_INVALID",
            f"The audited {field} must not be a binary float.",
            409,
        )
    try:
        amount = Decimal(str(value))
    except (ArithmeticError, ValueError):
        raise ApplicationError(
            "LETTER_AMOUNT_INVALID",
            f"The audited {field} is not a valid decimal amount.",
            409,
        ) from None
    if not amount.is_finite():
        raise ApplicationError(
            "LETTER_AMOUNT_INVALID",
            f"The audited {field} is not finite.",
            409,
        )
    return amount


def _required_audited_state(state: dict[str, Any]) -> dict[str, Any]:
    generated = state.get("generated_document")
    audit_status = (generated or {}).get("audit", {}).get("status")
    if state.get("status") != "COMPLETED" or audit_status != "passed":
        raise ApplicationError(
            "LETTER_AUDIT_FAILED",
            "Letters are available only for completed workflows whose financial audit passed.",
            409,
        )
    return generated


def _check_reconciliation(state: dict[str, Any]) -> dict[str, Any]:
    report = state.get("reconciliation_report")
    if not report or report.get("passed") is not True:
        raise ApplicationError(
            "LETTER_RECONCILIATION_REQUIRED",
            "A passing COB reconciliation is required before generating this letter.",
            409,
        )
    return report


def _state_insurers(
    state: dict[str, Any],
    registry: InsurerRegistry,
    *,
    require_pre_authorization: bool,
) -> list[tuple[str, InsurerPolicy, dict[str, Any]]]:
    request = state.get("request", {})
    policy_data = state.get("policy_data", {})
    configured = [
        ("primary", request.get("primary_insurer_id"), policy_data.get("primary")),
    ]
    if request.get("secondary_enabled"):
        configured.append(
            (
                "secondary",
                request.get("secondary_insurer_id"),
                policy_data.get("secondary"),
            )
        )

    service_code = str(request.get("service_code") or "").upper()
    procedure_codes = {
        str(item.get("cpt_code")).upper()
        for item in state.get("document", {}).get("services", [])
        if item.get("cpt_code")
    }
    results: list[tuple[str, InsurerPolicy, dict[str, Any]]] = []
    for role, insurer_id, coverage in configured:
        if not insurer_id or not coverage:
            continue
        insurer = registry.get(insurer_id)
        if insurer is None:
            raise ApplicationError(
                "INSURER_NOT_FOUND",
                f"Configured insurer {insurer_id!r} is unavailable.",
                409,
            )
        if require_pre_authorization:
            covered_codes = {
                item.upper() for item in coverage["benefits"]["covered_service_codes"]
            }
            required_codes = {
                item.upper()
                for item in coverage["authorization"]["required_service_codes"]
            }
            requires_authorization = (
                service_code in required_codes
                or bool(procedure_codes & required_codes)
            )
            if not requires_authorization or service_code not in covered_codes:
                continue
        results.append((role, insurer, coverage))
    return results


def _plan_rules(benefits: dict[str, Any]) -> PlanRules:
    currency = benefits.get("currency")
    if currency != "INR":
        raise ApplicationError(
            "LETTER_CURRENCY_MISMATCH",
            f"Plan {benefits.get('plan_id', '<unknown>')} must use INR; received {currency!r}.",
            409,
        )
    return PlanRules(
        policy_id=benefits["plan_id"],
        covered_service_codes=frozenset(benefits["covered_service_codes"]),
        deductible_remaining=_decimal(benefits["deductible_remaining"], "deductible"),
        coinsurance_rate=_decimal(benefits["coinsurance_rate"], "coinsurance rate"),
        policy_limit_remaining=(
            _decimal(benefits["policy_limit_remaining"], "policy limit")
            if benefits.get("policy_limit_remaining") is not None
            else None
        ),
        out_of_pocket_remaining=_decimal(
            benefits["out_of_pocket_remaining"], "out-of-pocket limit"
        ),
        secondary_max_payable=(
            _decimal(benefits["secondary_max_payable"], "secondary maximum")
            if benefits.get("secondary_max_payable") is not None
            else None
        ),
        secondary_payment_rate=_decimal(
            benefits["secondary_payment_rate"], "secondary payment rate"
        ),
    )


def simulate_pre_authorization_cost_share(
    state: dict[str, Any],
    accumulators: COBAccumulatorRepository | None,
) -> tuple[dict[str, Any], str, ReconciliationReport]:
    request = state["request"]
    document = state["document"]
    policy_data = state.get("policy_data", {})
    primary_data = policy_data.get("primary")
    if not primary_data:
        raise ApplicationError(
            "LETTER_COB_DATA_MISSING",
            "Primary plan benefits are unavailable for the cost estimate.",
            409,
        )
    secondary_data = (
        policy_data.get("secondary")
        if request.get("secondary_enabled")
        else None
    )
    billed_amount = document.get("total_amount")
    if billed_amount is None:
        raise ApplicationError(
            "LETTER_COB_DATA_MISSING",
            "The surgical estimate total is required to estimate cost shares.",
            409,
        )
    patient_id = request["patient_id"]
    claim = Claim(
        claim_id=f"SIM-LETTER-ESTIMATE-{state['workflow_id']}",
        patient_id=patient_id,
        service_code=request["service_code"],
        billed_amount=_decimal(billed_amount, "estimate total"),
    )
    coverage = PatientCoverage(
        primary_policy=_plan_rules(primary_data["benefits"]),
        secondary_policy=(
            _plan_rules(secondary_data["benefits"])
            if secondary_data is not None
            else None
        ),
        secondary_enabled=secondary_data is not None,
    )
    plan_year = (
        document.get("planned_date") or document.get("document_date") or date.today()
    )
    if isinstance(plan_year, str):
        plan_year = date.fromisoformat(plan_year)
    result = COBEngine(
        {patient_id: coverage},
        accumulators,
        persist_accumulators=False,
    ).process_claim(claim, plan_year=plan_year.year)
    if result.status != "processed":
        raise ApplicationError(
            "LETTER_COB_DATA_MISSING",
            "The deterministic COB engine could not calculate an estimate from the configured benefits.",
            409,
        )

    result_dict = result.to_dict()
    if result.primary_eob is None:
        raise ApplicationError(
            "LETTER_COB_DATA_MISSING",
            "The deterministic COB estimate did not return a primary EOB.",
            409,
        )

    def eob_for_reconciliation(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "currency": item["currency"],
            "billed_amount": item["billed_amount"],
            "payer_paid": item["payer_payment"],
            "patient_responsibility": item[
                "patient_responsibility_after_payment"
            ],
        }

    report = reconcile(
        result_dict,
        eob_for_reconciliation(result.primary_eob.to_dict()),
        (
            eob_for_reconciliation(result.secondary_eob.to_dict())
            if result.secondary_eob is not None
            else None
        ),
        {
            "currency": "INR",
            "billed_amount": result_dict["billed_amount"],
            "payer_paid": result_dict["primary_payment"],
        },
    )
    if not report.passed:
        raise ApplicationError(
            "LETTER_COB_RECONCILIATION_FAILED",
            "The deterministic estimate did not pass COB reconciliation.",
            409,
        )
    return (
        result_dict,
        "Deterministic simulated COB estimate, internally reconciled against its "
        "calculation EOBs; not an insurer adjudication.",
        report,
    )


def _audited_cost_share(
    state: dict[str, Any],
    accumulators: COBAccumulatorRepository | None,
    *,
    preauthorization: bool,
) -> tuple[dict[str, Any], str]:
    financial_result = state.get("financial_result")
    reconciliation = state.get("reconciliation_report")
    if (
        financial_result
        and reconciliation
        and reconciliation.get("passed") is True
    ):
        return financial_result, (
            state.get("financial_estimate_basis")
            or "Passing workflow EOB reconciliation."
        )
    if preauthorization:
        financial_result, basis, _ = simulate_pre_authorization_cost_share(
            state, accumulators
        )
        return financial_result, basis
    _check_reconciliation(state)
    raise ApplicationError(
        "LETTER_COB_DATA_MISSING",
        "The audited workflow has no reconciled financial result.",
        409,
    )


def _line_items(
    services: list[dict[str, Any]],
) -> list[LetterLineItem]:
    result = []
    for service in services:
        amount = service.get("amount")
        if amount is None:
            raise ApplicationError(
                "LETTER_SOURCE_AMOUNT_MISSING",
                "Every source service line must include its printed amount.",
                409,
            )
        cpt_code = service.get("cpt_code")
        inferred = (
            service.get("cpt_code_origin") == "ai_suggested"
            or service.get("cpt_code_verified") is False
        )
        result.append(
            LetterLineItem(
                description=service.get("description", ""),
                amount=_decimal(amount, "source line amount"),
                service_date=(
                    date.fromisoformat(service["service_date"])
                    if service.get("service_date")
                    else None
                ),
                cpt_code=cpt_code,
                cpt_code_note=(
                    "suggested, unverified: confirm with clinic"
                    if cpt_code and inferred
                    else None
                ),
            )
        )
    if not result:
        raise ApplicationError(
            "LETTER_SOURCE_LINES_MISSING",
            "The source document contains no service lines to include.",
            409,
        )
    return result


def _role_and_other_insurer(
    insurer_id: str,
    state: dict[str, Any],
    registry: InsurerRegistry,
) -> tuple[str, str]:
    order = state.get("cob_order") or {}
    primary_id = order.get("primary_insurer_id")
    secondary_id = order.get("secondary_insurer_id")
    role = (
        "primary"
        if insurer_id == primary_id
        else "secondary"
        if insurer_id == secondary_id
        else "not determined"
    )
    other_id = (
        secondary_id
        if insurer_id == primary_id
        else primary_id
        if insurer_id == secondary_id
        else None
    )
    if other_id is None:
        configured = state.get("request", {}).get("secondary_insurer_id")
        if configured and configured != insurer_id:
            other_id = configured
    other = registry.get(other_id) if other_id else None
    other_name = (
        other.insurer_name
        if other
        else "No other active insurer is recorded"
    )
    request = state.get("request", {})
    if (
        role == "primary"
        and request.get("secondary_insurer_id")
        and not request.get("secondary_enabled")
    ):
        excluded = registry.get(request["secondary_insurer_id"])
        if excluded:
            other_name = (
                f"{excluded.insurer_name} (not covering this service in the "
                "simulator)"
            )
    return role, other_name


def _cob_statement(
    insurer: InsurerPolicy,
    role: str,
    other_name: str,
) -> str:
    if role == "not determined":
        return (
            f"{insurer.insurer_name} payer order was not determined in the saved "
            "coverage record."
        )
    return (
        f"{insurer.insurer_name} is the {role} insurer under the saved simulated "
        f"COB order. The other insurer is {other_name}."
    )


def _line_text(item: LetterLineItem) -> str:
    label = f"CPT {item.cpt_code}: " if item.cpt_code else ""
    note = f" ({item.cpt_code_note})" if item.cpt_code_note else ""
    service_date = (
        f", service date {item.service_date.isoformat()}"
        if item.service_date
        else ""
    )
    return (
        f"{label}{item.description}{note}{service_date} — "
        f"{_format_inr(item.amount)}"
    )


def _base_letter_text(letter: WorkflowLetter) -> str:
    lines = [
        "DuCO-Agent — Simulated Insurance Coordination",
        f"Date: {letter.letter_date.strftime('%d %B %Y')}",
        f"To: {letter.insurer_name}",
        f"Insurer reference: {letter.insurer_reference}",
        f"Patient: {letter.patient_name} ({letter.patient_id})",
        f"SIM- member ID: {letter.member_id}",
        f"Plan: {letter.plan_id}",
        f"Subject: {letter.subject}",
        "Dear Claims Review Team,",
    ]
    if letter.document_type == "preauthorization":
        lines.extend(
            [
                f"Clinical summary: {letter.clinical_summary}",
                f"Medical-necessity justification: {letter.medical_necessity}",
            ]
        )
        if letter.radiologist:
            lines.append(f"Radiologist: {letter.radiologist}")
        if letter.mri_date:
            lines.append(f"MRI report date: {letter.mri_date.isoformat()}")
        if letter.planned_date:
            lines.append(f"Planned procedure date: {letter.planned_date.isoformat()}")
        lines.append("Procedures:")
    else:
        lines.append(
            f"Invoice number: {letter.invoice_number or 'Not stated on the invoice'}"
        )
        lines.append(
            "Dates of service: "
            + (
                ", ".join(item.isoformat() for item in letter.dates_of_service)
                if letter.dates_of_service
                else "Not stated on the invoice"
            )
        )
        lines.append("Invoice line items:")
    lines.extend(_line_text(item) for item in letter.line_items)
    lines.extend(
        [
            f"Total: {_format_inr(letter.total_amount)}",
            f"Coordination of benefits: {letter.cob_statement}",
            (
                f"Estimated {letter.insurer_name} share: "
                f"{_format_inr(letter.estimated_insurer_share)}; "
                f"estimated patient share: "
                f"{_format_inr(letter.estimated_patient_share)}."
            ),
            f"Cost-share basis: {letter.cost_share_basis}",
        ]
    )
    lines.extend(f"Warning: {item}" for item in letter.warnings)
    lines.append("Enclosures: " + "; ".join(letter.enclosures))
    if letter.signature_block:
        lines.extend(["", letter.signature_block])
    lines.extend(["", letter.disclaimer])
    return "\n".join(lines)


def _format_letter(
    *,
    document_type: Literal["preauthorization", "reimbursement"],
    workflow_id: str,
    state: dict[str, Any],
    insurer: InsurerPolicy,
    registry: InsurerRegistry,
    role: str,
    financial_result: dict[str, Any],
    cost_share_basis: str,
    pdf_url: str,
    letter_date: date,
) -> WorkflowLetter:
    request = state["request"]
    document = state["document"]
    lines = _line_items(document.get("services", []))
    total_amount = document.get("total_amount")
    if total_amount is None:
        raise ApplicationError(
            "LETTER_SOURCE_TOTAL_MISSING",
            "The source document does not contain a stated total amount.",
            409,
        )
    payer_field = (
        "primary_payment" if role == "primary" else "secondary_payment"
    )
    estimated_insurer_share = _decimal(
        financial_result[payer_field],
        f"{role} payer share",
    )
    estimated_patient_share = _decimal(
        financial_result["final_out_of_pocket"],
        "final patient responsibility",
    )
    other_role, other_name = _role_and_other_insurer(
        insurer.insurer_id, state, registry
    )
    cob_statement = _cob_statement(insurer, other_role, other_name)

    warnings: list[str] = []
    if document_type == "preauthorization":
        mri = next(
            (
                item
                for item in state.get("supporting_documents", [])
                if item.get("document_type") == "mri_report"
            ),
            None,
        )
        if mri is None or not mri.get("medical_findings"):
            raise ApplicationError(
                "LETTER_MRI_EVIDENCE_MISSING",
                "A linked MRI report with source findings is required for this letter.",
                409,
            )
        finding_quotes = [f"“{item}”" for item in mri["medical_findings"]]
        clinical_summary = "; ".join(finding_quotes)
        if not mri.get("report_date"):
            raise ApplicationError(
                "LETTER_MRI_DATE_MISSING",
                "The linked MRI report date is required for this letter.",
                409,
            )
        mri_date = date.fromisoformat(mri["report_date"])
        medical_necessity = (
            "This request is submitted for review based only on the source MRI "
            f"findings quoted above and the procedures listed in the surgeon's "
            f"estimate: {clinical_summary}. No additional clinical facts have "
            "been added."
        )
        if not any(item.cpt_code in {"29888", "29881"} for item in lines):
            raise ApplicationError(
                "LETTER_PROCEDURES_MISSING",
                "The source estimate does not contain the requested explicit CPT codes.",
                409,
            )
        planned_value = document.get("planned_date")
        planned_date = (
            date.fromisoformat(planned_value) if planned_value else None
        )
        warnings = ["Requested, not approved."]
        subject = "Request for Prior Authorization"
        enclosures = [
            state["document"].get("file_name", "Surgeon estimate"),
            mri.get("file_name", "MRI report"),
        ]
        signature_block = (
            "Respectfully submitted,\n\n"
            "Surgeon: ______________________________\n"
            "Signature: ____________________________\n"
            "Date: __________________________________"
        )
    else:
        clinical_summary = None
        medical_necessity = None
        mri_date = None
        planned_date = None
        signature_block = None
        subject = "Retrospective Reimbursement Claim — Physiotherapy Services"
        enclosures = ["Physiotherapy invoice", "Clinic notes"]
        if not document.get("diagnosis"):
            warnings.append(
                "Diagnosis not stated on the invoice; clinic documentation required"
            )
        if not document.get("invoice_number"):
            warnings.append("Invoice number not stated on the invoice.")
        if not request.get("secondary_enabled"):
            warnings.append(
                "No secondary insurer was active in this workflow."
            )

    letter = WorkflowLetter(
        document_type=document_type,
        workflow_id=workflow_id,
        letter_date=letter_date,
        insurer_id=insurer.insurer_id,
        insurer_name=insurer.insurer_name,
        plan_id=insurer.plan_id,
        insurer_reference=(
            f"SIM-{document_type.upper()}-{workflow_id[:8]}-{insurer.insurer_id}"
        ),
        patient_id=request["patient_id"],
        patient_name=document.get("patient_name") or "Patient name not stated",
        member_id=request["member_id"],
        subject=subject,
        invoice_number=document.get("invoice_number"),
        dates_of_service=[
            date.fromisoformat(item)
            for item in document.get("service_dates", [])
        ],
        mri_date=mri_date,
        radiologist=(
            mri.get("radiologist")
            if document_type == "preauthorization"
            else None
        ),
        clinical_summary=clinical_summary,
        medical_necessity=medical_necessity,
        planned_date=planned_date,
        line_items=lines,
        total_amount=_decimal(total_amount, "source total"),
        cob_statement=cob_statement,
        estimated_insurer_share=estimated_insurer_share,
        estimated_patient_share=estimated_patient_share,
        cost_share_basis=cost_share_basis,
        warnings=warnings,
        enclosures=enclosures,
        signature_block=signature_block,
        disclaimer=(
            "Simulated assessment only. This document is a request or claim "
            "summary, not an insurer authorization, approval, or guarantee of payment."
        ),
        letter_text="",
        pdf_url=pdf_url,
    )
    return letter.model_copy(update={"letter_text": _base_letter_text(letter)})


def build_preauthorization_letters(
    workflow_id: str,
    state: dict[str, Any],
    registry: InsurerRegistry,
    accumulators: COBAccumulatorRepository | None,
    *,
    pdf_url_for_insurer: Any,
    letter_date: date | None = None,
) -> list[WorkflowLetter]:
    _required_audited_state(state)
    if state.get("request", {}).get("workflow_type") != "pre_authorization":
        raise ApplicationError(
            "LETTER_WORKFLOW_TYPE_MISMATCH",
            "Pre-authorization letters require a pre-authorization workflow.",
            409,
        )
    financial_result, cost_share_basis = _audited_cost_share(
        state,
        accumulators,
        preauthorization=True,
    )
    candidates = _state_insurers(
        state,
        registry,
        require_pre_authorization=True,
    )
    if not candidates:
        raise ApplicationError(
            "PREAUTH_NOT_REQUIRED",
            "No active insurer in this workflow requires pre-authorization for the documented service.",
            409,
        )
    today = letter_date or date.today()
    return [
        _format_letter(
            document_type="preauthorization",
            workflow_id=workflow_id,
            state=state,
            insurer=insurer,
            registry=registry,
            role=role,
            financial_result=financial_result,
            cost_share_basis=cost_share_basis,
            pdf_url=pdf_url_for_insurer(insurer.insurer_id),
            letter_date=today,
        )
        for role, insurer, _ in candidates
    ]


def build_reimbursement_letters(
    workflow_id: str,
    state: dict[str, Any],
    registry: InsurerRegistry,
    accumulators: COBAccumulatorRepository | None = None,
    *,
    pdf_url_for_insurer: Any,
    letter_date: date | None = None,
) -> list[WorkflowLetter]:
    _required_audited_state(state)
    if state.get("request", {}).get("workflow_type") != "reimbursement":
        raise ApplicationError(
            "LETTER_WORKFLOW_TYPE_MISMATCH",
            "Reimbursement letters require a reimbursement workflow.",
            409,
        )
    _check_reconciliation(state)
    financial_result, cost_share_basis = _audited_cost_share(
        state,
        accumulators,
        preauthorization=False,
    )
    payers = _state_insurers(
        state,
        registry,
        require_pre_authorization=False,
    )
    claim_results = state.get("claim_results", {})
    active_claim_insurers = {
        item.get("insurer_id")
        for key in ("primary", "secondary")
        if (item := claim_results.get(key))
    }
    candidates = [
        item for item in payers if item[1].insurer_id in active_claim_insurers
    ]
    if not candidates:
        raise ApplicationError(
            "LETTER_CLAIM_DATA_MISSING",
            "No submitted insurer claim is available for this reimbursement workflow.",
            409,
        )
    today = letter_date or date.today()
    return [
        _format_letter(
            document_type="reimbursement",
            workflow_id=workflow_id,
            state=state,
            insurer=insurer,
            registry=registry,
            role=role,
            financial_result=financial_result,
            cost_share_basis=cost_share_basis,
            pdf_url=pdf_url_for_insurer(insurer.insurer_id),
            letter_date=today,
        )
        for role, insurer, _ in candidates
    ]


def render_letter_pdf(letter: WorkflowLetter) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=20 * mm,
        leftMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=letter.subject,
        author="DuCO-Agent simulated assessment",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "DucoLetterTitle",
        parent=styles["Title"],
        alignment=TA_CENTER,
        textColor=colors.HexColor("#13385f"),
        spaceAfter=8 * mm,
    )
    body_style = ParagraphStyle(
        "DucoLetterBody",
        parent=styles["BodyText"],
        leading=14,
        spaceAfter=4,
    )
    story = [
        Paragraph("DuCO-Agent", title_style),
        Paragraph(
            escape_xml(letter.subject),
            ParagraphStyle(
                "DucoSubject",
                parent=styles["Heading2"],
                textColor=colors.HexColor("#13385f"),
            ),
        ),
        Spacer(1, 3 * mm),
    ]
    fields = [
        ("Date", letter.letter_date.strftime("%d %B %Y")),
        ("To", letter.insurer_name),
        ("Insurer reference", letter.insurer_reference),
        ("Patient", f"{letter.patient_name} ({letter.patient_id})"),
        ("SIM- member ID", letter.member_id),
        ("Plan", letter.plan_id),
    ]
    story.extend(
        Paragraph(f"<b>{escape_xml(label)}:</b> {escape_xml(value)}", body_style)
        for label, value in fields
    )
    if letter.invoice_number or letter.document_type == "reimbursement":
        story.append(
            Paragraph(
                "<b>Invoice number:</b> "
                + escape_xml(letter.invoice_number or "Not stated on the invoice"),
                body_style,
            )
        )
        dates = ", ".join(item.isoformat() for item in letter.dates_of_service)
        story.append(
            Paragraph(
                "<b>Dates of service:</b> "
                + escape_xml(dates or "Not stated on the invoice"),
                body_style,
            )
        )
    if letter.document_type == "preauthorization":
        story.append(Paragraph("<b>Clinical summary (source MRI findings):</b>", body_style))
        story.append(Paragraph(escape_xml(letter.clinical_summary or ""), body_style))
        if letter.mri_date:
            story.append(
                Paragraph(
                    f"<b>MRI report date:</b> {letter.mri_date.isoformat()}",
                    body_style,
                )
            )
        if letter.radiologist:
            story.append(
                Paragraph(
                    f"<b>Radiologist:</b> {escape_xml(letter.radiologist)}",
                    body_style,
                )
            )
        if letter.medical_necessity:
            story.append(
                Paragraph(
                    f"<b>Medical-necessity justification:</b> "
                    f"{escape_xml(letter.medical_necessity)}",
                    body_style,
                )
            )
        if letter.planned_date:
            story.append(
                Paragraph(
                    f"<b>Planned procedure date:</b> {letter.planned_date.isoformat()}",
                    body_style,
                )
            )
    table_rows = [["CPT", "Description", "Service date", "Amount"]]
    for item in letter.line_items:
        code = item.cpt_code or "—"
        if item.cpt_code_note:
            code += "\n" + item.cpt_code_note
        description = item.description
        table_rows.append(
            [
                Paragraph(escape_xml(code).replace("\n", "<br/>"), body_style),
                Paragraph(escape_xml(description).replace("\n", "<br/>"), body_style),
                item.service_date.isoformat() if item.service_date else "—",
                _format_inr(item.amount),
            ]
        )
    table_rows.append(["", "Total", "", _format_inr(letter.total_amount)])
    table = Table(table_rows, colWidths=[25 * mm, 77 * mm, 31 * mm, 37 * mm], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf1f8")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#13385f")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#bdc9d6")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (-1, 1), (-1, -1), "RIGHT"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.extend([Spacer(1, 4 * mm), table, Spacer(1, 5 * mm)])
    story.extend(
        [
            Paragraph(
                f"<b>Coordination of benefits:</b> {escape_xml(letter.cob_statement)}",
                body_style,
            ),
            Paragraph(
                f"<b>Estimated insurer share:</b> "
                f"{_format_inr(letter.estimated_insurer_share)}; "
                f"<b>estimated patient share:</b> "
                f"{_format_inr(letter.estimated_patient_share)}.",
                body_style,
            ),
            Paragraph(
                f"<b>Cost-share basis:</b> {escape_xml(letter.cost_share_basis)}",
                body_style,
            ),
        ]
    )
    story.extend(
        Paragraph(f"<b>Warning:</b> {escape_xml(item)}", body_style)
        for item in letter.warnings
    )
    story.append(
        Paragraph(
            f"<b>Enclosures:</b> {escape_xml('; '.join(letter.enclosures))}",
            body_style,
        )
    )
    if letter.signature_block:
        story.append(Spacer(1, 5 * mm))
        story.append(
            Paragraph(
                escape_xml(letter.signature_block).replace("\n", "<br/>"),
                body_style,
            )
        )
    story.append(Spacer(1, 5 * mm))
    story.append(Paragraph(escape_xml(letter.disclaimer), body_style))
    document.build(story)
    return buffer.getvalue()
