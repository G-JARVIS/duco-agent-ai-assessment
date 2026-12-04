from decimal import Decimal

from app.services.reconciliation import (
    DiscrepancyCode,
    reconcile,
)


def test_reconcile_detects_secondary_payment_and_patient_balance_difference() -> None:
    report = reconcile(
        {
            "currency": "INR",
            "billed_amount": "1000.00",
            "eligible_expense": "1000.00",
            "primary_payment": "400.00",
            "secondary_payment": "600.00",
            "final_out_of_pocket": "0.00",
        },
        {"currency": "INR", "payer_paid": "400.00", "patient_responsibility": "600.00"},
        {"currency": "INR", "payer_paid": "480.00", "patient_responsibility": "120.00"},
        {"currency": "INR", "billed_amount": "1000.00", "payer_paid": "400.00"},
    )

    assert report.passed is False
    assert report.tolerance == Decimal("0.00")
    assert {item.code for item in report.discrepancies} == {
        DiscrepancyCode.SECONDARY_PAYMENT_MISMATCH,
        DiscrepancyCode.TOTAL_PAYMENT_MISMATCH,
        DiscrepancyCode.PATIENT_RESPONSIBILITY_MISMATCH,
    }


def test_reconcile_rejects_currency_mismatch_without_conversion() -> None:
    report = reconcile(
        {
            "currency": "INR",
            "billed_amount": "10.00",
            "eligible_expense": "10.00",
            "primary_payment": "10.00",
            "secondary_payment": "0.00",
            "final_out_of_pocket": "0.00",
        },
        {"currency": "USD", "payer_paid": "10.00", "patient_responsibility": "0.00"},
        None,
        {"currency": "INR", "billed_amount": "10.00", "payer_paid": "10.00"},
    )

    assert report.passed is False
    assert any(
        item.code == DiscrepancyCode.CURRENCY_MISMATCH
        and item.object_name == "primary_eob"
        for item in report.discrepancies
    )


def test_reconcile_rejects_payments_above_eligible_expense() -> None:
    report = reconcile(
        {
            "currency": "INR",
            "billed_amount": "10.00",
            "eligible_expense": "10.00",
            "primary_payment": "8.00",
            "secondary_payment": "3.00",
            "final_out_of_pocket": "0.00",
        },
        {"currency": "INR", "payer_paid": "8.00", "patient_responsibility": "2.00"},
        {"currency": "INR", "payer_paid": "3.00", "patient_responsibility": "0.00"},
        {"currency": "INR", "billed_amount": "10.00", "payer_paid": "8.00"},
    )

    assert any(
        item.code == DiscrepancyCode.PAYMENT_EXCEEDS_ELIGIBLE
        for item in report.discrepancies
    )
