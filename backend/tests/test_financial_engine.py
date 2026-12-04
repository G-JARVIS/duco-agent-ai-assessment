"""Focused tests for deterministic INR coordination-of-benefits calculations."""

import json
from decimal import Decimal

import pytest

from app.database.cob_accumulator_repository import COBAccumulatorRepository
from app.database.connection import Database
from app.services.cob_engine import COBEngine
from app.services.financial_engine import (
    Adjustment,
    Claim,
    PatientCoverage,
    PlanRules,
    money,
)


def plan(
    policy_id: str,
    *,
    deductible: str = "0.00",
    coinsurance: str = "0",
    limit: str | None = None,
    secondary_max: str | None = None,
    secondary_rate: str | None = None,
    covered: frozenset[str] | None = frozenset({"MRI", "CONSULTATION"}),
) -> PlanRules:
    return PlanRules(
        policy_id=policy_id,
        covered_service_codes=covered,
        deductible_remaining=Decimal(deductible),
        coinsurance_rate=Decimal(coinsurance),
        policy_limit_remaining=Decimal(limit) if limit is not None else None,
        secondary_max_payable=(
            Decimal(secondary_max) if secondary_max is not None else None
        ),
        secondary_payment_rate=(
            Decimal(secondary_rate) if secondary_rate is not None else None
        ),
    )


def claim(
    claim_id: str = "claim-1",
    patient_id: str = "Aarav",
    amount: str = "1000.00",
    service_code: str = "MRI",
    *,
    exclusions: tuple[Adjustment, ...] = (),
    adjustments: tuple[Adjustment, ...] = (),
) -> Claim:
    return Claim(
        claim_id=claim_id,
        patient_id=patient_id,
        service_code=service_code,
        billed_amount=Decimal(amount),
        exclusions=exclusions,
        adjustments=adjustments,
    )


def test_full_primary_coverage_pays_allowable_expense() -> None:
    engine = COBEngine({"Aarav": PatientCoverage(primary_policy=plan("aarav-primary"))})

    result = engine.process_claim(claim())

    assert result.primary_payment == Decimal("1000.00")
    assert result.secondary_payment == Decimal("0.00")
    assert result.final_out_of_pocket == Decimal("0.00")
    assert result.primary_eob is not None
    assert result.primary_eob.payer_role == "employee"


def test_partial_primary_coverage_matches_percentage_share() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("aarav-primary", coinsurance="0.20")
            )
        }
    )

    result = engine.process_claim(claim())

    assert result.primary_payment == Decimal("800.00")
    assert result.final_out_of_pocket == Decimal("200.00")


def test_unmet_deductible_reduces_accumulator_without_payer_payment() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("aarav-primary", deductible="1500.00")
            )
        }
    )

    result = engine.process_claim(claim())

    assert result.primary_payment == Decimal("0.00")
    assert result.final_out_of_pocket == Decimal("1000.00")
    assert engine.deductible_balance("aarav-primary") == Decimal("500.00")


def test_secondary_receives_primary_eob_and_applies_own_deductible_and_coinsurance() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("primary", deductible="1000.00"),
                secondary_policy=plan(
                    "spouse-secondary", deductible="100.00", coinsurance="0.50"
                ),
                secondary_enabled=True,
            )
        }
    )

    result = engine.process_claim(claim())

    assert result.primary_eob is not None
    assert result.secondary_eob is not None
    assert result.secondary_eob.payer_role == "spouse_dependent"
    assert result.primary_payment == Decimal("0.00")
    assert result.secondary_eob.deductible_applied == Decimal("100.00")
    assert result.secondary_eob.coinsurance == Decimal("450.00")
    assert result.secondary_payment == Decimal("450.00")
    assert result.final_out_of_pocket == Decimal("550.00")


def test_primary_policy_limit_caps_payment_and_is_accumulated() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("limited", limit="100.00")
            )
        }
    )

    first = engine.process_claim(claim("first"))
    second = engine.process_claim(claim("second"))

    assert first.primary_payment == Decimal("100.00")
    assert engine.policy_limit_balance("limited") == Decimal("0.00")
    assert second.primary_payment == Decimal("0.00")


