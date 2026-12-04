"""End-to-end tests for the persisted LangGraph claims workflow."""

from collections.abc import Iterator
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from pathlib import Path

import fitz
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.models.documents import (
    CodeOrigin,
    DocumentExtractionResult,
    DocumentType,
    ExtractedService,
    HumanReviewStatus,
    ValidationStatus,
)
from app.services.mock_insurer_tools import InsurerToolError


BACKEND_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    policy_path = BACKEND_ROOT / "app" / "mock_insurers" / "policies.json"
    policies = json.loads(policy_path.read_text(encoding="utf-8"))
    for insurer in policies["insurers"]:
        insurer["benefits"]["currency"] = "INR"
    test_policy_path = tmp_path / "inr-test-policies.json"
    test_policy_path.write_text(json.dumps(policies), encoding="utf-8")
    settings = Settings(
        database_path=tmp_path / "workflow.sqlite3",
        insurer_config_path=test_policy_path,
        cors_origins=(),
        log_level="WARNING",
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def _save_extraction(
    client: TestClient,
    *,
    valid: bool = True,
) -> str:
    extraction_id = "extraction-001"
    result = DocumentExtractionResult(
        extraction_id=extraction_id,
        file_name="synthetic-invoice.pdf",
        document_type=DocumentType.PT_INVOICE,
        patient_name="Synthetic Patient",
        clinic_name="Synthetic Clinic" if valid else None,
        document_date=date(2026, 12, 1),
        service_dates=[date(2026, 12, 1)],
        services=[
            ExtractedService(
                description="Consultation",
                service_date=date(2026, 12, 1),
                amount=Decimal("1000.00"),
            )
        ],
        total_amount=Decimal("1000.00"),
        extraction_confidence=1 if valid else 0.6,
        validation_status=(
            ValidationStatus.VALID if valid else ValidationStatus.REVIEW_REQUIRED
        ),
        missing_fields=[] if valid else ["clinic_name"],
        validation_issues=[],
        created_at=datetime.now(timezone.utc),
    )
    client.app.state.document_repository.save(result, "application/pdf")
    return extraction_id


def _save_aarav_documents(client: TestClient) -> tuple[str, str]:
    mri_id = "aarav-mri"
    estimate_id = "aarav-estimate"
    client.app.state.document_repository.save(
        DocumentExtractionResult(
            extraction_id=mri_id,
            file_name="aarav_mri_report.pdf",
            document_type=DocumentType.MRI_REPORT,
            patient_name="Aarav Sen",
            report_date=date(2026, 11, 18),
            radiologist="Dr. Sample Radiologist",
            diagnosis="Complete ACL tear with medial meniscus tear.",
            medical_findings=[
                "Complete ACL tear.",
                "Medial meniscus tear.",
            ],
            extraction_confidence=1,
            validation_status=ValidationStatus.VALID,
            created_at=datetime.now(timezone.utc),
        ),
        "application/pdf",
    )
    client.app.state.document_repository.save(
        DocumentExtractionResult(
            extraction_id=estimate_id,
            file_name="surgeon_estimate.jpg",
            document_type=DocumentType.SURGICAL_ESTIMATE,
            patient_name="Aarav Sen",
            document_date=date(2026, 11, 20),
            services=[
                ExtractedService(
                    description="ACL reconstruction",
                    amount=Decimal("350000"),
                    cpt_code="29888",
                    cpt_code_origin=CodeOrigin.EXPLICIT,
                ),
                ExtractedService(
                    description="Meniscectomy",
                    amount=Decimal("100000"),
                    cpt_code="29881",
                    cpt_code_origin=CodeOrigin.EXPLICIT,
                ),
            ],
            total_amount=Decimal("450000"),
            extraction_confidence=1,
            validation_status=ValidationStatus.VALID,
            created_at=datetime.now(timezone.utc),
        ),
        "image/jpeg",
    )
    return mri_id, estimate_id


def _save_priya_invoice(client: TestClient) -> str:
    extraction_id = "priya-pt-invoice"
    service_dates = [
        date(2026, 10, 1),
        date(2026, 10, 3),
        date(2026, 10, 8),
        date(2026, 10, 10),
    ]
    client.app.state.document_repository.save(
        DocumentExtractionResult(
            extraction_id=extraction_id,
            file_name="priya_pt_invoice.png",
            document_type=DocumentType.PT_INVOICE,
            patient_name="Priya Sen",
            clinic_name="Northstar Physiotherapy Clinic",
            service_dates=service_dates,
            services=[
                ExtractedService(
                    description=description,
                    service_date=service_date,
                    amount=Decimal(amount),
                )
                for description, service_date, amount in zip(
                    (
                        "Initial physiotherapy evaluation",
                        "Therapeutic exercise session",
                        "Gait and mobility training",
                        "Supervised rehabilitation session",
                    ),
                    service_dates,
                    ("5000", "5000", "10000", "10000"),
                )
            ],
            document_notes=["Continue home exercises; mobility improving."],
            total_amount=Decimal("30000"),
            extraction_confidence=1,
            validation_status=ValidationStatus.VALID,
            created_at=datetime.now(timezone.utc),
        ),
        "image/png",
    )
    return extraction_id


def _start_payload(extraction_id: str) -> dict[str, object]:
    return {
        "extraction_id": extraction_id,
        "patient_id": "SIM-PATIENT-001",
        "member_id": "SIM-MEMBER-001",
        "primary_insurer_id": "insurer1",
        "secondary_insurer_id": "insurer2",
        "secondary_enabled": True,
        "service_code": "CONSULTATION",
    }


def test_successful_workflow_pauses_for_both_human_approvals(
    client: TestClient,
) -> None:
    extraction_id = _save_extraction(client)

    started = client.post("/api/v1/agent-workflows", json=_start_payload(extraction_id))

    assert started.status_code == 202
    checkpoint = started.json()
    workflow_id = checkpoint["workflow_id"]
    assert checkpoint["status"] == "AWAITING_CLAIM_APPROVAL"
    assert checkpoint["state"]["financial_result"]["primary_payment"] == "400.00"
    assert not any(
        event["decision"] == "tool_call"
        and "primary-claims" in event["details"]["tool"]
        for event in checkpoint["history"]
    )

    claim_approval = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    assert claim_approval.status_code == 200
    assert claim_approval.json()["status"] == "AWAITING_DOCUMENT_APPROVAL"

    final_approval = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "document_generation", "approved": True},
    )
    assert final_approval.status_code == 200
    completed = final_approval.json()
    assert completed["status"] == "COMPLETED"
    assert completed["state"]["generated_document"]["audit"]["status"] == "passed"
    assert set(completed["state"]["stage_statuses"].values()) == {"completed"}
    assert {
        event["decision"]
        for event in completed["history"]
        if event["agent"] == "Human Reviewer"
    } == {"approval_granted"}

    agents = {event["agent"] for event in completed["history"]}
    assert agents == {
        "Intake Agent",
        "Extraction Agent",
        "Validation Agent",
        "COB Order Agent",
        "Policy Agent",
        "COB Agent",
        "Claims Agent",
        "Audit and Output Agent",
        "Human Reviewer",
    }
    tool_calls = [
        event for event in completed["history"] if event["decision"] == "tool_call"
    ]
    assert any("/eligibility" in event["details"]["tool"] for event in tool_calls)
    assert any("/benefits" in event["details"]["tool"] for event in tool_calls)
    assert any("/primary-claims" in event["details"]["tool"] for event in tool_calls)
    assert any("/secondary-claims" in event["details"]["tool"] for event in tool_calls)
    retrieved = client.get(f"/api/v1/agent-workflows/{workflow_id}")
    assert retrieved.json()["status"] == "COMPLETED"


