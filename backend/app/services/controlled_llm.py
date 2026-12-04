"""Guarded Gemini service for non-financial document review metadata."""

from __future__ import annotations

import logging
import re

import httpx
from google.genai.errors import APIError
from pydantic import BaseModel, Field, ValidationError

from app.core.config import Settings
from app.models.documents import UserQueryIntents

logger = logging.getLogger(__name__)


class ExtractionReview(BaseModel):
    """Non-authoritative, non-financial summary constrained to source fields."""

    summary: str = Field(max_length=500)
    review_flags: list[str] = Field(default_factory=list, max_length=10)


def _query_intents_from_rules(text: str) -> UserQueryIntents:
    known_names = (
        "UnitedHealthcare",
        "Blue Cross",
        "Blue Shield",
        "Aetna",
        "Cigna",
        "Humana",
        "Medicare",
        "Medicaid",
    )
    name_matches: list[tuple[int, str]] = []
    for pattern, formatter in (
        (r"\binsurer\s*([12])\b", lambda match: f"Insurer {match.group(1)}"),
        (r"\bplan\s+([ab])\b", lambda match: f"Plan {match.group(1).upper()}"),
    ):
        name_matches.extend(
            (match.start(), formatter(match))
            for match in re.finditer(pattern, text, re.I)
        )
    for name in known_names:
        name_matches.extend(
            (match.start(), name)
            for match in re.finditer(re.escape(name), text, re.I)
        )
    insurer_names = list(
        dict.fromkeys(match[1] for match in sorted(name_matches))
    )
    asks_which_plan_pays_first = bool(
        re.search(
            r"\b(which|who|what)\b.{0,50}\b(plan|insurer|insurance)\b.{0,40}"
            r"\b(first|primary|pays?)\b|\b(primary|first)\b.{0,40}"
            r"\b(plan|insurer|insurance)\b",
            text,
            re.I | re.S,
        )
    )
    asks_out_of_pocket_cost = bool(
        re.search(
            r"out[- ]of[- ]pocket|patient responsibility|"
            r"\bhow much\b.{0,50}\b(cost|pay|owe)\b",
            text,
            re.I,
        )
    )
    requests_pre_authorization_letters = bool(
        re.search(
            r"pre[- ]?authori[sz]ation|pre[- ]?auth|prior authori[sz]ation",
            text,
            re.I,
        )
    ) and bool(re.search(r"\bletter", text, re.I))
    both_insurers_named = (
        {"Insurer 1", "Insurer 2"}.issubset(insurer_names)
        or {"Plan A", "Plan B"}.issubset(insurer_names)
        or bool(re.search(r"\bboth insurers\b", text, re.I))
    )
    return UserQueryIntents(
        asks_which_plan_pays_first=asks_which_plan_pays_first,
        asks_out_of_pocket_cost=asks_out_of_pocket_cost,
        requests_pre_authorization_letters=requests_pre_authorization_letters,
        determine_primary_for_surgery=asks_which_plan_pays_first
        and bool(re.search(r"\b(surg(?:ery|ical)|operat(?:ed|ion))\b", text, re.I)),
        determine_primary_for_pt=asks_which_plan_pays_first
        and bool(
            re.search(
                r"\b(physical therapy|physiotherapy|physio|pt|therapy bills?)\b",
                text,
                re.I,
            )
        ),
        estimate_out_of_pocket=asks_out_of_pocket_cost,
        generate_preauth_letters_for_both_insurers=(
            requests_pre_authorization_letters and both_insurers_named
        ),
        insurer_names=list(dict.fromkeys(insurer_names)),
    )


class ControlledGeminiService:
    """Uses Gemini only for bounded document review; never computes payouts."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def review_extraction(self, metadata: dict[str, object]) -> dict[str, object] | None:
        """Return a structured model review, or None when Gemini is not configured."""

        if not self._settings.gemini_api_key:
            return None

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self._settings.gemini_api_key)
        try:
            response = client.models.generate_content(
                model=self._settings.gemini_model,
                contents=(
                    "Summarize document completeness for a human claims operator. "
                    "Use only these supplied metadata fields. Do not infer missing "
                    "values, make eligibility decisions, recommend claim outcomes, "
                    "or calculate, estimate, or discuss insurance payouts. "
                    f"Metadata: {metadata}"
                ),
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ExtractionReview,
                ),
            )
        finally:
            client.close()
        if not response.text:
            raise ValueError("Gemini returned an empty workflow review.")
        return ExtractionReview.model_validate_json(response.text).model_dump()

    def extract_user_query_intents(self, text: str) -> UserQueryIntents:
        """Classify query intent only; use deterministic rules if Gemini is unavailable."""
        fallback = _query_intents_from_rules(text)
        if not self._settings.gemini_api_key:
            return fallback

        client = None
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=self._settings.gemini_api_key)
            response = client.models.generate_content(
                model=self._settings.gemini_model,
                contents=(
                    "Classify only the user's explicit intent. Extract whether they "
                    "ask which insurance plan pays first, ask about out-of-pocket "
                    "cost, or request pre-authorization letters. Return insurer names "
                    "only when explicitly named. Do not provide advice, infer missing "
                    "facts, or calculate or return any monetary amount. "
                    f"User transcript:\n{text}"
                ),
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=UserQueryIntents,
                ),
            )
            if not response.text:
                raise ValueError("Gemini returned an empty intent response.")
            return UserQueryIntents.model_validate_json(response.text)
        except (
            APIError,
            httpx.HTTPError,
            ValidationError,
            ValueError,
            RuntimeError,
            OSError,
        ) as error:
            logger.warning(
                "Gemini intent extraction failed; using deterministic rules",
                extra={"error": str(error)},
            )
            return fallback
        finally:
            if client is not None:
                client.close()
