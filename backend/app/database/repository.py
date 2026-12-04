"""SQLite repository for persisted claim adjudications and EOBs."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from app.database.connection import Database
from app.models.claims import ClaimAdjudicationResponse


@dataclass(frozen=True)
class StoredClaim:
    """A persisted claim with its ownership and primary-claim linkage."""

    response: ClaimAdjudicationResponse
    insurer_id: str
    claim_type: str
    member_id: str
    service_code: str
    primary_claim_id: str | None


class ClaimRepository:
    """Reads and writes claim records using parameterized SQLite queries."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def save(
        self,
        response: ClaimAdjudicationResponse,
        member_id: str,
        service_code: str,
        primary_claim_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> ClaimAdjudicationResponse:
        with self._database.session() as connection:
            connection.execute(
                """
                INSERT INTO claims (
                    claim_id, insurer_id, claim_type, member_id,
                    service_code, primary_claim_id, response_json, created_at,
                    idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (
                    response.claim_id,
                    response.insurer_id,
                    response.claim_type,
                    member_id,
                    service_code,
                    primary_claim_id,
                    json.dumps(response.model_dump(mode="json")),
                    response.processed_at.isoformat(),
                    idempotency_key,
                ),
            )
            if idempotency_key:
                row = connection.execute(
                    "SELECT response_json FROM claims WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if row is not None:
                    return ClaimAdjudicationResponse.model_validate_json(
                        row["response_json"]
                    )
        return response

    def get(self, claim_id: str) -> StoredClaim | None:
        with self._database.session() as connection:
            row = connection.execute(
                """
                SELECT insurer_id, claim_type, member_id, service_code,
                       primary_claim_id, response_json
                FROM claims WHERE claim_id = ?
                """,
                (claim_id,),
            ).fetchone()
        if row is None:
            return None
        return self._to_stored_claim(row)

    @staticmethod
    def _to_stored_claim(row: sqlite3.Row) -> StoredClaim:
        return StoredClaim(
            response=ClaimAdjudicationResponse.model_validate_json(row["response_json"]),
            insurer_id=row["insurer_id"],
            claim_type=row["claim_type"],
            member_id=row["member_id"],
            service_code=row["service_code"],
            primary_claim_id=row["primary_claim_id"],
        )