def test_manual_cob_override_is_applied_and_warned(client: TestClient) -> None:
    mri_id, estimate_id = _save_aarav_documents(client)
    started = client.post(
        "/api/v1/agent-workflows",
        json={
            "extraction_id": estimate_id,
            "supporting_extraction_ids": [mri_id],
            "workflow_type": "pre_authorization",
            "patient_id": "SIM-AARAV",
            "member_id": "SIM-AARAV-MEMBER",
            "primary_insurer_id": "insurer1",
            "secondary_insurer_id": "insurer2",
            "secondary_enabled": True,
            "manual_cob_override": True,
            "service_code": "SURGERY",
        },
    )

    assert started.status_code == 202
    state = started.json()["state"]
    assert state["cob_order"]["manual_override"] is True
    assert state["cob_order"]["strategy"] == "manual_override"
    assert state["cob_order"]["primary_insurer_id"] == "insurer1"
    assert state["cob_order"]["secondary_insurer_id"] == "insurer2"
    assert "would otherwise be" in state["cob_order"]["rationale"]
    assert "manual payer-order override" in state["cob_order"]["warning"]


def test_incomplete_extraction_routes_to_human_review(client: TestClient) -> None:
    extraction_id = _save_extraction(client, valid=False)

    response = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )

    assert response.status_code == 202
    workflow = response.json()
    assert workflow["status"] == "NEEDS_HUMAN_REVIEW"
    assert "clinic_name" in workflow["history"][-1]["details"]["issues"]
    assert not any(event["agent"] == "Policy Agent" for event in workflow["history"])


def test_document_corrections_resume_same_workflow_at_validation(
    client: TestClient,
) -> None:
    extraction_id = _save_extraction(client, valid=False)
    started = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )
    workflow_id = started.json()["workflow_id"]

    resumed = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/review",
        json={
            "decision": "approve",
            "clinic_name": "Northstar Clinic",
            "service_dates": ["2026-12-02"],
            "total_amount": "2500.00",
            "services": [
                {
                    "description": "Consultation",
                    "service_date": "2026-12-02",
                    "amount": "2500.00",
                }
            ],
        },
    )

    assert resumed.status_code == 200
    checkpoint = resumed.json()
    assert checkpoint["workflow_id"] == workflow_id
    assert checkpoint["status"] == "AWAITING_CLAIM_APPROVAL"
    assert checkpoint["state"]["document"]["clinic_name"] == "Northstar Clinic"
    assert checkpoint["state"]["document"]["human_review_status"] == "approved"
    assert checkpoint["state"]["normalized_claim"]["billed_amount"] == "2500.00"
    assert checkpoint["state"]["normalized_claim"]["service_date"] == "2026-12-02"
    assert checkpoint["state"]["financial_result"]["billed_amount"] == "2500.00"
    assert checkpoint["state"]["stage_statuses"]["validation"] == "completed"
    assert checkpoint["history"][-1]["agent"] == "COB Agent"
    assert any(
        event["decision"] == "document_corrections_approved"
        and event["details"]["resumed_at"] == "Validation Agent"
        for event in checkpoint["history"]
    )
    persisted = client.app.state.document_repository.get(extraction_id)
    assert persisted is not None
    assert persisted.clinic_name == "Northstar Clinic"
    assert persisted.services[0].amount == Decimal("2500.00")
    claim_approval = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    primary = claim_approval.json()["state"]["claim_results"]["primary"]
    assert primary["billed_amount"] == "2500.00"


def test_document_review_rejection_sets_terminal_rejected_status(
    client: TestClient,
) -> None:
    extraction_id = _save_extraction(client, valid=False)
    started = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )

    rejected = client.post(
        f"/api/v1/agent-workflows/{started.json()['workflow_id']}/review",
        json={"decision": "reject"},
    )

    assert rejected.status_code == 200
    checkpoint = rejected.json()
    assert checkpoint["status"] == "REJECTED"
    assert checkpoint["state"]["stage_statuses"]["validation"] == "rejected"
    assert checkpoint["history"][-1]["decision"] == "document_review_rejected"
    stored = client.app.state.document_repository.get(extraction_id)
    assert stored is not None
    assert stored.human_review_status == HumanReviewStatus.REJECTED
    assert not any(event["agent"] == "Policy Agent" for event in checkpoint["history"])


