"""Exact-paise reconciliation between COB calculations and simulated insurer EOBs."""

from __future__ import annotations

from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict

TOLERANCE = Decimal("0.00")


class DiscrepancyCode(str, Enum):
    CURRENCY_MISMATCH = "currency_mismatch"
    SUBMITTED_AMOUNT_MISMATCH = "submitted_amount_mismatch"
    PRIMARY_PAYMENT_MISMATCH = "primary_payment_mismatch"
    SECONDARY_PAYMENT_MISMATCH = "secondary_payment_mismatch"
    TOTAL_PAYMENT_MISMATCH = "total_payment_mismatch"
    PATIENT_RESPONSIBILITY_MISMATCH = "patient_responsibility_mismatch"
    PAYMENT_EXCEEDS_ELIGIBLE = "payment_exceeds_eligible"
    LEDGER_MISMATCH = "ledger_mismatch"


class ReconciliationDiscrepancy(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: DiscrepancyCode
    object_name: str
    message: str
    expected: Decimal | str | None = None
    actual: Decimal | str | None = None


class ReconciliationReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool
    tolerance: Decimal = TOLERANCE
    discrepancies: list[ReconciliationDiscrepancy]


def _amount(item: dict[str, Any], field: str, object_name: str) -> Decimal:
    value = item[field]
    if isinstance(value, float):
        raise TypeError(f"{object_name}.{field} must not be a float")
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError(f"{object_name}.{field} must be finite")
    return amount


def reconcile(
    cob_result: dict[str, Any],
    primary_eob: dict[str, Any],
    secondary_eob: dict[str, Any] | None,
    submitted_claim: dict[str, Any],
) -> ReconciliationReport:
    """Compare COB against submitted claim and payer EOB amounts without rounding."""
    discrepancies: list[ReconciliationDiscrepancy] = []
    objects = {
        "cob_result": cob_result,
        "submitted_claim": submitted_claim,
        "primary_eob": primary_eob,
    }
    if secondary_eob is not None:
        objects["secondary_eob"] = secondary_eob

    currency = cob_result.get("currency")
    for object_name, item in objects.items():
        observed_currency = item.get("currency")
        if observed_currency != currency or observed_currency != "INR":
            discrepancies.append(
                ReconciliationDiscrepancy(
                    code=DiscrepancyCode.CURRENCY_MISMATCH,
                    object_name=object_name,
                    message=f"{object_name} currency must be INR and match COB currency.",
                    expected="INR",
                    actual=str(observed_currency),
                )
            )

    billed = _amount(cob_result, "billed_amount", "cob_result")
    submitted_amount = _amount(submitted_claim, "billed_amount", "submitted_claim")
    if abs(billed - submitted_amount) > TOLERANCE:
        discrepancies.append(
            ReconciliationDiscrepancy(
                code=DiscrepancyCode.SUBMITTED_AMOUNT_MISMATCH,
                object_name="submitted_claim",
                message="Submitted claim amount does not match the COB billed amount.",
                expected=billed,
                actual=submitted_amount,
            )
        )

    primary_paid = _amount(cob_result, "primary_payment", "cob_result")
    secondary_paid = _amount(cob_result, "secondary_payment", "cob_result")
    primary_eob_paid = _amount(primary_eob, "payer_paid", "primary_eob")
    if abs(primary_paid - primary_eob_paid) > TOLERANCE:
        discrepancies.append(
            ReconciliationDiscrepancy(
                code=DiscrepancyCode.PRIMARY_PAYMENT_MISMATCH,
                object_name="primary_eob",
                message="Primary insurer payment does not match the COB calculation.",
                expected=primary_paid,
                actual=primary_eob_paid,
            )
        )
    submitted_primary_paid = _amount(
        submitted_claim, "payer_paid", "submitted_claim"
    )
    if abs(primary_eob_paid - submitted_primary_paid) > TOLERANCE:
        discrepancies.append(
            ReconciliationDiscrepancy(
                code=DiscrepancyCode.PRIMARY_PAYMENT_MISMATCH,
                object_name="submitted_claim",
                message="Primary claim payment does not match its EOB.",
                expected=primary_eob_paid,
                actual=submitted_primary_paid,
            )
        )

    secondary_eob_paid = (
        _amount(secondary_eob, "payer_paid", "secondary_eob")
        if secondary_eob is not None
        else Decimal("0.00")
    )
    if abs(secondary_paid - secondary_eob_paid) > TOLERANCE:
        discrepancies.append(
            ReconciliationDiscrepancy(
                code=DiscrepancyCode.SECONDARY_PAYMENT_MISMATCH,
                object_name="secondary_eob",
                message="Secondary insurer payment does not match the COB calculation.",
                expected=secondary_paid,
                actual=secondary_eob_paid,
            )
        )

    total_paid = primary_paid + secondary_paid
    eob_total_paid = primary_eob_paid + secondary_eob_paid
    if abs(total_paid - eob_total_paid) > TOLERANCE:
        discrepancies.append(
            ReconciliationDiscrepancy(
                code=DiscrepancyCode.TOTAL_PAYMENT_MISMATCH,
                object_name="payer_payments",
                message="Total payer payments do not match the insurer EOBs.",
                expected=total_paid,
                actual=eob_total_paid,
            )
        )

    eligible = _amount(cob_result, "eligible_expense", "cob_result")
    if primary_paid < -TOLERANCE or secondary_paid < -TOLERANCE or total_paid > eligible + TOLERANCE:
        discrepancies.append(
            ReconciliationDiscrepancy(
                code=DiscrepancyCode.PAYMENT_EXCEEDS_ELIGIBLE,
                object_name="payer_payments",
                message="Payer payments are negative or exceed eligible expense.",
                expected=eligible,
                actual=total_paid,
            )
        )

    patient_responsibility = _amount(
        cob_result, "final_out_of_pocket", "cob_result"
    )
    final_eob = secondary_eob or primary_eob
    eob_responsibility = _amount(
        final_eob, "patient_responsibility", "final_eob"
    )
    if abs(patient_responsibility - eob_responsibility) > TOLERANCE:
        discrepancies.append(
            ReconciliationDiscrepancy(
                code=DiscrepancyCode.PATIENT_RESPONSIBILITY_MISMATCH,
                object_name="patient_responsibility",
                message="Final patient responsibility does not match the insurer EOBs.",
                expected=patient_responsibility,
                actual=eob_responsibility,
            )
        )

    return ReconciliationReport(
        passed=not discrepancies,
        discrepancies=discrepancies,
    )
