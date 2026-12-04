"""Builds and serializes auditable payer explanations of benefits."""

import json
from decimal import Decimal
from typing import Any

from app.services.financial_engine import EOB, LedgerEntry, money


class EOBService:
    """Creates primary/secondary EOB records from calculation results."""

    @staticmethod
    def create(
        *,
        claim_id: str,
        patient_id: str,
        service_code: str,
        payer_role: str,
        policy_id: str,
        billed_amount: Decimal,
        eligible_expense: Decimal,
        allowed_amount: Decimal,
        deductible_applied: Decimal,
        coinsurance: Decimal,
        payer_payment: Decimal,
        patient_responsibility_after_payment: Decimal,
        ledger: tuple[LedgerEntry, ...],
    ) -> EOB:
        return EOB(
            claim_id=claim_id,
            patient_id=patient_id,
            service_code=service_code,
            payer_role=payer_role,
            policy_id=policy_id,
            billed_amount=money(billed_amount),
            eligible_expense=money(eligible_expense),
            allowed_amount=money(allowed_amount),
            deductible_applied=money(deductible_applied),
            coinsurance=money(coinsurance),
            payer_payment=money(payer_payment),
            patient_responsibility_after_payment=money(
                patient_responsibility_after_payment
            ),
            ledger=ledger,
        )

    @staticmethod
    def to_json(eob: EOB) -> str:
        return json.dumps(eob.to_dict(), sort_keys=True)

    @staticmethod
    def breakdown_to_json(patients: dict[str, list[dict[str, Any]]]) -> str:
        """Return the requested itemized batch result with monetary values as strings."""
        return json.dumps({"currency": "INR", "patients": patients}, sort_keys=True)