def test_natural_language_intake_is_persisted_and_processed(client: TestClient) -> None:
    extraction_id = _save_extraction(client)
    query = (
        "Please extract invoice services and total, summarize only stated MRI findings, "
        "and list explicit CPT codes."
    )
    payload = _start_payload(extraction_id)
    payload.update(
        {"user_query_file_name": "user_query.txt", "user_query": query}
    )

    response = client.post("/api/v1/agent-workflows", json=payload)

    checkpoint = response.json()
    intake = next(
        event for event in checkpoint["history"]
        if event["agent"] == "Intake Agent"
    )
    assert intake["details"]["user_query_file_name"] == "user_query.txt"
    assert intake["details"]["user_query"] == query
    assert intake["details"]["requested_tasks"] == [
        "extract_invoice_services_and_total",
        "summarize_only_stated_mri_findings",
        "list_explicit_cpt_codes_and_amounts",
    ]
    assert checkpoint["state"]["request"]["user_query"] == query


def test_incomplete_document_cannot_be_approved(client: TestClient) -> None:
    extraction_id = _save_extraction(client, valid=False)
    started = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )
    workflow_id = started.json()["workflow_id"]

    reviewed = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/review",
        json={"decision": "approve"},
    )

    assert reviewed.status_code == 200
    checkpoint = reviewed.json()
    assert checkpoint["status"] == "NEEDS_HUMAN_REVIEW"
    assert checkpoint["state"]["document"]["human_review_status"] == "pending"
    assert checkpoint["history"][-1]["decision"] == "document_approval_blocked"
    assert not any(event["agent"] == "Policy Agent" for event in checkpoint["history"])


def test_recoverable_policy_api_errors_stop_after_bounded_retries(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extraction_id = _save_extraction(client)
    workflow = client.app.state.agentic_workflow
    available_eligibility = workflow.tools.eligibility
    attempts = 0

    async def unavailable(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        raise InsurerToolError("temporary insurer outage", recoverable=True, status_code=503)

    monkeypatch.setattr(workflow.tools, "eligibility", unavailable)

    response = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )

    assert response.status_code == 202
    checkpoint = response.json()
    assert checkpoint["status"] == "API_FAILURE"
    assert attempts == 3
    retry_events = [
        event for event in checkpoint["history"]
        if event["decision"] == "policy_api_retry"
    ]
    assert [event["details"]["attempt"] for event in retry_events] == [1, 2]

    monkeypatch.setattr(workflow.tools, "eligibility", available_eligibility)
    retried = client.post(f"/api/v1/agent-workflows/{checkpoint['workflow_id']}/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "AWAITING_CLAIM_APPROVAL"
    assert any(
        event["decision"] == "stage_retry_requested"
        and event["details"]["resumed_at"] == "policy"
        for event in retried.json()["history"]
    )


def test_retry_after_eob_failure_reuses_the_primary_claim(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extraction_id = _save_extraction(client)
    started = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )
    workflow_id = started.json()["workflow_id"]
    workflow = client.app.state.agentic_workflow
    get_eob = workflow.tools.get_eob
    attempts = 0

    async def unavailable(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        raise InsurerToolError("temporary EOB outage", recoverable=True, status_code=503)

    monkeypatch.setattr(workflow.tools, "get_eob", unavailable)
    failed = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    assert failed.json()["status"] == "API_FAILURE"
    assert attempts == 3
    assert len(
        [
            event for event in failed.json()["history"]
            if event["decision"] == "claim_api_attempt_failed"
            and event["details"]["claim_role"] == "eob"
        ]
    ) == 3
    first_primary = next(
        event for event in failed.json()["history"]
        if event["decision"] == "tool_call"
        and "/primary-claims" in event["details"]["tool"]
    )

    monkeypatch.setattr(workflow.tools, "get_eob", get_eob)
    retried = client.post(f"/api/v1/agent-workflows/{workflow_id}/retry")

    assert retried.status_code == 200
    assert retried.json()["status"] == "AWAITING_DOCUMENT_APPROVAL"
    primary_calls = [
        event for event in retried.json()["history"]
        if event["decision"] == "tool_call"
        and "/primary-claims" in event["details"]["tool"]
    ]
    assert len(primary_calls) == 2
    assert primary_calls[0]["details"]["response"]["claim_id"] == primary_calls[1]["details"]["response"]["claim_id"]
    database = client.app.state.workflow_repository._database
    with database.session() as connection:
        primary_count = connection.execute(
            "SELECT COUNT(*) FROM claims WHERE claim_type = 'primary'"
        ).fetchone()[0]
    assert primary_count == 1


@pytest.mark.parametrize("claim_role", ["primary", "secondary"])
def test_claim_submission_retries_with_stable_idempotency_key(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    claim_role: str,
) -> None:
    extraction_id = _save_extraction(client)
    started = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )
    workflow_id = started.json()["workflow_id"]
    workflow = client.app.state.agentic_workflow
    tool_name = "submit_primary" if claim_role == "primary" else "submit_secondary"
    original = getattr(workflow.tools, tool_name)
    attempts = 0
    idempotency_keys: list[str] = []

    async def fail_twice(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        request = args[2]
        idempotency_keys.append(request.idempotency_key)
        if attempts < 3:
            raise InsurerToolError(
                f"temporary {claim_role} outage",
                recoverable=True,
                status_code=503,
            )
        return await original(*args, **kwargs)

    monkeypatch.setattr(workflow.tools, tool_name, fail_twice)
    submitted = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    assert submitted.json()["status"] == "AWAITING_DOCUMENT_APPROVAL"
    assert attempts == 3
    assert len(set(idempotency_keys)) == 1
    role_attempts = [
        event["details"]["attempt"]
        for event in submitted.json()["history"]
        if event["decision"] == "claim_api_attempt_started"
        and event["details"]["claim_role"] == claim_role
    ]
    assert role_attempts == [1, 2, 3]


def test_audit_blocks_output_when_secondary_eob_disagrees_with_cob(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extraction_id = _save_extraction(client)
    started = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )
    workflow_id = started.json()["workflow_id"]
    workflow = client.app.state.agentic_workflow
    submit_secondary = workflow.tools.submit_secondary

    async def inconsistent_secondary(*args, **kwargs):
        response = await submit_secondary(*args, **kwargs)
        return {**response, "payer_paid": "0.00"}

    monkeypatch.setattr(workflow.tools, "submit_secondary", inconsistent_secondary)
    completed_claims = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )

    checkpoint = completed_claims.json()
    assert checkpoint["status"] == "NEEDS_HUMAN_REVIEW"
    assert "generated_document" not in checkpoint["state"]
    audit = next(
        event for event in checkpoint["history"]
        if event["decision"] == "audit_failed"
    )
    assert "Secondary insurer payment does not match the COB calculation." in audit["details"]["issues"]
    assert len(
        [
            event for event in checkpoint["history"]
            if event["decision"] == "correction_started"
        ]
    ) == 2
    assert checkpoint["history"][-1]["decision"] == "reconciliation_review_required"
    assert checkpoint["history"][-1]["details"]["reconciliation_report"]["discrepancies"]


def test_eob_mismatch_triggers_correction_and_reconciles_400_600_0_case(
    client: TestClient,
) -> None:
    extraction_id = _save_extraction(client)
    started = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )
    workflow_id = started.json()["workflow_id"]
    repository = client.app.state.workflow_repository
    state = repository.get_state(workflow_id)
    assert state is not None
    financial_result = state["financial_result"]
    financial_result["primary_payment"] = "400.00"
    financial_result["secondary_payment"] = "600.00"
    financial_result["final_out_of_pocket"] = "0.00"
    for entry in financial_result["ledger"]:
        if entry["stage"] == "secondary_payment":
            entry["amount"] = "600.00"
            entry["balance_after"] = "0.00"
    repository.save_state(workflow_id, state)

    submitted = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )

    checkpoint = submitted.json()
    assert checkpoint["status"] == "AWAITING_DOCUMENT_APPROVAL"
    corrections = [
        event for event in checkpoint["history"]
        if event["decision"] == "correction_completed"
    ]
    assert len(corrections) == 1
    assert corrections[0]["details"]["before"] == {
        "primary_payment": "400.00",
        "secondary_payment": "600.00",
        "patient_responsibility": "0.00",
    }
    assert corrections[0]["details"]["after"] == {
        "primary_payment": "400.00",
        "secondary_payment": "480.00",
        "patient_responsibility": "120.00",
    }
    failed_audit = next(
        event for event in checkpoint["history"]
        if event["decision"] == "audit_failed"
    )
    assert failed_audit["details"]["reconciliation_report"]["passed"] is False
    assert checkpoint["state"]["financial_result"]["secondary_payment"] == "480.00"

    completed = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "document_generation", "approved": True},
    )
    assert completed.json()["state"]["generated_document"]["audit"]["status"] == "passed"


