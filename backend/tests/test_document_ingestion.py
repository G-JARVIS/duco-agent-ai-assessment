"""Tests for synthetic medical-document ingestion fixtures and API behavior."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.models.documents import DocumentType
from app.services.document_ingestion import (
    EvidenceValue,
    GeminiCandidate,
    GeminiService,
    _merge_candidate,
    check_tesseract,
    extract_document,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_INPUTS = PROJECT_ROOT / "sample_inputs"
BACKEND_ROOT = PROJECT_ROOT / "backend"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        database_path=tmp_path / "documents.sqlite3",
        insurer_config_path=BACKEND_ROOT / "app" / "mock_insurers" / "policies.json",
        cors_origins=(),
        log_level="WARNING",
    )


def test_synthetic_mri_pdf_is_extracted_and_persisted(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        with (SAMPLE_INPUTS / "aarav_mri_report.pdf").open("rb") as pdf:
            response = client.post(
                "/api/v1/documents/extract",
                files={"file": ("aarav_mri_report.pdf", pdf, "application/pdf")},
            )

        assert response.status_code == 201
        extracted = response.json()
        assert extracted["document_type"] == "mri_report"
        assert extracted["patient_name"] == "Aarav Sen"
        assert extracted["report_date"] == "2026-11-18"
        assert extracted["diagnosis"] == "Complete ACL tear with medial meniscus tear."
        assert len(extracted["medical_findings"]) == 2
        assert extracted["validation_status"] == "valid"

        stored = client.get(
            f"/api/v1/documents/extractions/{extracted['extraction_id']}"
        )
        assert stored.status_code == 200
        assert stored.json() == extracted


def test_unit_synthetic_invoice_is_ocr_extracted_without_cpt_codes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    monkeypatch.setattr(
        document_ingestion,
        "_ocr_image",
        lambda _image: "\n".join(
            (
                "SYNTHETIC SAMPLE - NOT A COMPANY DOCUMENT",
                "Clinic: Northstar Physiotherapy Clinic",
                "Patient: Priya Sen",
                "PT SERVICE | 2026-10-01 | Initial physiotherapy evaluation | ₹5,000",
                "PT SERVICE | 2026-10-03 | Therapeutic exercise session | ₹5,000",
                "PT SERVICE | 2026-10-08 | Gait and mobility training | ₹10,000",
                "PT SERVICE | 2026-10-10 | Supervised rehabilitation session | ₹10,000",
                "TOTAL: ₹30,000",
                "Handwritten note: Continue home exercises; mobility improving.",
            )
        ),
    )
    with TestClient(create_app(_settings(tmp_path))) as client:
        with (SAMPLE_INPUTS / "priya_pt_invoice.png").open("rb") as image:
            response = client.post(
                "/api/v1/documents/extract",
                files={"file": ("priya_pt_invoice.png", image, "image/png")},
            )

    assert response.status_code == 201
    result = response.json()
    assert result["document_type"] == "pt_invoice"
    assert result["patient_name"] == "Priya Sen"
    assert result["clinic_name"] == "Northstar Physiotherapy Clinic"
    assert result["total_amount"] == "30000"
    assert result["service_dates"] == [
        "2026-10-01",
        "2026-10-03",
        "2026-10-08",
        "2026-10-10",
    ]
    assert len(result["services"]) == 4
    assert result["document_notes"] == []
    assert result["handwritten_notes"] == [
        "Continue home exercises; mobility improving."
    ]
    assert all(service["cpt_code"] is None for service in result["services"])
    assert result["validation_status"] == "review_required"
    assert any("human verification" in warning for warning in result["extraction_warnings"])
    assert "handwritten_content_needs_human_verification" in result["extraction_flags"]


def test_unit_billing_admin_notes_are_not_parsed_as_service_lines() -> None:
    from app.services.document_ingestion import _extract_pt_invoice

    extracted = _extract_pt_invoice(
        "Patient: Priya Sen\n"
        "2026-10-01 Initial physiotherapy evaluation 5,000\n"
        "Billing/Admin Note: Handwritten: verify reimbursement receipt 5,000\n"
        "Handwritten billing-admin note: call insurer after submission.\n"
    )

    assert len(extracted["services"]) == 1
    assert extracted["services"][0].description == "Initial physiotherapy evaluation"
    assert extracted["handwritten_notes"] == [
        "Handwritten: verify reimbursement receipt 5,000",
        "call insurer after submission.",
    ]
    assert extracted["document_notes"] == []


def test_unit_synthetic_estimate_marks_codes_as_explicit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    monkeypatch.setattr(
        document_ingestion,
        "_ocr_image",
        lambda _image: "\n".join(
            (
                "SYNTHETIC SAMPLE - NOT A COMPANY DOCUMENT",
                "ORTHOPEDIC SURGERY ESTIMATE",
                "Patient: Aarav Sen",
                "Estimate date: 2026-11-20",
                "CPT | Description | Amount",
                "29888 | ACL reconstruction | ₹3,50,000",
                "29881 | Meniscectomy | ₹1,00,000",
                "TOTAL: ₹4,50,000",
            )
        ),
    )
    with TestClient(create_app(_settings(tmp_path))) as client:
        with (SAMPLE_INPUTS / "surgeon_estimate.jpg").open("rb") as image:
            response = client.post(
                "/api/v1/documents/extract",
                files={"file": ("surgeon_estimate.jpg", image, "image/jpeg")},
            )

    assert response.status_code == 201
    result = response.json()
    assert result["document_type"] == "surgical_estimate"
    assert [service["cpt_code"] for service in result["services"]] == ["29888", "29881"]
    assert [service["cpt_code_origin"] for service in result["services"]] == [
        "explicit",
        "explicit",
    ]
    assert [service["amount"] for service in result["services"]] == [
        "350000",
        "100000",
    ]
    assert result["total_amount"] == "450000"
    assert result["document_date"] == "2026-11-20"
    assert result["validation_status"] == "valid"


def test_unit_plain_ocr_table_rows_are_parsed_and_total_mismatch_requires_review(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    monkeypatch.setattr(
        document_ingestion,
        "_ocr_image",
        lambda _image: "\n".join(
            (
                "PHYSIOTHERAPY INVOICE",
                "Patient: Priya Sen",
                "2026-10-01 Initial physiotherapy evaluation 25,000",
                "2026-10-03 Therapeutic exercise session 25,000",
                "2026-10-08 Gait and mobility training 210,000",
                "2026-10-10 Supervised rehabilitation session 210,000",
                "TOTAL: ?30,000",
            )
        ),
    )

    result, _ = extract_document(
        "priya_pt_invoice.png",
        (SAMPLE_INPUTS / "priya_pt_invoice.png").read_bytes(),
        _settings(tmp_path),
    )

    assert result.patient_name == "Priya Sen"
    assert [service.service_date.isoformat() for service in result.services] == [
        "2026-10-01",
        "2026-10-03",
        "2026-10-08",
        "2026-10-10",
    ]
    assert [service.amount for service in result.services] == [5000, 5000, 10000, 10000]
    assert result.total_amount == 30000
    assert result.validation_status.value == "review_required"
    assert result.validation_issues == []
    assert any("corrected only to reconcile" in warning for warning in result.extraction_warnings)


def test_unit_plain_ocr_estimate_rows_are_parsed_and_total_mismatch_requires_review(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    monkeypatch.setattr(
        document_ingestion,
        "_ocr_image",
        lambda _image: "\n".join(
            (
                "ORTHOPEDIC SURGERY ESTIMATE",
                "Patient: Aarav Sen",
                "Estimate date: 2026-11-20",
                "CPT Description Amount",
                "29888 ACL reconstruction 23,50,000",
                "29881 Meniscectomy ?1,00,000",
                "?4,50,000",
            )
        ),
    )

    result, _ = extract_document(
        "surgeon_estimate.jpg",
        (SAMPLE_INPUTS / "surgeon_estimate.jpg").read_bytes(),
        _settings(tmp_path),
    )

    assert [service.cpt_code for service in result.services] == ["29888", "29881"]
    assert [service.amount for service in result.services] == [350000, 100000]
    assert result.total_amount == 450000
    assert result.validation_status.value == "review_required"
    assert result.validation_issues == []
    assert any("corrected only to reconcile" in warning for warning in result.extraction_warnings)


def test_unit_missing_clinical_information_is_not_invented(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    monkeypatch.setattr(
        document_ingestion,
        "_ocr_image",
        lambda _image: "Patient: Aarav Sen\nRadiologist: Dr. N. Iyer",
    )
    image = (SAMPLE_INPUTS / "priya_pt_invoice.png").read_bytes()
    result, _ = extract_document(
        "incomplete.png",
        image,
        _settings(tmp_path),
        DocumentType.MRI_REPORT,
    )

    assert result.patient_name == "Aarav Sen"
    assert result.diagnosis is None
    assert result.medical_findings == []
    assert result.report_date is None
    assert set(result.missing_fields) == {
        "report_date",
        "diagnosis",
        "medical_findings",
    }
    assert result.validation_status == "review_required"


def test_unit_gemini_is_not_used_for_complete_pdf_extraction(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    def unexpected_gemini_call(*_args) -> GeminiCandidate:
        raise AssertionError("Gemini should not run for a complete extraction.")

    monkeypatch.setattr(document_ingestion, "_gemini_candidate", unexpected_gemini_call)
    settings = _settings(tmp_path)
    settings = Settings(
        database_path=settings.database_path,
        insurer_config_path=settings.insurer_config_path,
        cors_origins=settings.cors_origins,
        log_level=settings.log_level,
        gemini_api_key="test-key",
    )

    result, _ = extract_document(
        "aarav_mri_report.pdf",
        (SAMPLE_INPUTS / "aarav_mri_report.pdf").read_bytes(),
        settings,
    )

    assert result.extraction_confidence == 1
    assert result.validation_status == "valid"


def test_unit_amount_mismatch_requires_review(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    monkeypatch.setattr(
        document_ingestion,
        "_ocr_image",
        lambda _image: "\n".join(
            (
                "SURGICAL ESTIMATE",
                "Patient: Aarav Sen",
                "29888 | ACL reconstruction | ₹3,50,000",
                "TOTAL: ₹3,00,000",
            )
        ),
    )
    image = (SAMPLE_INPUTS / "surgeon_estimate.jpg").read_bytes()
    result, _ = extract_document("mismatch.jpg", image, _settings(tmp_path))

    assert result.validation_status == "review_required"
    assert result.validation_issues == ["Line-item amounts do not equal the stated total."]


def test_text_fixture_matches_transcript_and_preserves_old_extraction_prompt() -> None:
    query = (SAMPLE_INPUTS / "user_query.txt").read_text(encoding="utf-8")
    assert query == (
        "Hi DuCO-Agent, I need to get my knee operated on soon, and Priya has some "
        "physical therapy bills lying around. We have Insurer1 (Plan A) and Insurer2 "
        "(Plan B). Can you help us figure out which plan pays first for my surgery "
        "and her bills? How much will we actually have to pay out of our own pocket? "
        "Also, we need the pre-auth letters generated for both insurers so we don't "
        "end up with a claim rejection. Please help!"
    )
    old_prompt = (SAMPLE_INPUTS / "dev" / "extraction_prompt.txt").read_text(
        encoding="utf-8"
    )
    assert "Synthetic assessment query" in old_prompt


def test_local_code_suggestions_are_unverified_and_diagnosis_requires_evidence() -> None:
    from app.services.code_lookup import suggest_cpt, suggest_icd10

    source = "Patient: Aarav Sen\nService: ACL reconstruction"
    data: dict = {}
    candidate = GeminiCandidate(
        diagnosis=EvidenceValue(value="Complete ACL tear", evidence="Patient: Aarav Sen"),
        services=[
            GeminiService(
                description="ACL reconstruction",
                evidence="Service: ACL reconstruction",
            )
        ],
    )

    _merge_candidate(source, data, candidate)
    suggestion = suggest_cpt(data["services"][0].description)

    assert data.get("diagnosis") is None
    assert data["services"][0].cpt_code is None
    assert suggestion is not None
    assert suggestion.code == "29888"
    assert suggestion.origin.value == "ai_suggested"
    assert suggestion.verified is False
    for description, expected_code in (
        ("Physical Therapy Evaluation", "97161"),
        ("Therapeutic Exercise Session", "97110"),
    ):
        pt_suggestion = suggest_cpt(description)
        assert pt_suggestion is not None
        assert pt_suggestion.code == expected_code
        assert pt_suggestion.origin.value == "ai_suggested"
        assert pt_suggestion.verified is False
    assert suggest_icd10(None) == []


def test_unit_gemini_vision_is_opt_in_and_marked_for_human_verification(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    def unavailable(_image):
        from app.services.errors import ApplicationError

        raise ApplicationError("LOCAL_OCR_UNAVAILABLE", "Tesseract missing.", 503)

    monkeypatch.setattr(document_ingestion, "_ocr_image", unavailable)
    monkeypatch.setattr(
        document_ingestion,
        "_gemini_vision_candidate",
        lambda *_args: GeminiCandidate(
            patient_name=EvidenceValue(
                value="Priya Sen",
                evidence="Patient: Priya Sen",
            ),
            clinic_name=EvidenceValue(
                value="Northstar Physiotherapy Clinic",
                evidence="Clinic: Northstar Physiotherapy Clinic",
            ),
            services=[
                GeminiService(
                    description="Initial physiotherapy evaluation",
                    evidence="Initial physiotherapy evaluation",
                    service_date="2026-10-01",
                    date_evidence="2026-10-01",
                    amount="5,000",
                    amount_evidence="5,000",
                )
            ],
            service_dates=[
                EvidenceValue(value="2026-10-01", evidence="2026-10-01")
            ],
            total_amount=EvidenceValue(value="5,000", evidence="5,000"),
        ),
    )
    settings = _settings(tmp_path)
    settings = Settings(
        database_path=settings.database_path,
        insurer_config_path=settings.insurer_config_path,
        cors_origins=settings.cors_origins,
        log_level=settings.log_level,
        gemini_api_key="test-key",
        gemini_model="gemini-3.5-flash",
        gemini_vision_enabled=True,
    )

    result, _ = extract_document(
        "priya_pt_invoice.png",
        (SAMPLE_INPUTS / "priya_pt_invoice.png").read_bytes(),
        settings,
    )

    assert result.patient_name == "Priya Sen"
    assert result.extraction_method == "gemini_vision"
    assert result.validation_status == "review_required"
    assert result.extraction_warnings
    assert result.human_review_status == "not_reviewed"


def test_unit_failed_gemini_enhancement_keeps_deterministic_data_for_review(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    monkeypatch.setattr(document_ingestion, "_ocr_image", lambda _image: "Patient: Priya Sen")
    monkeypatch.setattr(
        document_ingestion,
        "_gemini_candidate",
        lambda *_args: (_ for _ in ()).throw(ValueError("unavailable")),
    )
    settings = _settings(tmp_path)
    settings = Settings(
        database_path=settings.database_path,
        insurer_config_path=settings.insurer_config_path,
        cors_origins=settings.cors_origins,
        log_level=settings.log_level,
        gemini_api_key="test-key",
    )

    result, _ = extract_document(
        "priya_pt_invoice.png",
        (SAMPLE_INPUTS / "priya_pt_invoice.png").read_bytes(),
        settings,
        DocumentType.PT_INVOICE,
    )

    assert result.patient_name == "Priya Sen"
    assert result.extraction_method == "local_tesseract"
    assert result.validation_status == "review_required"
    assert result.missing_fields
    assert result.extraction_warnings


def test_unit_ocr_amount_correction_requires_unique_total_match(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from app.services import document_ingestion

    monkeypatch.setattr(
        document_ingestion,
        "_ocr_image",
        lambda _image: "\n".join(
            (
                "PHYSIOTHERAPY INVOICE",
                "Patient: Priya Sen",
                "Clinic: Northstar Physiotherapy Clinic",
                "2026-10-01 Initial physiotherapy evaluation ?25,000",
                "2026-10-03 Therapeutic exercise session ?25,000",
                "2026-10-08 Gait and mobility training ?210,000",
                "2026-10-10 Supervised rehabilitation session ?210,000",
                "TOTAL: ?30,000",
            )
        ),
    )

    result, _ = extract_document(
        "priya_pt_invoice.png",
        (SAMPLE_INPUTS / "priya_pt_invoice.png").read_bytes(),
        _settings(tmp_path),
    )

    assert [service.amount for service in result.services] == [5000, 5000, 10000, 10000]
    assert result.total_amount == 30000
    assert result.extraction_method == "local_tesseract"
    assert result.field_provenance["services[0].amount"].confidence == 0.6
    assert result.validation_status == "review_required"
    assert result.extraction_warnings


def test_txt_upload_creates_user_query_and_extracts_intents(
    tmp_path: Path,
) -> None:
    transcript = (
        "Which plan pays first? How much is my out-of-pocket cost? "
        "Please prepare pre-authorization letters for Insurer1 Plan A and "
        "Insurer2 Plan B."
    )
    with TestClient(create_app(_settings(tmp_path))) as client:
        response = client.post(
            "/api/v1/documents/extract",
            files={"file": ("user_query.txt", transcript.encode("utf-8"), "text/plain")},
        )

    assert response.status_code == 201
    result = response.json()
    assert result["document_type"] == "user_query"
    assert result["user_query"] == transcript
    assert result["user_query_intents"] == {
        "asks_which_plan_pays_first": True,
        "asks_out_of_pocket_cost": True,
        "requests_pre_authorization_letters": True,
        "determine_primary_for_surgery": False,
        "determine_primary_for_pt": False,
        "estimate_out_of_pocket": True,
        "generate_preauth_letters_for_both_insurers": True,
        "insurer_names": ["Insurer 1", "Plan A", "Insurer 2", "Plan B"],
    }
    assert result["field_provenance"]["user_query"]["source"] == "plain_text"
    assert (
        result["field_provenance"]["user_query_intents.asks_which_plan_pays_first"][
            "source"
        ]
        == "plain_text"
    )


def test_sample_user_query_txt_is_accepted(tmp_path: Path) -> None:
    expected_transcript = (
        "Hi DuCO-Agent, I need to get my knee operated on soon, and Priya has some "
        "physical therapy bills lying around. We have Insurer1 (Plan A) and Insurer2 "
        "(Plan B). Can you help us figure out which plan pays first for my surgery "
        "and her bills? How much will we actually have to pay out of our own pocket? "
        "Also, we need the pre-auth letters generated for both insurers so we don't "
        "end up with a claim rejection. Please help!"
    )
    with TestClient(create_app(_settings(tmp_path))) as client:
        with (SAMPLE_INPUTS / "user_query.txt").open("rb") as transcript:
            response = client.post(
                "/api/v1/documents/extract",
                files={"file": ("user_query.txt", transcript, "text/plain")},
            )

    assert response.status_code == 201
    result = response.json()
    assert result["document_type"] == "user_query"
    assert result["user_query"] == expected_transcript
    intents = result["user_query_intents"]
    assert intents["determine_primary_for_surgery"] is True
    assert intents["determine_primary_for_pt"] is True
    assert intents["estimate_out_of_pocket"] is True
    assert intents["generate_preauth_letters_for_both_insurers"] is True
    assert intents["insurer_names"] == [
        "Insurer 1",
        "Plan A",
        "Insurer 2",
        "Plan B",
    ]


def test_ocr_health_endpoint_reports_executable_status(tmp_path: Path) -> None:
    expected_available, expected_executable, detail = check_tesseract()
    with TestClient(create_app(_settings(tmp_path))) as client:
        response = client.get("/api/v1/health/ocr")

    assert response.status_code == 200
    assert response.json()["available"] is expected_available
    assert response.json()["executable"] == expected_executable
    assert response.json()["message"] == detail


def _skip_when_tesseract_unavailable() -> None:
    available, _executable, detail = check_tesseract()
    if not available:
        pytest.skip(f"Live OCR integration requires Tesseract: {detail}")


def test_integration_unchanged_priya_invoice_image_extracts_with_evidence(
    tmp_path: Path,
) -> None:
    _skip_when_tesseract_unavailable()
    with TestClient(create_app(_settings(tmp_path))) as client:
        with (SAMPLE_INPUTS / "priya_pt_invoice.png").open("rb") as image:
            response = client.post(
                "/api/v1/documents/extract",
                files={"file": ("priya_pt_invoice.png", image, "image/png")},
            )

    assert response.status_code == 201, response.text
    result = response.json()
    assert result["patient_name"] == "Priya Sen"
    assert result["invoice_number"] is None
    assert result["total_amount"] == "30000"
    assert result["service_dates"] == [
        "2026-10-01",
        "2026-10-03",
        "2026-10-08",
        "2026-10-10",
    ]
    assert result["field_provenance"]["patient_name"]["source"] == "tesseract"
    assert "Priya Sen" in result["field_provenance"]["patient_name"]["source_text"]
    assert result["field_provenance"]["total_amount"]["source"] == "tesseract"
    assert "30,000" in result["field_provenance"]["total_amount"]["source_text"]
    assert result["diagnosis"] == "Chronic back pain"
    assert all(service["cpt_code"] is None for service in result["services"])
    assert all(service["cpt_code_origin"] is None for service in result["services"])
    assert any(
        "Please process the outstanding balance" in note
        for note in result["handwritten_notes"]
    )
    assert any("Billing Administrator" in note for note in result["handwritten_notes"])
    assert "handwritten_content_needs_human_verification" in result["extraction_flags"]
    assert all(
        f"2026-10-{day}" in result["field_provenance"][f"service_dates[{index}]"]["source_text"]
        for index, day in enumerate(("01", "03", "08", "10"))
    )


def test_integration_unchanged_aarav_estimate_image_extracts_with_evidence(
    tmp_path: Path,
) -> None:
    _skip_when_tesseract_unavailable()
    with TestClient(create_app(_settings(tmp_path))) as client:
        with (SAMPLE_INPUTS / "surgeon_estimate.jpg").open("rb") as image:
            response = client.post(
                "/api/v1/documents/extract",
                files={"file": ("surgeon_estimate.jpg", image, "image/jpeg")},
            )

    assert response.status_code == 201, response.text
    result = response.json()
    assert result["patient_name"] == "Aarav Sen"
    assert result["document_date"] == "2026-11-20"
    assert result["total_amount"] == "450000"
    assert [service["cpt_code"] for service in result["services"]] == ["29888", "29881"]
    assert [service["amount"] for service in result["services"]] == ["350000", "100000"]
    for index, code in enumerate(("29888", "29881")):
        assert result["services"][index]["cpt_code_origin"] == "explicit"
        assert code in result["field_provenance"][f"services[{index}].cpt_code"]["source_text"]
        assert result["field_provenance"][f"services[{index}].amount"]["source_text"]
