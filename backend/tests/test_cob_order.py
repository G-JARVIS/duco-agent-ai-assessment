from app.core.config import BACKEND_ROOT
from app.services.cob_order import PatientCoverageRegistry, determine_cob_order


def _registry() -> PatientCoverageRegistry:
    return PatientCoverageRegistry(
        BACKEND_ROOT / "app" / "mock_insurers" / "patients.json"
    )


def test_aarav_policyholder_plan_is_primary_for_surgery() -> None:
    patient = _registry().get("SIM-AARAV", "SIM-AARAV-MEMBER")

    decision = determine_cob_order(
        patient,
        member_id="SIM-AARAV-MEMBER",
        requested_primary="insurer1",
        requested_secondary="insurer2",
        secondary_enabled=True,
    )

    assert decision.determined is True
    assert decision.primary_insurer_id == "insurer2"
    assert decision.secondary_insurer_id == "insurer1"
    assert decision.strategy == "policyholder"
    assert "policyholder" in decision.rationale


def test_priya_policyholder_plan_is_primary_for_pt() -> None:
    patient = _registry().get("SIM-PRIYA", "SIM-PRIYA-MEMBER")

    decision = determine_cob_order(
        patient,
        member_id="SIM-PRIYA-MEMBER",
        requested_primary="insurer2",
        requested_secondary="insurer1",
        secondary_enabled=True,
    )

    assert decision.determined is True
    assert decision.primary_insurer_id == "insurer1"
    assert decision.secondary_insurer_id == "insurer2"
    assert decision.strategy == "policyholder"
    assert "policyholder" in decision.rationale


def test_conflicting_patient_and_member_ids_do_not_match() -> None:
    patient = _registry().get("SIM-AARAV", "SIM-PRIYA-MEMBER")

    assert patient is None