def test_plan_rules_use_inr_benefit_limits_and_reject_other_currencies(
    client: TestClient,
) -> None:
    workflow = client.app.state.agentic_workflow
    rules = workflow._to_plan_rules(
        {
            "plan_id": "sim-plan",
            "currency": "INR",
            "covered_service_codes": ["CONSULTATION"],
            "deductible_remaining": "100.00",
            "coinsurance_rate": "0.10",
            "policy_limit_remaining": "500.00",
            "out_of_pocket_remaining": "250.00",
            "secondary_payment_rate": "0.80",
            "secondary_max_payable": None,
        }
    )

    assert rules.policy_limit_remaining == Decimal("500.00")
    assert rules.out_of_pocket_remaining == Decimal("250.00")
    with pytest.raises(ValueError, match="currency must be INR"):
        workflow._to_plan_rules(
            {
                "plan_id": "usd-plan",
                "currency": "USD",
                "covered_service_codes": [],
                "deductible_remaining": "0.00",
                "coinsurance_rate": "0",
                "out_of_pocket_remaining": "0.00",
                "secondary_payment_rate": "0",
            }
        )


def test_missing_insurer_policy_routes_to_policy_data_missing(
    client: TestClient,
) -> None:
    extraction_id = _save_extraction(client)
    payload = _start_payload(extraction_id)
    payload["primary_insurer_id"] = "not-configured"

    response = client.post("/api/v1/agent-workflows", json=payload)

    assert response.status_code == 202
    checkpoint = response.json()
    assert checkpoint["status"] == "POLICY_DATA_MISSING"
    assert checkpoint["history"][-1]["decision"] == "policy_api_failed"


def test_default_assessment_policies_run_in_inr(tmp_path: Path) -> None:
    settings = Settings(
        database_path=tmp_path / "assessment-inr.sqlite3",
        insurer_config_path=BACKEND_ROOT / "app" / "mock_insurers" / "policies.json",
        cors_origins=(),
        log_level="WARNING",
    )
    with TestClient(create_app(settings)) as assessment_client:
        extraction_id = _save_extraction(assessment_client)
        response = assessment_client.post(
            "/api/v1/agent-workflows",
            json=_start_payload(extraction_id),
        )

    checkpoint = response.json()
    assert checkpoint["status"] == "AWAITING_CLAIM_APPROVAL"
    assert checkpoint["state"]["financial_result"]["currency"] == "INR"
    assert checkpoint["state"]["stage_statuses"]["policy"] == "completed"


def test_usd_policy_fails_inr_workflow_without_conversion(tmp_path: Path) -> None:
    policies = json.loads(
        (BACKEND_ROOT / "app" / "mock_insurers" / "policies.json").read_text(
            encoding="utf-8"
        )
    )
    for insurer in policies["insurers"]:
        insurer["benefits"]["currency"] = "USD"
    test_policy_path = tmp_path / "usd-policies.json"
    test_policy_path.write_text(json.dumps(policies), encoding="utf-8")
    settings = Settings(
        database_path=tmp_path / "usd-policies.sqlite3",
        insurer_config_path=test_policy_path,
        cors_origins=(),
        log_level="WARNING",
    )
    with TestClient(create_app(settings)) as usd_client:
        extraction_id = _save_extraction(usd_client)
        response = usd_client.post(
            "/api/v1/agent-workflows",
            json=_start_payload(extraction_id),
        )

    checkpoint = response.json()
    assert checkpoint["status"] == "POLICY_DATA_MISSING"
    assert checkpoint["history"][-1]["decision"] == "policy_currency_mismatch"
    assert checkpoint["history"][-1]["details"]["configured_currencies"] == ["USD"]
    assert not any(event["agent"] == "COB Agent" for event in checkpoint["history"])


