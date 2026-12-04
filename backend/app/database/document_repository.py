"""Persistence for medical-document extraction results."""

from __future__ import annotations

import json

from app.database.connection import Database
from app.models.documents import DocumentExtractionResult


class DocumentRepository:
    """Stores structured extraction results without retaining uploaded documents."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def save(
        self,
        result: DocumentExtractionResult,
        content_type: str,
    ) -> None:
        with self._database.session() as connection:
            connection.execute(
                """
                INSERT INTO document_extractions (
                    extraction_id, file_name, content_type, document_type,
                    result_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    result.extraction_id,
                    result.file_name,
                    content_type,
                    result.document_type.value,
                    json.dumps(result.model_dump(mode="json")),
                    result.created_at.isoformat(),
                ),
            )

    def get(self, extraction_id: str) -> DocumentExtractionResult | None:
        with self._database.session() as connection:
            row = connection.execute(
                "SELECT result_json FROM document_extractions WHERE extraction_id = ?",
                (extraction_id,),
            ).fetchone()
        if row is None:
            return None
        return DocumentExtractionResult.model_validate_json(row["result_json"])

    def update(self, result: DocumentExtractionResult) -> None:
        with self._database.session() as connection:
            cursor = connection.execute(
                """
                UPDATE document_extractions
                SET document_type = ?, result_json = ?
                WHERE extraction_id = ?
                """,
                (
                    result.document_type.value,
                    json.dumps(result.model_dump(mode="json")),
                    result.extraction_id,
                ),
            )
            if cursor.rowcount != 1:
                raise LookupError("The document extraction to update does not exist.")
