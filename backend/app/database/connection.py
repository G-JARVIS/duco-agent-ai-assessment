"""SQLite connection and schema management."""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from collections.abc import Iterator


class Database:
    """Creates short-lived SQLite connections and initializes the claim schema."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        if database_path != Path(":memory:"):
            database_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(self.database_path),
            timeout=10,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection, committing on success and always closing it."""

        with closing(self.connect()) as connection:
            with connection:
                yield connection

    def initialize(self) -> None:
        with self.session() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS claims (
                    claim_id TEXT PRIMARY KEY,
                    insurer_id TEXT NOT NULL,
                    claim_type TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    service_code TEXT NOT NULL,
                    primary_claim_id TEXT,
                    response_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_claims_primary_id "
                "ON claims(primary_claim_id)"
            )
            claim_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(claims)")
            }
            if "idempotency_key" not in claim_columns:
                connection.execute("ALTER TABLE claims ADD COLUMN idempotency_key TEXT")
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_claims_idempotency_key "
                "ON claims(idempotency_key) WHERE idempotency_key IS NOT NULL"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS document_extractions (
                    extraction_id TEXT PRIMARY KEY,
                    file_name TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    document_type TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_workflows (
                    workflow_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    current_agent TEXT,
                    state_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_workflow_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL REFERENCES agent_workflows(workflow_id),
                    agent TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_workflow_events_workflow "
                "ON agent_workflow_events(workflow_id, event_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_workflow_transitions (
                    transition_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL REFERENCES agent_workflows(workflow_id),
                    from_node TEXT,
                    to_node TEXT,
                    from_status TEXT,
                    to_status TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_workflow_transitions_workflow "
                "ON agent_workflow_transitions(workflow_id, transition_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_documents (
                    workflow_id TEXT NOT NULL REFERENCES agent_workflows(workflow_id),
                    document_type TEXT NOT NULL,
                    insurer_id TEXT NOT NULL,
                    letter_json TEXT NOT NULL,
                    pdf_bytes BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (workflow_id, document_type, insurer_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS cob_accumulators (
                    policy_id TEXT NOT NULL,
                    patient_id TEXT NOT NULL,
                    plan_year INTEGER NOT NULL,
                    deductible_remaining TEXT NOT NULL,
                    out_of_pocket_remaining TEXT,
                    policy_limit_remaining TEXT,
                    deductible_met TEXT NOT NULL,
                    out_of_pocket_met TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (policy_id, patient_id, plan_year)
                )
                """
            )