def test_human_rejection_prevents_claim_submission(client: TestClient) -> None:
    extraction_id = _save_extraction(client)
    started = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )
    workflow_id = started.json()["workflow_id"]

    rejected = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": False},
    )

    assert rejected.status_code == 200
    assert rejected.json()["status"] == "REJECTED"
    assert rejected.json()["state"]["stage_statuses"]["claims"] == "rejected"
    assert rejected.json()["history"][-1]["decision"] == "approval_rejected"
    assert not any(
        event["decision"] == "tool_call"
        and "primary-claims" in event["details"]["tool"]
        for event in rejected.json()["history"]
    )


def test_aarav_pre_authorization_uses_linked_mri_and_estimate_only(
    client: TestClient,
) -> None:
    mri_id, estimate_id = _save_aarav_documents(client)
    payload = {
        "extraction_id": estimate_id,
        "supporting_extraction_ids": [mri_id],
        "workflow_type": "pre_authorization",
        "patient_id": "SIM-AARAV",
        "member_id": "SIM-AARAV-MEMBER",
        "primary_insurer_id": "insurer1",
        "service_code": "SURGERY",
        "secondary_enabled": False,
    }

    started = client.post("/api/v1/agent-workflows", json=payload)

    assert started.status_code == 202
    checkpoint = started.json()
    workflow_id = checkpoint["workflow_id"]
    assert checkpoint["status"] == "AWAITING_CLAIM_APPROVAL"
    assert checkpoint["state"]["normalized_claim"]["billed_amount"] == "450000"
    assert checkpoint["state"]["normalized_claim"]["service_date"] is None
    assert checkpoint["state"]["document"]["file_name"] == "surgeon_estimate.jpg"
    assert [item["file_name"] for item in checkpoint["state"]["supporting_documents"]] == [
        "aarav_mri_report.pdf"
    ]
    assert checkpoint["state"]["stage_statuses"]["cob"] == "not_applicable"
    assert not checkpoint["state"].get("financial_result")
    assert not any(
        event["decision"] == "tool_call"
        and "/primary-claims" in event["details"]["tool"]
        for event in checkpoint["history"]
    )

    submitted = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    assert submitted.json()["status"] == "AWAITING_DOCUMENT_APPROVAL"
    authorization = submitted.json()["state"]["pre_authorization_result"]
    assert authorization["status"] == "approved"
    assert authorization["simulated"] is True
    assert authorization["currency"] == "INR"
    assert authorization["requested_amount"] == "450000"
    assert authorization["procedure_codes"] == ["29888", "29881"]
    assert any(
        event["decision"] == "tool_call"
        and "/preauthorizations" in event["details"]["tool"]
        for event in submitted.json()["history"]
    )

    completed = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "document_generation", "approved": True},
    )
    assert completed.json()["status"] == "COMPLETED"
    assert completed.json()["state"]["reconciliation_report"]["passed"] is True
    assert completed.json()["state"]["generated_document"]["financial_breakdown"] is not None

    audio = client.get(f"/api/v1/workflows/{workflow_id}/audio-script")
    assert audio.status_code == 200
    audio_data = audio.json()
    assert audio_data["audit_status"] == "passed"
    assert audio_data["financial_result"] == completed.json()["state"]["financial_result"]
    assert "four lakh fifty thousand rupees" in audio_data["script"]
    assert "Plan A pays first because it is the only plan in this workflow" in audio_data["script"]
    assert "wait for the real insurer's approval" in audio_data["script"]
    assert not any(character.isdigit() for character in audio_data["script"])
    generated = completed.json()["state"]["generated_document"]
    assert generated["pre_authorization"]["request_id"] == authorization["request_id"]
    assert generated["audit"]["status"] == "passed"


def test_patient_mismatch_cannot_combine_two_journeys(client: TestClient) -> None:
    mri_id, estimate_id = _save_aarav_documents(client)
    unrelated_id = "priya-unrelated-mri"
    client.app.state.document_repository.save(
        DocumentExtractionResult(
            extraction_id=unrelated_id,
            file_name="priya_mri_report.pdf",
            document_type=DocumentType.MRI_REPORT,
            patient_name="Priya Sen",
            report_date=date(2026, 11, 18),
            diagnosis="Finding stated in report.",
            medical_findings=["Finding stated in report."],
            extraction_confidence=1,
            validation_status=ValidationStatus.VALID,
            created_at=datetime.now(timezone.utc),
        ),
        "application/pdf",
    )

    response = client.post(
        "/api/v1/agent-workflows",
        json={
            "extraction_id": estimate_id,
            "supporting_extraction_ids": [unrelated_id],
            "workflow_type": "pre_authorization",
            "patient_id": "SIM-AARAV",
            "member_id": "SIM-AARAV-MEMBER",
            "primary_insurer_id": "insurer1",
            "service_code": "SURGERY",
            "secondary_enabled": False,
        },
    )

    checkpoint = response.json()
    assert checkpoint["status"] == "NEEDS_HUMAN_REVIEW"
    assert checkpoint["history"][-1]["decision"] == "document_patient_mismatch"
    assert not any(event["agent"] == "Policy Agent" for event in checkpoint["history"])
    assert mri_id != unrelated_id


