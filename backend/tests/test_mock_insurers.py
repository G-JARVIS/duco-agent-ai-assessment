"""API tests for the configurable mock insurer endpoints."""

from collections.abc import Iterator
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    backend_root = Path(__file__).resolve().parents[1]
    settings = Settings(
        database_path=tmp_path / "test.sqlite3",
        insurer_config_path=backend_root / "app" / "mock_insurers" / "policies.json",
        cors_origins=("http://localhost:3000",),
        log_level="WARNING",
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def test_health_and_insurer_list(client: TestClient) -> None:
    assert client.get("/health").json() == {
        "status": "ok",
        "service": "duco-agent-backend",
    }

    response = client.get("/api/v1/mock-insurers")
    assert response.status_code == 200
    assert [(item["insurer_id"], item["plan_name"]) for item in response.json()] == [
        ("insurer1", "Simulated Assessment Plan A"),
        ("insurer2", "Simulated Assessment Plan B"),
    ]
    assert all(
        item["data_classification"] == "simulated_assessment"
        for item in response.json()
    )


def test_patient_coverage_registry_exposes_assessment_spouse_roles(
    client: TestClient,
) -> None:
    response = client.get("/api/v1/mock-insurers/patients")

    assert response.status_code == 200
    patients = {item["patient_name"]: item for item in response.json()}
    aarav = patients["Aarav Sen"]
    priya = patients["Priya Sen"]
    assert aarav["patient_id"] == "SIM-AARAV"
    assert aarav["member_id"] == "SIM-AARAV-MEMBER"
    assert aarav["data_classification"] == "simulated_assessment"
    assert {
        item["insurer_id"]: item["relationship"]
        for item in aarav["plan_enrollments"]
    } == {"insurer1": "dependent", "insurer2": "policyholder"}
    assert priya["patient_id"] == "SIM-PRIYA"
    assert priya["member_id"] == "SIM-PRIYA-MEMBER"
    assert {
        item["insurer_id"]: item["relationship"]
        for item in priya["plan_enrollments"]
    } == {"insurer1": "policyholder", "insurer2": "dependent"}


def test_default_cors_allows_vite_loopback_origin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DUCO_CORS_ORIGINS", raising=False)
    monkeypatch.setenv("DUCO_DATABASE_PATH", str(tmp_path / "cors.sqlite3"))
    settings = Settings.from_environment()
    origin = "http://127.0.0.1:5173"
    assert origin in settings.cors_origins

    with TestClient(create_app(settings)) as cors_client:
        response = cors_client.options(
            "/health",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


def test_eligibility_benefits_and_authorization_rules(client: TestClient) -> None:
    eligibility = client.post(
        "/api/v1/mock-insurers/insurer1/eligibility",
        json={"member_id": "SIM-MEMBER-001", "service_date": "2026-12-01"},
    )
    assert eligibility.status_code == 200
    assert eligibility.json()["eligible"] is True

    benefits = client.get("/api/v1/mock-insurers/insurer1/benefits")
    assert benefits.status_code == 200
    assert benefits.json()["deductible_remaining"] == "500.00"
    assert benefits.json()["currency"] == "INR"
    assert benefits.json()["data_classification"] == "simulated_assessment"
    assert "SURGERY" in benefits.json()["covered_service_codes"]

    plan_benefits = client.get("/api/v1/mock-insurers/insurer2/benefits")
    assert plan_benefits.status_code == 200
    assert "SURGERY" in plan_benefits.json()["covered_service_codes"]
    assert plan_benefits.json()["currency"] == "INR"
    assert plan_benefits.json()["data_classification"] == "simulated_assessment"

    rules = client.get(
        "/api/v1/mock-insurers/insurer1/pre-authorization/rules"
    )
    assert rules.status_code == 200
    assert rules.json()["required_service_codes"] == ["IMAGING", "SURGERY"]

    plan_b_rules = client.get(
        "/api/v1/mock-insurers/insurer2/pre-authorization/rules"
    )
    assert plan_b_rules.status_code == 200
    assert plan_b_rules.json()["required_service_codes"] == ["IMAGING", "SURGERY"]


def test_primary_eob_and_secondary_claim_flow(client: TestClient) -> None:
    primary = client.post(
        "/api/v1/mock-insurers/insurer1/primary-claims",
        json={
            "member_id": "SIM-MEMBER-001",
            "service_code": "consultation",
            "service_date": "2026-12-01",
            "billed_amount": "1000.00",
        },
    )
    assert primary.status_code == 201
    primary_claim = primary.json()
    assert primary_claim["status"] == "paid"
    assert primary_claim["currency"] == "INR"
    assert primary_claim["data_classification"] == "simulated_assessment"
    assert primary_claim["patient_responsibility"] == "600.00"

    eob = client.get(
        "/api/v1/mock-insurers/insurer1/claims/"
        f"{primary_claim['claim_id']}/eob"
    )
    assert eob.status_code == 200
    assert eob.json()["claim_id"] == primary_claim["claim_id"]

    secondary = client.post(
        "/api/v1/mock-insurers/insurer2/secondary-claims",
        json={
            "primary_claim_id": primary_claim["claim_id"],
            "member_id": "SIM-MEMBER-001",
        },
    )
    assert secondary.status_code == 201
    assert secondary.json()["primary_claim_id"] == primary_claim["claim_id"]
    assert secondary.json()["payer_paid"] == "480.00"


def test_claim_decisions_follow_configured_coverage(client: TestClient) -> None:
    response = client.post(
        "/api/v1/mock-insurers/insurer2/primary-claims",
        json={
            "member_id": "SIM-MEMBER-001",
            "service_code": "surgery",
            "service_date": "2026-12-01",
            "billed_amount": "750.00",
        },
    )
    assert response.status_code == 201
    assert response.json()["status"] == "paid"
    assert response.json()["payer_paid"] != "0.00"


def test_policy_configuration_changes_eligibility_and_adjudication(
    tmp_path: Path,
) -> None:
    backend_root = Path(__file__).resolve().parents[1]
    policy_path = backend_root / "app" / "mock_insurers" / "policies.json"
    policies = json.loads(policy_path.read_text(encoding="utf-8"))
    plan_a = policies["insurers"][0]
    plan_a["eligibility"]["member_id_prefixes"] = ["eligible-"]
    plan_a["benefits"]["deductible_remaining"] = "0.00"
    plan_a["benefits"]["coinsurance_rate"] = "0.05"
    custom_policy_path = tmp_path / "policies.json"
    custom_policy_path.write_text(json.dumps(policies), encoding="utf-8")
    settings = Settings(
        database_path=tmp_path / "custom.sqlite3",
        insurer_config_path=custom_policy_path,
        cors_origins=(),
        log_level="WARNING",
    )

    with TestClient(create_app(settings)) as custom_client:
        ineligible = custom_client.post(
            "/api/v1/mock-insurers/insurer1/eligibility",
            json={"member_id": "other-001", "service_date": "2026-12-01"},
        )
        assert ineligible.json()["eligible"] is False

        claim = custom_client.post(
            "/api/v1/mock-insurers/insurer1/primary-claims",
            json={
                "member_id": "eligible-001",
                "service_code": "CONSULTATION",
                "service_date": "2026-12-01",
                "billed_amount": "1000.00",
            },
        )
        assert claim.status_code == 201
        assert claim.json()["patient_responsibility"] == "50.00"


def test_configured_primary_and_secondary_policy_limits_are_adjudicated(
    tmp_path: Path,
) -> None:
    backend_root = Path(__file__).resolve().parents[1]
    policies = json.loads(
        (backend_root / "app" / "mock_insurers" / "policies.json").read_text(
            encoding="utf-8"
        )
    )
    policies["insurers"][0]["benefits"]["policy_limit_remaining"] = "100.00"
    policies["insurers"][1]["benefits"]["policy_limit_remaining"] = "50.00"
    custom_policy_path = tmp_path / "limited-policies.json"
    custom_policy_path.write_text(json.dumps(policies), encoding="utf-8")
    settings = Settings(
        database_path=tmp_path / "limited.sqlite3",
        insurer_config_path=custom_policy_path,
        cors_origins=(),
        log_level="WARNING",
    )

    with TestClient(create_app(settings)) as limited_client:
        benefits = limited_client.get("/api/v1/mock-insurers/insurer1/benefits")
        primary = limited_client.post(
            "/api/v1/mock-insurers/insurer1/primary-claims",
            json={
                "member_id": "SIM-MEMBER-001",
                "service_code": "CONSULTATION",
                "service_date": "2026-12-01",
                "billed_amount": "1000.00",
            },
        )
        secondary = limited_client.post(
            "/api/v1/mock-insurers/insurer2/secondary-claims",
            json={
                "primary_claim_id": primary.json()["claim_id"],
                "member_id": "SIM-MEMBER-001",
            },
        )

    assert benefits.json()["policy_limit_remaining"] == "100.00"
    assert primary.json()["payer_paid"] == "100.00"
    assert primary.json()["patient_responsibility"] == "900.00"
    assert secondary.json()["payer_paid"] == "50.00"
    assert secondary.json()["patient_responsibility"] == "850.00"


def test_unknown_insurer_and_claim_errors_are_meaningful(client: TestClient) -> None:
    unknown_insurer = client.get(
        "/api/v1/mock-insurers/not-configured/benefits"
    )
    assert unknown_insurer.status_code == 404
    assert unknown_insurer.json()["error"]["code"] == "INSURER_NOT_FOUND"

    unknown_claim = client.get(
        "/api/v1/mock-insurers/insurer1/claims/missing/eob"
    )
    assert unknown_claim.status_code == 404
    assert unknown_claim.json()["error"]["code"] == "EOB_NOT_FOUND"

    invalid_claim = client.post(
        "/api/v1/mock-insurers/insurer1/primary-claims",
        json={"member_id": "", "service_code": "LAB", "billed_amount": -1},
    )
    assert invalid_claim.status_code == 422
    assert invalid_claim.json()["error"]["code"] == "VALIDATION_ERROR"