def test_excluded_services_do_not_receive_primary_or_secondary_payment() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("primary", covered=frozenset({"CONSULTATION"})),
                secondary_policy=plan("secondary", covered=frozenset({"CONSULTATION"})),
                secondary_enabled=True,
            )
        }
    )

    result = engine.process_claim(claim(service_code="MRI"))

    assert result.eligible_expense == Decimal("1000.00")
    assert result.primary_payment == Decimal("0.00")
    assert result.secondary_payment == Decimal("0.00")
    assert result.final_out_of_pocket == Decimal("1000.00")


def test_duplicate_claim_id_is_not_paid_or_applied_twice() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("primary", deductible="100.00")
            )
        }
    )
    original = engine.process_claim(claim())
    balance_after_first = engine.deductible_balance("primary")

    duplicate = engine.process_claim(claim())

    assert original.primary_payment == Decimal("900.00")
    assert duplicate.status == "duplicate_claim"
    assert duplicate.primary_payment == Decimal("0.00")
    assert duplicate.secondary_payment == Decimal("0.00")
    assert engine.deductible_balance("primary") == balance_after_first


def test_missing_primary_or_configured_secondary_policy_requires_review() -> None:
    missing_primary = COBEngine({"Aarav": PatientCoverage(primary_policy=None)})
    missing_secondary = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("primary", coinsurance="0.20"),
                secondary_enabled=True,
            )
        }
    )

    primary_result = missing_primary.process_claim(claim("missing-primary"))
    secondary_result = missing_secondary.process_claim(claim("missing-secondary"))

    assert primary_result.status == "review_required"
    assert primary_result.primary_payment == Decimal("0.00")
    missing_primary.coverage_by_patient["Aarav"] = PatientCoverage(
        primary_policy=plan("reconfigured-primary")
    )
    retry = missing_primary.process_claim(claim("missing-primary"))
    assert retry.status == "processed"
    assert retry.primary_payment == Decimal("1000.00")
    assert secondary_result.status == "review_required"
    assert secondary_result.primary_payment == Decimal("800.00")
    assert secondary_result.secondary_payment == Decimal("0.00")


def test_secondary_payment_is_capped_by_remaining_allowable() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("primary", coinsurance="0.80"),
                secondary_policy=plan("secondary"),
                secondary_enabled=True,
            )
        }
    )

    result = engine.process_claim(claim())

    assert result.primary_payment == Decimal("200.00")
    assert result.secondary_payment == Decimal("800.00")
    assert result.primary_payment + result.secondary_payment <= result.eligible_expense
    assert result.final_out_of_pocket == Decimal("0.00")
    assert "cob_maximum" in [entry.stage for entry in result.ledger]


def test_secondary_cob_maximum_caps_payment() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("primary", coinsurance="0.80"),
                secondary_policy=plan("secondary", secondary_max="100.00"),
                secondary_enabled=True,
            )
        }
    )

    result = engine.process_claim(claim())

    assert result.primary_payment == Decimal("200.00")
    assert result.secondary_payment == Decimal("100.00")
    assert result.final_out_of_pocket == Decimal("700.00")
    assert result.primary_payment + result.secondary_payment <= result.eligible_expense


def test_exclusions_adjustments_and_patient_specific_accumulators_are_separate() -> None:
    engine = COBEngine(
        {
            "Priya": PatientCoverage(primary_policy=plan("priya-policy", deductible="500")),
            "Aarav": PatientCoverage(primary_policy=plan("aarav-policy", deductible="300")),
        }
    )
    priya_claim = claim(
        "priya-claim",
        "Priya",
        "500.00",
        exclusions=(Adjustment("NON_COVERED", Decimal("50.00")),),
        adjustments=(Adjustment("CONTRACTUAL", Decimal("25.00")),),
    )
    aarav_claim = claim("aarav-claim", "Aarav", "500.00")

    encoded = engine.process_batch_json([priya_claim, aarav_claim])
    output = json.loads(encoded)
    priya = output["patients"]["Priya"][0]
    aarav = output["patients"]["Aarav"][0]

    assert priya["eligible_expense"] == "425.00"
    assert priya["primary_payment"] == "0.00"
    assert priya["final_out_of_pocket"] == "475.00"
    assert aarav["primary_payment"] == "200.00"
    assert engine.deductible_balance("priya-policy") == Decimal("75.00")
    assert engine.deductible_balance("aarav-policy") == Decimal("0.00")
    assert len(priya["ledger"]) >= 5