def test_patient_id_and_member_id_must_match_document_identity(
    client: TestClient,
) -> None:
    extraction_id = _save_priya_invoice(client)
    payload = {
        "extraction_id": extraction_id,
        "patient_id": "SIM-AARAV",
        "member_id": "SIM-AARAV-MEMBER",
        "primary_insurer_id": "insurer1",
        "service_code": "PHYSIOTHERAPY",
    }

    response = client.post("/api/v1/agent-workflows", json=payload)

    checkpoint = response.json()
    assert response.status_code == 202
    assert checkpoint["status"] == "NEEDS_HUMAN_REVIEW"
    assert checkpoint["history"][-1]["decision"] == "patient_identity_mismatch"
    assert not any(event["agent"] == "Policy Agent" for event in checkpoint["history"])


def test_patient_and_member_ids_are_not_interchangeable(
    client: TestClient,
) -> None:
    extraction_id = _save_priya_invoice(client)
    payload = {
        "extraction_id": extraction_id,
        "patient_id": "SIM-PRIYA",
        "member_id": "SIM-AARAV-MEMBER",
        "primary_insurer_id": "insurer1",
        "service_code": "PHYSIOTHERAPY",
    }

    response = client.post("/api/v1/agent-workflows", json=payload)

    checkpoint = response.json()
    assert response.status_code == 202
    assert checkpoint["status"] == "NEEDS_HUMAN_REVIEW"
    assert checkpoint["history"][-1]["decision"] == "patient_identity_unverified"
    assert not any(event["agent"] == "Policy Agent" for event in checkpoint["history"])


def test_priya_reimbursement_uses_invoice_dates_and_inr_cob(
    client: TestClient,
) -> None:
    extraction_id = _save_priya_invoice(client)
    payload = {
        "extraction_id": extraction_id,
        "workflow_type": "reimbursement",
        "patient_id": "SIM-PRIYA",
        "member_id": "SIM-PRIYA-MEMBER",
        "primary_insurer_id": "insurer1",
        "secondary_insurer_id": "insurer2",
        "secondary_enabled": True,
        "service_code": "PHYSIOTHERAPY",
    }

    started = client.post("/api/v1/agent-workflows", json=payload)

    assert started.status_code == 202
    checkpoint = started.json()
    assert checkpoint["state"]["request"]["patient_id"] == "SIM-PRIYA"
    assert checkpoint["state"]["request"]["member_id"] == "SIM-PRIYA-MEMBER"
    assert checkpoint["state"]["document"]["patient_name"] == "Priya Sen"
    assert checkpoint["state"]["policy_data"]["primary"]["benefits"]["plan_id"] == "plan-a"
    assert checkpoint["state"]["policy_data"]["secondary"]["benefits"]["plan_id"] == "plan-b"
    assert checkpoint["state"]["normalized_claim"]["billed_amount"] == "30000"
    assert checkpoint["state"]["normalized_claim"]["service_date"] == "2026-10-01"
    assert checkpoint["state"]["document"]["service_dates"] == [
        "2026-10-01",
        "2026-10-03",
        "2026-10-08",
        "2026-10-10",
    ]
    assert checkpoint["state"]["document"]["document_notes"] == [
        "Continue home exercises; mobility improving."
    ]
    services = checkpoint["state"]["document"]["services"]
    assert [service["cpt_code"] for service in services] == [
        "97161",
        "97110",
        "97116",
        None,
    ]
    assert all(
        service["cpt_code_origin"] == "ai_suggested"
        and service["cpt_code_verified"] is False
        for service in services[:3]
    )
    assert "diagnosis_missing" in checkpoint["state"]["document"]["extraction_flags"]
    assert checkpoint["state"]["document"]["diagnosis"] is None
    assert checkpoint["state"]["financial_result"]["currency"] == "INR"
    assert checkpoint["state"]["financial_result"]["billed_amount"] == "30000.00"
    assert checkpoint["state"]["financial_result"]["secondary_payment"] != "0.00"

    completed_claims = client.post(
        f"/api/v1/agent-workflows/{checkpoint['workflow_id']}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    claim = completed_claims.json()["state"]["claim_results"]["primary"]
    assert claim["billed_amount"] == "30000"
    assert claim["currency"] == "INR"
    assert completed_claims.json()["state"]["claim_results"]["secondary"] is not None
    assert completed_claims.json()["state"]["claim_results"]["primary_eob"]["currency"] == "INR"
    assert completed_claims.json()["state"]["claim_results"]["secondary"]["currency"] == "INR"

    workflow_id = checkpoint["workflow_id"]
    completed = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "document_generation", "approved": True},
    )
    assert completed.status_code == 200
    assert completed.json()["status"] == "COMPLETED"

    audio = client.get(f"/api/v1/workflows/{workflow_id}/audio-script")
    assert audio.status_code == 200
    audio_data = audio.json()
    assert audio_data["financial_result"] == completed.json()["state"]["financial_result"]
    assert "thirty thousand rupees" in audio_data["script"]
    assert "Plan A pays first because you are the policyholder on this plan" in audio_data["script"]
    assert "Keep your invoice and clinic notes" in audio_data["script"]

    response = client.post(
        f"/api/v1/workflows/{workflow_id}/documents/reimbursement"
    )
    assert response.status_code == 200
    result = response.json()
    assert result["audit_status"] == "passed"
    assert len(result["letters"]) == 2
    letter = result["letters"][0]
    assert letter["patient_id"] == "SIM-PRIYA"
    assert letter["member_id"] == "SIM-PRIYA-MEMBER"
    assert letter["invoice_number"] is None
    assert letter["dates_of_service"] == [
        "2026-10-01",
        "2026-10-03",
        "2026-10-08",
        "2026-10-10",
    ]
    assert letter["total_amount"] == "30000"
    assert sum(Decimal(item["amount"]) for item in letter["line_items"]) == Decimal("30000")
    assert all(
        item["cpt_code_note"] == "suggested, unverified: confirm with clinic"
        for item in letter["line_items"][:3]
    )
    assert any(
        "Diagnosis not stated on the invoice; clinic documentation required" in warning
        for warning in letter["warnings"]
    )
    assert "primary insurer" in letter["cob_statement"]
    assert "Retrospective Reimbursement Claim" in letter["subject"]
    assert "Clinic notes" in letter["enclosures"]

    pdf_response = client.get(
        f"/api/v1/workflows/{workflow_id}/documents/reimbursement/pdf",
        params={"insurer_id": letter["insurer_id"]},
    )
    assert pdf_response.status_code == 200
    assert pdf_response.headers["content-type"] == "application/pdf"
    with fitz.open(stream=pdf_response.content, filetype="pdf") as pdf:
        pdf_text = "\n".join(page.get_text() for page in pdf)
    normalized_pdf_text = " ".join(pdf_text.split())
    assert "Not stated on the invoice" in normalized_pdf_text
    assert "INR 30,000" in normalized_pdf_text
    assert "97161" in normalized_pdf_text
    assert "suggested, unverified: confirm with clinic" in normalized_pdf_text
    assert "Diagnosis not stated on the invoice; clinic documentation required" in normalized_pdf_text


