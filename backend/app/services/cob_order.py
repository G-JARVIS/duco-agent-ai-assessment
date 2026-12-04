"""Deterministic coordination-of-benefits order from simulated enrollments."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PlanEnrollment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    insurer_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    member_id: str = Field(min_length=4)
    relationship: str = Field(min_length=1)
    coverage_start_date: date | None = None
    parent_date_of_birth: date | None = None

    @field_validator("member_id")
    @classmethod
    def require_synthetic_member_id(cls, value: str) -> str:
        if not value.startswith("SIM-"):
            raise ValueError("Patient coverage fixtures require synthetic SIM- member IDs.")
        return value


class PatientCoverageRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: str = Field(min_length=1)
    member_id: str = Field(min_length=4)
    patient_name: str = Field(min_length=1)
    relationship: str = Field(min_length=1)
    dob: date
    plan_enrollments: list[PlanEnrollment] = Field(min_length=1)
    data_classification: Literal["simulated_assessment"] = "simulated_assessment"

    @field_validator("member_id")
    @classmethod
    def require_synthetic_member_id(cls, value: str) -> str:
        if not value.startswith("SIM-"):
            raise ValueError("Patient coverage fixtures require synthetic SIM- member IDs.")
        return value


class PatientCoverageRegistry:
    """Validated patient coverage records used only by the assessment simulator."""

    def __init__(self, config_path: Path) -> None:
        with config_path.open(encoding="utf-8") as config_file:
            config = json.load(config_file)
        entries = config.get("patients")
        if not isinstance(entries, list) or not entries:
            raise ValueError("Patient coverage config must contain a non-empty patients list.")
        patients = [PatientCoverageRecord.model_validate(item) for item in entries]
        self._patients = {patient.patient_id: patient for patient in patients}
        if len(self._patients) != len(patients):
            raise ValueError("Patient coverage identifiers must be unique.")

    def get(self, patient_id: str, member_id: str) -> PatientCoverageRecord | None:
        patient = self._patients.get(patient_id)
        if patient is None or patient.member_id != member_id:
            return None
        return patient

    def list(self) -> list[PatientCoverageRecord]:
        return list(self._patients.values())


class COBOrderDecision(BaseModel):
    determined: bool
    primary_insurer_id: str | None = None
    secondary_insurer_id: str | None = None
    strategy: Literal[
        "single_plan",
        "policyholder",
        "birthday_rule",
        "longer_coverage",
        "manual_override",
        "undetermined",
    ]
    rationale: str
    confidence: float = Field(ge=0, le=1)
    manual_override: bool = False
    warning: str | None = None


def determine_cob_order(
    patient: PatientCoverageRecord | None,
    *,
    member_id: str,
    requested_primary: str,
    requested_secondary: str | None,
    secondary_enabled: bool,
) -> COBOrderDecision:
    if patient is None:
        return COBOrderDecision(
            determined=False,
            strategy="undetermined",
            rationale=(
                "No simulated patient coverage record matches both patient_id and "
                f"member_id {member_id!r}; the payer order cannot be inferred."
            ),
            confidence=0,
        )
    if secondary_enabled and not requested_secondary:
        return COBOrderDecision(
            determined=False,
            strategy="undetermined",
            rationale="Secondary coverage is enabled but no secondary insurer was supplied.",
            confidence=0,
        )

    selected_ids = [requested_primary]
    if secondary_enabled and requested_secondary:
        selected_ids.append(requested_secondary)
    enrollments = {
        enrollment.insurer_id: enrollment
        for enrollment in patient.plan_enrollments
        if enrollment.member_id == member_id
    }
    if any(insurer_id not in enrollments for insurer_id in selected_ids):
        missing = [insurer_id for insurer_id in selected_ids if insurer_id not in enrollments]
        return COBOrderDecision(
            determined=False,
            strategy="undetermined",
            rationale=(
                "Coverage enrollment is missing for "
                f"{', '.join(missing)}; confirm the patient's plan relationships."
            ),
            confidence=0,
        )
    if len(selected_ids) == 1:
        enrollment = enrollments[selected_ids[0]]
        return COBOrderDecision(
            determined=True,
            primary_insurer_id=selected_ids[0],
            strategy="single_plan",
            rationale=(
                f"{enrollment.plan_id} is the only selected enrollment; no secondary "
                "payer order was requested."
            ),
            confidence=0.95,
        )

    first, second = (enrollments[insurer_id] for insurer_id in selected_ids)
    first_relationship = first.relationship.casefold()
    second_relationship = second.relationship.casefold()
    if first_relationship == "policyholder" and second_relationship != "policyholder":
        primary_id, secondary_id = first.insurer_id, second.insurer_id
        strategy: Literal["policyholder", "birthday_rule", "longer_coverage"] = "policyholder"
        rationale = (
            f"{first.plan_id} is primary because the patient is its policyholder; "
            f"the patient is covered as {second_relationship} under {second.plan_id}."
        )
        confidence = 0.99
    elif second_relationship == "policyholder" and first_relationship != "policyholder":
        primary_id, secondary_id = second.insurer_id, first.insurer_id
        strategy = "policyholder"
        rationale = (
            f"{second.plan_id} is primary because the patient is its policyholder; "
            f"the patient is covered as {first_relationship} under {first.plan_id}."
        )
        confidence = 0.99
    elif (
        first_relationship == "dependent"
        and second_relationship == "dependent"
    ):
        if first.parent_date_of_birth is None or second.parent_date_of_birth is None:
            return COBOrderDecision(
                determined=False,
                strategy="undetermined",
                rationale=(
                    "Both enrollments list the patient as a dependent, but one or both "
                    "parent birth dates are missing for the birthday rule."
                ),
                confidence=0,
            )
        first_birthday = (first.parent_date_of_birth.month, first.parent_date_of_birth.day)
        second_birthday = (second.parent_date_of_birth.month, second.parent_date_of_birth.day)
        if first_birthday != second_birthday:
            primary, secondary = (
                (first, second) if first_birthday < second_birthday else (second, first)
            )
            primary_id, secondary_id = primary.insurer_id, secondary.insurer_id
            strategy = "birthday_rule"
            rationale = (
                f"{primary.plan_id} is primary under the birthday rule because its "
                "covered parent has the earlier month/day of birth."
            )
            confidence = 0.95
        else:
            primary_id, secondary_id, rationale = _longer_coverage(first, second)
            if not primary_id or not secondary_id:
                return COBOrderDecision(
                    determined=False,
                    strategy="undetermined",
                    rationale=rationale,
                    confidence=0,
                )
            strategy = "longer_coverage"
            rationale = (
                "The covered parents share the same birthday; " + rationale
            )
            confidence = 0.85
    else:
        primary_id, secondary_id, rationale = _longer_coverage(first, second)
        if not primary_id or not secondary_id:
            return COBOrderDecision(
                determined=False,
                strategy="undetermined",
                rationale=rationale,
                confidence=0,
            )
        strategy = "longer_coverage"
        confidence = 0.85

    return COBOrderDecision(
        determined=True,
        primary_insurer_id=primary_id,
        secondary_insurer_id=secondary_id,
        strategy=strategy,
        rationale=rationale,
        confidence=confidence,
    )


def _longer_coverage(
    first: PlanEnrollment,
    second: PlanEnrollment,
) -> tuple[str | None, str | None, str]:
    if first.coverage_start_date is None or second.coverage_start_date is None:
        return "", "", (
            "Coverage start dates are missing, so the longer-coverage rule cannot "
            "determine the order."
        )
    if first.coverage_start_date == second.coverage_start_date:
        return "", "", (
            "Coverage durations are equal, so no primary payer can be selected "
            "without human review."
        )
    primary, secondary = (
        (first, second)
        if first.coverage_start_date < second.coverage_start_date
        else (second, first)
    )
    return (
        primary.insurer_id,
        secondary.insurer_id,
        f"{primary.plan_id} is primary because its coverage began earlier than "
        f"{secondary.plan_id}.",
    )
