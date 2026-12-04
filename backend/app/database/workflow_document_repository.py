"""Persistence for generated insurer letters and their PDFs."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.database.connection import Database


class WorkflowDocumentRepository:
    """Stores a structured letter and its generated PDF per workflow and insurer."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def save(
        self,
        workflow_id: str,
        document_type: str,
        insurer_id: str,
        letter: dict[str, Any],
        pdf_bytes: bytes,
    ) -> None:
        with self._database.session() as connection:
            connection.execute(
                """
                INSERT INTO workflow_documents (
                    workflow_id, document_type, insurer_id, letter_json,
                    pdf_bytes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(workflow_id, document_type, insurer_id) DO UPDATE SET
                    letter_json = excluded.letter_json,
                    pdf_bytes = excluded.pdf_bytes,
                    created_at = excluded.created_at
                """,
                (
                    workflow_id,
                    document_type,
                    insurer_id,
                    json.dumps(letter),
                    pdf_bytes,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def get(
        self,
        workflow_id: str,
        document_type: str,
        insurer_id: str,
    ) -> tuple[dict[str, Any], bytes] | None:
        with self._database.session() as connection:
            row = connection.execute(
                """
                SELECT letter_json, pdf_bytes
                FROM workflow_documents
                WHERE workflow_id = ? AND document_type = ? AND insurer_id = ?
                """,
                (workflow_id, document_type, insurer_id),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["letter_json"]), bytes(row["pdf_bytes"])