def test_preauthorization_letter_is_source_grounded_and_pdf_is_server_generated(
    client: TestClient,
) -> None:
    mri_id, estimate_id = _save_aarav_documents(client)
    transcript = (BACKEND_ROOT.parent / "sample_inputs" / "user_query.txt").read_text(
        encoding="utf-8"
    )
    started = client.post(
        "/api/v1/agent-workflows",
        json={
            "extraction_id": estimate_id,
            "supporting_extraction_ids": [mri_id],
            "workflow_type": "pre_authorization",
            "patient_id": "SIM-AARAV",
            "member_id": "SIM-AARAV-MEMBER",
            "primary_insurer_id": "insurer1",
            "secondary_insurer_id": "insurer2",
            "service_code": "SURGERY",
            "secondary_enabled": True,
            "user_query": transcript,
        },
    )
    assert started.status_code == 202
    assert started.json()["state"]["requested_outputs"] == [
        "surgery_primary_order",
        "estimated_patient_cost",
        "preauthorization_letters",
    ]
    workflow_id = started.json()["workflow_id"]

    premature = client.post(
        f"/api/v1/workflows/{workflow_id}/documents/preauthorization"
    )
    assert premature.status_code == 409
    assert premature.json()["error"]["code"] == "LETTER_AUDIT_FAILED"
    premature_audio = client.get(
        f"/api/v1/workflows/{workflow_id}/audio-script"
    )
    assert premature_audio.status_code == 409
    assert premature_audio.json()["error"]["code"] == "AUDIO_AUDIT_FAILED"

    submitted = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    assert submitted.json()["status"] == "AWAITING_DOCUMENT_APPROVAL"
    completed = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "document_generation", "approved": True},
    )
    assert completed.json()["status"] == "COMPLETED"
    assert completed.json()["state"]["generated_document"]["requested_outputs"] == [
        "surgery_primary_order",
        "estimated_patient_cost",
        "preauthorization_letters",
    ]

    response = client.post(
        f"/api/v1/workflows/{workflow_id}/documents/preauthorization"
    )
    assert response.status_code == 200
    result = response.json()
    assert result["audit_status"] == "passed"
    assert len(result["letters"]) == 2
    letters = {letter["insurer_id"]: letter for letter in result["letters"]}
    assert set(letters) == {"insurer1", "insurer2"}
    for insurer_id, role, other_insurer in (
        ("insurer2", "primary insurer", "Insurer 1"),
        ("insurer1", "secondary insurer", "Insurer 2"),
    ):
        letter = letters[insurer_id]
        assert letter["subject"] == "Request for Prior Authorization"
        assert letter["member_id"] == "SIM-AARAV-MEMBER"
        assert letter["mri_date"] == "2026-11-18"
        assert letter["radiologist"] == "Dr. Sample Radiologist"
        assert "Complete ACL tear." in letter["clinical_summary"]
        assert "Medial meniscus tear." in letter["clinical_summary"]
        assert "source MRI findings" in letter["medical_necessity"]
        assert role in letter["cob_statement"]
        assert other_insurer in letter["cob_statement"]
        assert letter["total_amount"] == "450000"
        assert [item["cpt_code"] for item in letter["line_items"]] == ["29888", "29881"]
        assert [item["amount"] for item in letter["line_items"]] == ["350000", "100000"]
        assert sum(Decimal(item["amount"]) for item in letter["line_items"]) == Decimal("450000")
        assert "Requested, not approved." in letter["warnings"]
        assert "Surgeon:" in letter["signature_block"]
        assert "{clinical_summary}" not in letter["medical_necessity"]

        pdf_response = client.get(
            f"/api/v1/workflows/{workflow_id}/documents/preauthorization/pdf",
            params={"insurer_id": insurer_id},
        )
        assert pdf_response.status_code == 200
        assert pdf_response.headers["content-type"] == "application/pdf"
        with fitz.open(stream=pdf_response.content, filetype="pdf") as pdf:
            pdf_text = "\n".join(page.get_text() for page in pdf)
        normalized_pdf_text = " ".join(pdf_text.split())
        assert "Request for Prior Authorization" in normalized_pdf_text
        assert "29888" in normalized_pdf_text and "29881" in normalized_pdf_text
        assert "INR 450,000" in normalized_pdf_text
        assert "Requested, not approved." in normalized_pdf_text


def test_validation_retries_with_targeted_hints_then_routes_to_review(
    client: TestClient,
) -> None:
    mri_id, estimate_id = _save_aarav_documents(client)
    estimate = client.app.state.document_repository.get(estimate_id)
    assert estimate is not None
    client.app.state.document_repository.update(
        estimate.model_copy(update={"total_amount": Decimal("449999.00")})
    )

    response = client.post(
        "/api/v1/agent-workflows",
        json={
            "extraction_id": estimate_id,
            "supporting_extraction_ids": [mri_id],
            "workflow_type": "pre_authorization",
            "patient_id": "SIM-AARAV",
            "member_id": "SIM-AARAV-MEMBER",
            "primary_insurer_id": "insurer1",
            "service_code": "SURGERY",
            "secondary_enabled": False,
        },
    )

    checkpoint = response.json()
    retries = [
        event for event in checkpoint["history"]
        if event["decision"] == "validation_reextraction_requested"
    ]
    assert checkpoint["status"] == "NEEDS_HUMAN_REVIEW"
    assert [event["details"]["iteration"] for event in retries] == [1, 2]
    assert all(
        any(
            "Re-read estimate line amounts and total" in hint
            for hint in event["details"]["targeted_hints"]
        )
        for event in retries
    )
    assert "Estimate total does not equal the sum of its service lines." in (
        checkpoint["history"][-1]["details"]["issues"]
    )


