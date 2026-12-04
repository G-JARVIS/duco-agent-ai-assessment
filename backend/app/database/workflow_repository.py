"""SQLite persistence for workflow checkpoints and execution events."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.database.connection import Database
from app.models.agent_workflow import (
    WorkflowEvent,
    WorkflowResponse,
    WorkflowStateTransition,
    WorkflowStatus,
    WorkflowSummary,
)


class WorkflowRepository:
    """Stores resumable graph state and its real execution trace."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def create(self, workflow_id: str, state: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._database.session() as connection:
            connection.execute(
                """
                INSERT INTO agent_workflows (
                    workflow_id, status, current_agent, state_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    workflow_id,
                    state["status"],
                    None,
                    json.dumps(state),
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO agent_workflow_transitions (
                    workflow_id, from_node, to_node, from_status,
                    to_status, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    workflow_id,
                    None,
                    state.get("current_node", "intake"),
                    None,
                    state["status"],
                    "workflow_created",
                    now,
                ),
            )

    def save_state(self, workflow_id: str, state: dict[str, Any]) -> None:
        with self._database.session() as connection:
            row = connection.execute(
                "SELECT state_json FROM agent_workflows WHERE workflow_id = ?",
                (workflow_id,),
            ).fetchone()
            previous = json.loads(row["state_json"]) if row else {}
            connection.execute(
                """
                UPDATE agent_workflows
                SET status = ?, current_agent = ?, state_json = ?, updated_at = ?
                WHERE workflow_id = ?
                """,
                (
                    state["status"],
                    state.get("current_agent"),
                    json.dumps(state),
                    datetime.now(timezone.utc).isoformat(),
                    workflow_id,
                ),
            )
            from_node = previous.get("current_node")
            to_node = state.get("current_node")
            from_status = previous.get("status")
            to_status = state["status"]
            if from_node != to_node or from_status != to_status:
                connection.execute(
                    """
                    INSERT INTO agent_workflow_transitions (
                        workflow_id, from_node, to_node, from_status,
                        to_status, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        workflow_id,
                        from_node,
                        to_node,
                        from_status,
                        to_status,
                        state.get("transition_reason", "checkpoint_updated"),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )

    def add_event(
        self,
        workflow_id: str,
        agent: str,
        decision: str,
        details: dict[str, Any],
    ) -> None:
        with self._database.session() as connection:
            connection.execute(
                """
                INSERT INTO agent_workflow_events (
                    workflow_id, agent, decision, details_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    workflow_id,
                    agent,
                    decision,
                    json.dumps(details, default=str),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def get(self, workflow_id: str) -> WorkflowResponse | None:
        with self._database.session() as connection:
            row = connection.execute(
                """
                SELECT workflow_id, status, current_agent, state_json, created_at, updated_at
                FROM agent_workflows WHERE workflow_id = ?
                """,
                (workflow_id,),
            ).fetchone()
            if row is None:
                return None
            events = connection.execute(
                """
                SELECT event_id, agent, decision, details_json, created_at
                FROM agent_workflow_events
                WHERE workflow_id = ? ORDER BY event_id
                """,
                (workflow_id,),
            ).fetchall()
        return WorkflowResponse(
            workflow_id=row["workflow_id"],
            status=WorkflowStatus(row["status"]),
            current_agent=row["current_agent"],
            state=json.loads(row["state_json"]),
            history=[
                WorkflowEvent(
                    event_id=event["event_id"],
                    agent=event["agent"],
                    decision=event["decision"],
                    details=json.loads(event["details_json"]),
                    created_at=event["created_at"],
                )
                for event in events
            ],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_state(self, workflow_id: str) -> dict[str, Any] | None:
        with self._database.session() as connection:
            row = connection.execute(
                "SELECT state_json FROM agent_workflows WHERE workflow_id = ?",
                (workflow_id,),
            ).fetchone()
        return json.loads(row["state_json"]) if row else None

    def list(self) -> list[WorkflowSummary]:
        with self._database.session() as connection:
            rows = connection.execute(
                """
                SELECT workflow_id, status, current_agent, created_at, updated_at
                FROM agent_workflows ORDER BY created_at DESC
                """
            ).fetchall()
        return [
            WorkflowSummary(
                workflow_id=row["workflow_id"],
                status=WorkflowStatus(row["status"]),
                current_agent=row["current_agent"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    def get_transitions(
        self,
        workflow_id: str,
    ) -> list[WorkflowStateTransition]:
        with self._database.session() as connection:
            rows = connection.execute(
                """
                SELECT transition_id, from_node, to_node, from_status,
                       to_status, reason, created_at
                FROM agent_workflow_transitions
                WHERE workflow_id = ? ORDER BY transition_id
                """,
                (workflow_id,),
            ).fetchall()
        return [
            WorkflowStateTransition(
                transition_id=row["transition_id"],
                from_node=row["from_node"],
                to_node=row["to_node"],
                from_status=row["from_status"],
                to_status=row["to_status"],
                reason=row["reason"],
                created_at=row["created_at"],
            )
            for row in rows
        ]
