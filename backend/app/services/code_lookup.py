"""Small local code reference for clearly labelled, unverified suggestions."""

from __future__ import annotations

from app.models.documents import CodeSuggestion

CPT_LOOKUP: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "97161",
        "Physical therapy evaluation, low complexity",
        (
            "initial physiotherapy evaluation",
            "initial physical therapy evaluation",
            "physical therapy evaluation",
        ),
    ),
    (
        "97162",
        "Physical therapy evaluation, moderate complexity",
        ("moderate complexity physical therapy evaluation",),
    ),
    (
        "97163",
        "Physical therapy evaluation, high complexity",
        ("high complexity physical therapy evaluation",),
    ),
    (
        "97110",
        "Therapeutic exercises",
        ("therapeutic exercise", "exercise therapy"),
    ),
    (
        "97112",
        "Neuromuscular re-education",
        ("neuromuscular re-education", "neuromuscular training"),
    ),
    ("97116", "Gait training", ("gait training", "gait and mobility training")),
    ("97140", "Manual therapy", ("manual therapy",)),
    ("97530", "Therapeutic activities", ("therapeutic activit",)),
    ("29888", "Arthroscopically aided ACL repair/reconstruction", ("acl reconstruction",)),
    ("29881", "Knee arthroscopy with meniscectomy", ("meniscectomy",)),
    ("29882", "Knee arthroscopy with meniscus repair", ("meniscus repair",)),
    ("27427", "Ligamentous reconstruction", ("ligament reconstruction",)),
    ("99203", "New-patient orthopedic evaluation", ("orthopedic consultation",)),
    ("99204", "New-patient orthopedic evaluation", ("orthopedic specialist evaluation",)),
)

ICD10_LOOKUP: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("S83.511A", "Sprain of anterior cruciate ligament of right knee", ("acl tear", "anterior cruciate ligament tear")),
    ("S83.2", "Tear of current injury of meniscus", ("meniscus tear", "meniscal tear")),
)


def suggest_cpt(description: str) -> CodeSuggestion | None:
    """Return one local CPT suggestion for a clearly matching service description."""
    normalized = description.casefold()
    for code, label, phrases in CPT_LOOKUP:
        if any(phrase in normalized for phrase in phrases):
            return CodeSuggestion(code=code, system="CPT", description=label)
    return None


def suggest_icd10(diagnosis: str | None) -> list[CodeSuggestion]:
    """Suggest ICD-10 candidates only from an explicitly documented diagnosis."""
    if not diagnosis:
        return []
    normalized = diagnosis.casefold()
    return [
        CodeSuggestion(code=code, system="ICD-10", description=label)
        for code, label, phrases in ICD10_LOOKUP
        if any(phrase in normalized for phrase in phrases)
    ]