def test_pre_authorization_needs_info_gathers_evidence_and_resubmits(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mri_id, estimate_id = _save_aarav_documents(client)
    payload = {
        "extraction_id": estimate_id,
        "supporting_extraction_ids": [mri_id],
        "workflow_type": "pre_authorization",
        "patient_id": "SIM-AARAV",
        "member_id": "SIM-AARAV-MEMBER",
        "primary_insurer_id": "insurer1",
        "service_code": "SURGERY",
        "secondary_enabled": False,
    }
    started = client.post("/api/v1/agent-workflows", json=payload)
    workflow_id = started.json()["workflow_id"]
    workflow = client.app.state.agentic_workflow
    submit_authorization = workflow.tools.submit_pre_authorization
    needs_info_once = True

    async def request_more_information(workflow_id, insurer_id, request):
        nonlocal needs_info_once
        if needs_info_once:
            needs_info_once = False
            return {
                "request_id": "SIM-PA-NEEDS-INFO",
                "insurer_id": insurer_id,
                "plan_id": "plan-a",
                "status": "needs_info",
                "service_code": request.service_code,
                "procedure_codes": request.procedure_codes,
                "requested_amount": str(request.requested_amount),
                "currency": "INR",
                "missing_information": ["operative_note"],
                "simulated": True,
                "disclaimer": "Simulated assessment only.",
            }
        return await submit_authorization(workflow_id, insurer_id, request)

    monkeypatch.setattr(
        workflow.tools, "submit_pre_authorization", request_more_information
    )
    waiting = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    assert waiting.json()["status"] == "NEEDS_HUMAN_REVIEW"
    assert waiting.json()["state"]["current_node"] == "gather_authorization_evidence"
    assert waiting.json()["state"]["authorization_missing_information"] == [
        "operative_note"
    ]

    additional_evidence = DocumentExtractionResult(
        extraction_id="aarav-operative-note",
        file_name="aarav_operative_note.pdf",
        document_type=DocumentType.MRI_REPORT,
        patient_name="Aarav Sen",
        report_date=date(2026, 11, 19),
        diagnosis="Complete ACL tear with medial meniscus tear.",
        medical_findings=["MRI confirms ACL and medial meniscus tears."],
        extraction_confidence=1,
        validation_status=ValidationStatus.VALID,
        created_at=datetime.now(timezone.utc),
    )
    client.app.state.document_repository.save(
        additional_evidence, "application/pdf"
    )
    resumed = client.post(
        f"/api/v1/workflows/{workflow_id}/authorization-evidence",
        json={"extraction_ids": ["aarav-operative-note"]},
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "AWAITING_DOCUMENT_APPROVAL"
    assert resumed.json()["state"]["pre_authorization_result"]["status"] == "approved"
    assert any(
        event["decision"] == "authorization_evidence_supplied"
        for event in resumed.json()["history"]
    )


def test_pre_authorization_endpoint_reports_missing_evidence(client: TestClient) -> None:
    response = client.post(
        "/api/v1/insurers/insurer1/preauthorizations",
        json={
            "member_id": "SIM-AARAV-MEMBER",
            "service_code": "SURGERY",
            "procedure_codes": ["29888"],
            "requested_amount": "350000.00",
            "currency": "INR",
        },
    )
    assert response.status_code == 201
    result = response.json()
    assert result["status"] == "needs_info"
    assert result["missing_information"] == ["diagnosis", "medical_findings"]
    assert result["simulated"] is True


def test_surgery_secondary_coverage_is_included_and_graph_routes_are_persisted(
    client: TestClient,
) -> None:
    mri_id, estimate_id = _save_aarav_documents(client)
    started = client.post(
        "/api/v1/agent-workflows",
        json={
            "extraction_id": estimate_id,
            "supporting_extraction_ids": [mri_id],
            "workflow_type": "pre_authorization",
            "patient_id": "SIM-AARAV",
            "member_id": "SIM-AARAV-MEMBER",
            "primary_insurer_id": "insurer1",
            "secondary_insurer_id": "insurer2",
            "service_code": "SURGERY",
            "secondary_enabled": True,
        },
    )
    checkpoint = started.json()
    workflow_id = checkpoint["workflow_id"]
    assert checkpoint["state"]["request"]["secondary_enabled"] is True
    assert checkpoint["state"]["request"]["primary_insurer_id"] == "insurer2"
    assert checkpoint["state"]["request"]["secondary_insurer_id"] == "insurer1"
    assert "policyholder" in checkpoint["state"]["coverage_explanation"]
    assert not any(
        event["decision"] == "secondary_coverage_excluded"
        for event in checkpoint["history"]
    )

    listed = client.get("/api/v1/workflows")
    graph = client.get(f"/api/v1/workflows/{workflow_id}/graph")
    assert workflow_id in {item["workflow_id"] for item in listed.json()}
    assert graph.status_code == 200
    assert graph.json()["transitions"]
    assert {
        (item["from_node"], item["to_node"])
        for item in graph.json()["transitions"]
    } >= {(None, "intake"), ("validation", "determine_cob_order")}


def test_stale_claim_approval_is_rejected(client: TestClient) -> None:
    extraction_id = _save_extraction(client)
    started = client.post(
        "/api/v1/agent-workflows",
        json=_start_payload(extraction_id),
    )
    workflow_id = started.json()["workflow_id"]
    first = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    assert first.json()["status"] == "AWAITING_DOCUMENT_APPROVAL"

    stale = client.post(
        f"/api/v1/agent-workflows/{workflow_id}/approval",
        json={"stage": "claim_submission", "approved": True},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "APPROVAL_NOT_PENDING"
