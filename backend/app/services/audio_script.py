"""Deterministic, patient-friendly narration from audited COB results."""

from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal
from typing import Any

from app.models.agent_workflow import WorkflowAudioScriptResponse
from app.mock_insurers.registry import InsurerRegistry
from app.services.errors import ApplicationError
from app.services.reconciliation import ReconciliationReport

_ONES = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)
_TENS = (
    "",
    "",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
)
_NUMBER_WORD = (
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|"
    r"twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|"
    r"nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
    r"hundred|thousand|lakh|crore)"
)
_SPOKEN_MONEY = re.compile(
    rf"\b{_NUMBER_WORD}(?:\s+{_NUMBER_WORD})*\s+rupees?"
    rf"(?:\s+and\s+{_NUMBER_WORD}(?:\s+{_NUMBER_WORD})*\s+pais(?:a|e))?\b"
)


def _under_hundred(value: int) -> str:
    if value < 20:
        return _ONES[value]
    tens, ones = divmod(value, 10)
    return _TENS[tens] + (f" {_ONES[ones]}" if ones else "")


def _under_thousand(value: int) -> str:
    hundreds, remainder = divmod(value, 100)
    parts = []
    if hundreds:
        parts.append(f"{_ONES[hundreds]} hundred")
    if remainder:
        parts.append(_under_hundred(remainder))
    return " ".join(parts) or "zero"


def _number_words(value: int) -> str:
    if value < 1000:
        return _under_thousand(value)
    for divisor, label in (
        (10_000_000, "crore"),
        (100_000, "lakh"),
        (1_000, "thousand"),
    ):
        if value >= divisor:
            quotient, remainder = divmod(value, divisor)
            suffix = _number_words(remainder) if remainder else ""
            return " ".join(
                part
                for part in (
                    _number_words(quotient),
                    label,
                    suffix,
                )
                if part
            )
    return "zero"


def _spoken_rupees(value: Any) -> str:
    if isinstance(value, float):
        raise ApplicationError(
            "AUDIO_AMOUNT_INVALID",
            "Reconciled audio amounts must not be binary floats.",
            409,
        )
    try:
        amount = Decimal(str(value))
    except (ArithmeticError, ValueError):
        raise ApplicationError(
            "AUDIO_AMOUNT_INVALID",
            "A reconciled audio amount is not a valid decimal.",
            409,
        ) from None
    if not amount.is_finite() or amount < 0:
        raise ApplicationError(
            "AUDIO_AMOUNT_INVALID",
            "Reconciled audio amounts must be finite and non-negative.",
            409,
        )
    paise_value = amount * 100
    if paise_value != paise_value.to_integral_value():
        raise ApplicationError(
            "AUDIO_AMOUNT_INVALID",
            "Reconciled audio amounts may not have fractions smaller than one paise.",
            409,
        )
    paise_total = int(paise_value)
    rupees, paise = divmod(paise_total, 100)
    unit = "rupee" if rupees == 1 else "rupees"
    spoken = f"{_number_words(rupees)} {unit}"
    if paise:
        paise_unit = "paisa" if paise == 1 else "paise"
        spoken += f" and {_number_words(paise)} {paise_unit}"
    return spoken


def _required_financial_result(state: dict[str, Any]) -> dict[str, Any]:
    generated = state.get("generated_document") or {}
    report_data = state.get("reconciliation_report")
    if (
        state.get("status") != "COMPLETED"
        or generated.get("audit", {}).get("status") != "passed"
        or not report_data
    ):
        raise ApplicationError(
            "AUDIO_AUDIT_FAILED",
            "Audio scripts are available only after a completed workflow passes its financial audit.",
            409,
        )
    report = ReconciliationReport.model_validate(report_data)
    if not report.passed or report.discrepancies:
        raise ApplicationError(
            "AUDIO_AUDIT_FAILED",
            "The workflow reconciliation did not pass; no financial narration was generated.",
            409,
        )
    result = state.get("financial_result") or generated.get("financial_breakdown")
    if not result or result.get("currency") != "INR":
        raise ApplicationError(
            "AUDIO_FINANCIAL_RESULT_MISSING",
            "A reconciled INR financial result is required for the audio script.",
            409,
        )
    return result


def _plan_label(registry: InsurerRegistry, insurer_id: str) -> str:
    insurer = registry.get(insurer_id)
    if insurer is None:
        raise ApplicationError(
            "AUDIO_INSURER_MISSING",
            "The insurer for the saved COB order is unavailable.",
            409,
        )
    return insurer.plan_name.removeprefix("Simulated Assessment ")


