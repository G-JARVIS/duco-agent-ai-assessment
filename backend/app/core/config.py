"""Environment-backed application settings."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """Runtime settings; secrets and deployment-specific values come from the environment."""

    database_path: Path
    insurer_config_path: Path
    cors_origins: tuple[str, ...]
    log_level: str
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash"
    gemini_vision_enabled: bool = False
    patient_config_path: Path = field(
        default_factory=lambda: BACKEND_ROOT / "app" / "mock_insurers" / "patients.json"
    )

    @classmethod
    def from_environment(cls) -> "Settings":
        origins = os.getenv(
            "DUCO_CORS_ORIGINS",
            "http://localhost:3000,http://localhost:5173,http://127.0.0.1:5173",
        )
        return cls(
            database_path=Path(
                os.getenv(
                    "DUCO_DATABASE_PATH",
                    str(BACKEND_ROOT / "data" / "duco-agent.sqlite3"),
                )
            ).expanduser(),
            insurer_config_path=Path(
                os.getenv(
                    "DUCO_INSURER_CONFIG",
                    str(BACKEND_ROOT / "app" / "mock_insurers" / "policies.json"),
                )
            ).expanduser(),
            patient_config_path=Path(
                os.getenv(
                    "DUCO_PATIENTS_CONFIG",
                    str(BACKEND_ROOT / "app" / "mock_insurers" / "patients.json"),
                )
            ).expanduser(),
            cors_origins=tuple(
                origin.strip() for origin in origins.split(",") if origin.strip()
            ),
            log_level=os.getenv("DUCO_LOG_LEVEL", "INFO").upper(),
            gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash"),
            gemini_vision_enabled=(
                os.getenv("DUCO_ENABLE_GEMINI_VISION", "").casefold()
                in {"true", "1", "yes"}
            ),
        )
