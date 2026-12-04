"""SQLite persistence for annual, patient-specific COB accumulators."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from app.database.connection import Database


@dataclass(frozen=True)
class COBAccumulator:
    deductible_remaining: Decimal
    out_of_pocket_remaining: Decimal | None
    policy_limit_remaining: Decimal | None
    deductible_met: Decimal
    out_of_pocket_met: Decimal


class COBAccumulatorRepository:
    """Stores plan-year accumulators independently for each policy and patient."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def get(
        self, policy_id: str, patient_id: str, plan_year: int
    ) -> COBAccumulator | None:
        with self._database.session() as connection:
            row = connection.execute(
                """
                SELECT deductible_remaining, out_of_pocket_remaining,
                       policy_limit_remaining, deductible_met, out_of_pocket_met
                FROM cob_accumulators
                WHERE policy_id = ? AND patient_id = ? AND plan_year = ?
                """,
                (policy_id, patient_id, plan_year),
            ).fetchone()
        if row is None:
            return None
        return COBAccumulator(
            deductible_remaining=Decimal(row["deductible_remaining"]),
            out_of_pocket_remaining=(
                Decimal(row["out_of_pocket_remaining"])
                if row["out_of_pocket_remaining"] is not None
                else None
            ),
            policy_limit_remaining=(
                Decimal(row["policy_limit_remaining"])
                if row["policy_limit_remaining"] is not None
                else None
            ),
            deductible_met=Decimal(row["deductible_met"]),
            out_of_pocket_met=Decimal(row["out_of_pocket_met"]),
        )

    def save(
        self,
        *,
        policy_id: str,
        patient_id: str,
        plan_year: int,
        deductible_remaining: Decimal,
        out_of_pocket_remaining: Decimal | None,
        policy_limit_remaining: Decimal | None,
        deductible_applied: Decimal,
        out_of_pocket_applied: Decimal,
    ) -> None:
        with self._database.session() as connection:
            row = connection.execute(
                """
                SELECT deductible_met, out_of_pocket_met
                FROM cob_accumulators
                WHERE policy_id = ? AND patient_id = ? AND plan_year = ?
                """,
                (policy_id, patient_id, plan_year),
            ).fetchone()
            deductible_met = Decimal(deductible_applied)
            out_of_pocket_met = Decimal(out_of_pocket_applied)
            if row is not None:
                deductible_met += Decimal(row["deductible_met"])
                out_of_pocket_met += Decimal(row["out_of_pocket_met"])
            connection.execute(
                """
                INSERT INTO cob_accumulators (
                    policy_id, patient_id, plan_year, deductible_remaining,
                    out_of_pocket_remaining, policy_limit_remaining,
                    deductible_met, out_of_pocket_met, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(policy_id, patient_id, plan_year) DO UPDATE SET
                    deductible_remaining = excluded.deductible_remaining,
                    out_of_pocket_remaining = excluded.out_of_pocket_remaining,
                    policy_limit_remaining = excluded.policy_limit_remaining,
                    deductible_met = excluded.deductible_met,
                    out_of_pocket_met = excluded.out_of_pocket_met,
                    updated_at = excluded.updated_at
                """,
                (
                    policy_id,
                    patient_id,
                    plan_year,
                    str(deductible_remaining),
                    (
                        str(out_of_pocket_remaining)
                        if out_of_pocket_remaining is not None
                        else None
                    ),
                    (
                        str(policy_limit_remaining)
                        if policy_limit_remaining is not None
                        else None
                    ),
                    str(deductible_met),
                    str(out_of_pocket_met),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