def _primary_reason(strategy: str) -> str:
    reasons = {
        "single_plan": "it is the only plan in this workflow",
        "policyholder": "you are the policyholder on this plan",
        "birthday_rule": "the birthday rule puts this plan first",
        "longer_coverage": "this plan has covered you for longer",
    }
    reason = reasons.get(strategy)
    if reason is None:
        raise ApplicationError(
            "AUDIO_COB_ORDER_MISSING",
            "The saved COB order has no supported rationale.",
            409,
        )
    return reason


def _render_template(
    *,
    patient_name: str,
    result: dict[str, Any],
    primary_plan: str,
    secondary_plan: str | None,
    primary_reason: str,
    preauthorization: bool,
) -> str:
    primary_eob = result.get("primary_eob")
    if not primary_eob:
        raise ApplicationError(
            "AUDIO_FINANCIAL_RESULT_MISSING",
            "The reconciled result has no primary EOB deductible amount.",
            409,
        )
    amounts = {
        "bill": _spoken_rupees(result["billed_amount"]),
        "deductible": _spoken_rupees(primary_eob["deductible_applied"]),
        "primary": _spoken_rupees(result["primary_payment"]),
        "secondary": _spoken_rupees(result["secondary_payment"]),
        "patient": _spoken_rupees(result["final_out_of_pocket"]),
    }
    lines = [
        f"Hello, {patient_name}. Here is your cost summary.",
        f"The total bill is {amounts['bill']}.",
        f"The deductible is {amounts['deductible']}. You pay this part first.",
        f"{primary_plan} pays first because {primary_reason}.",
        f"The primary plan pays {amounts['primary']}.",
    ]
    if secondary_plan:
        lines.append(
            f"{secondary_plan} pays {amounts['secondary']} after the primary plan."
        )
    else:
        lines.append(
            f"There is no secondary payment. The secondary plan pays {amounts['secondary']}."
        )
    lines.append(
        f"The final amount left for you is {amounts['patient']}."
    )
    if preauthorization:
        lines.extend(
            [
                "This is an estimate from simulated plan rules, not an insurer decision.",
                "Before surgery, wait for the real insurer's approval. Your care team can help with next steps.",
            ]
        )
    else:
        lines.append(
            "Keep your invoice and clinic notes. Your care team can help you check the claim."
        )
    return " ".join(lines)


def _numbers_match_reconciled_result(
    script: str,
    result: dict[str, Any],
) -> bool:
    primary_eob = result.get("primary_eob")
    if not primary_eob:
        return False
    expected = Counter(
        (
            _spoken_rupees(result["billed_amount"]),
            _spoken_rupees(primary_eob["deductible_applied"]),
            _spoken_rupees(result["primary_payment"]),
            _spoken_rupees(result["secondary_payment"]),
            _spoken_rupees(result["final_out_of_pocket"]),
        )
    )
    return (
        not re.search(r"\d", script)
        and Counter(_SPOKEN_MONEY.findall(script)) == expected
    )


def build_workflow_audio_script(
    workflow_id: str,
    state: dict[str, Any],
    registry: InsurerRegistry,
) -> WorkflowAudioScriptResponse:
    result = _required_financial_result(state)
    order = state.get("cob_order") or {}
    if not order.get("determined") or not order.get("primary_insurer_id"):
        raise ApplicationError(
            "AUDIO_COB_ORDER_MISSING",
            "A confirmed COB order is required before generating the audio script.",
            409,
        )
    request = state.get("request") or {}
    primary_id = order["primary_insurer_id"]
    secondary_id = order.get("secondary_insurer_id")
    secondary_enabled = bool(request.get("secondary_enabled"))
    primary_plan = _plan_label(registry, primary_id)
    secondary_plan = (
        _plan_label(registry, secondary_id)
        if secondary_enabled and secondary_id
        else None
    )
    patient_name = state.get("document", {}).get("patient_name")
    if not patient_name:
        raise ApplicationError(
            "AUDIO_PATIENT_NAME_MISSING",
            "A patient name from the source document is required for the audio script.",
            409,
        )
    preauthorization = request.get("workflow_type") == "pre_authorization"
    template = _render_template(
        patient_name=patient_name,
        result=result,
        primary_plan=primary_plan,
        secondary_plan=secondary_plan,
        primary_reason=_primary_reason(order.get("strategy", "")),
        preauthorization=preauthorization,
    )
    if not _numbers_match_reconciled_result(template, result):
        raise ApplicationError(
            "AUDIO_SCRIPT_VALIDATION_FAILED",
            "The deterministic audio script failed its reconciled-amount validation.",
            500,
        )
    return WorkflowAudioScriptResponse(
        workflow_id=workflow_id,
        patient_name=patient_name,
        locale="en-IN",
        audit_status="passed",
        script=template,
        financial_result=result,
    )