def test_incomplete_plan_details_require_review() -> None:
    incomplete_plan = plan("incomplete", covered=None)
    engine = COBEngine(
        {"Aarav": PatientCoverage(primary_policy=incomplete_plan)}
    )

    result = engine.process_claim(claim())

    assert result.status == "review_required"
    assert result.primary_payment == Decimal("0.00")
    assert "covered_service_codes" in result.review_reasons[0]


def test_sample_core_calculation_and_inr_rounding() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan(
                    "aarav-primary", deductible="15000.00", coinsurance="0.10"
                )
            )
        }
    )

    result = engine.process_claim(claim(amount="450000.00"))

    assert result.primary_payment == Decimal("391500.00")
    assert result.final_out_of_pocket == Decimal("58500.00")
    assert money(Decimal("1.005")) == Decimal("1.01")


def test_aarav_primary_and_secondary_calculation_uses_primary_remainder() -> None:
    engine = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan(
                    "aarav-primary",
                    deductible="15000.00",
                    coinsurance="0.10",
                ),
                secondary_policy=plan("aarav-secondary", secondary_rate="0.80"),
                secondary_enabled=True,
            )
        }
    )

    result = engine.process_claim(claim(amount="450000.00"))

    assert result.primary_payment == Decimal("391500.00")
    assert result.primary_eob is not None
    assert result.primary_eob.patient_responsibility_after_payment == Decimal(
        "58500.00"
    )
    assert result.secondary_payment == Decimal("46800.00")
    assert result.secondary_payment <= result.primary_eob.patient_responsibility_after_payment
    assert result.final_out_of_pocket == Decimal("11700.00")


def test_deductible_accumulator_rolls_over_between_claims_and_is_patient_scoped(
    tmp_path,
) -> None:
    repository = COBAccumulatorRepository(Database(tmp_path / "cob.sqlite3"))
    coverage = {
        "Aarav": PatientCoverage(
            primary_policy=plan(
                "shared-policy", deductible="500.00", coinsurance="0.20"
            )
        ),
        "Priya": PatientCoverage(
            primary_policy=plan(
                "shared-policy", deductible="500.00", coinsurance="0.20"
            )
        ),
    }

    first = COBEngine(coverage, repository).process_claim(
        claim("aarav-first", "Aarav", "400.00"), plan_year=2026
    )
    second = COBEngine(coverage, repository).process_claim(
        claim("aarav-second", "Aarav", "500.00"), plan_year=2026
    )
    priya = COBEngine(coverage, repository).process_claim(
        claim("priya-first", "Priya", "400.00"), plan_year=2026
    )
    accumulator = repository.get("shared-policy", "Aarav", 2026)

    assert first.primary_payment == Decimal("0.00")
    assert second.primary_payment == Decimal("320.00")
    assert priya.primary_payment == Decimal("0.00")
    assert accumulator is not None
    assert accumulator.deductible_remaining == Decimal("0.00")
    assert accumulator.deductible_met == Decimal("500.00")
    assert accumulator.out_of_pocket_met == Decimal("580.00")


def test_secondary_payment_never_exceeds_primary_patient_responsibility() -> None:
    result = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("primary", coinsurance="0.20"),
                secondary_policy=plan("secondary", secondary_rate="1.00"),
                secondary_enabled=True,
            )
        }
    ).process_claim(claim(amount="1000.00"))

    assert result.primary_eob is not None
    assert result.primary_eob.patient_responsibility_after_payment == Decimal(
        "200.00"
    )
    assert result.secondary_payment == Decimal("200.00")


def test_secondary_policy_payment_limit_caps_the_secondary_payout() -> None:
    result = COBEngine(
        {
            "Aarav": PatientCoverage(
                primary_policy=plan("primary", coinsurance="0.20"),
                secondary_policy=plan(
                    "secondary", secondary_rate="1.00", limit="100.00"
                ),
                secondary_enabled=True,
            )
        }
    ).process_claim(claim(amount="1000.00"))

    assert result.secondary_payment == Decimal("100.00")
    assert result.primary_eob is not None
    assert result.secondary_payment <= result.primary_eob.patient_responsibility_after_payment


def test_float_money_inputs_are_rejected() -> None:
    with pytest.raises(TypeError, match="floats are not accepted"):
        Claim(
            claim_id="bad",
            patient_id="Aarav",
            service_code="MRI",
            billed_amount=1.005,  # type: ignore[arg-type]
        )
