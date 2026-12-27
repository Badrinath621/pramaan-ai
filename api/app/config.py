import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True, repr=False)
class Settings:
    url: str
    public_key: str
    database: str
    environment: str = "development"
    sarvam_key: str = ""
    operator: str = ""
    probes: bool = False
    bounds: dict[str, str] = field(default_factory=dict)
    practice_105b_bound: str = ""
    practice_prism_bound: str = ""
    practice_bulbul_bound: str = ""
    practice_saaras_bound: str = ""
    practice_document_bound: str = ""

    def __post_init__(self):
        if self.environment not in ("development", "production"):
            raise ValueError("APP_ENV must be development or production")
        if self.url:
            parts = urlsplit(self.url)
            if (
                parts.scheme != "https"
                or not parts.hostname
                or parts.netloc != parts.hostname
                or parts.path
                or parts.query
                or parts.fragment
            ):
                raise ValueError("Use the HTTPS Supabase project origin")
        if self.public_key and not self.public_key.startswith("sb_publishable_"):
            raise ValueError("Use a Supabase publishable key")

    @property
    def schema(self):
        return "pramaan_dev" if self.environment == "development" else "pramaan_prod"

    @property
    def ready(self):
        return bool(self.url and self.public_key and self.database)

    @classmethod
    def load(cls):
        load_dotenv(os.getenv("PRAMAAN_ENV_FILE") or ROOT / ".env", interpolate=False)
        return cls(
            os.getenv("SUPABASE_URL", "").strip().rstrip("/"),
            os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip(),
            os.getenv("DATABASE_URL", "").strip(),
            os.getenv("APP_ENV", "development"),
            os.getenv("SARVAM_API_KEY", "").strip(),
            os.getenv("PROBE_USER_ID", "").strip(),
            os.getenv("SARVAM_PROBES_ENABLED") == "true",
            {
                k: os.getenv("PROBE_MAX_" + k.upper(), "")
                for k in ("105b", "bulbul", "saaras", "document", "prism")
            },
            os.getenv("PRACTICE_MAX_105B", "").strip(),
            os.getenv("PRACTICE_MAX_PRISM", "").strip(),
            os.getenv("PRACTICE_MAX_BULBUL", "").strip(),
            os.getenv("PRACTICE_MAX_SAARAS", "").strip(),
            os.getenv("PRACTICE_MAX_DOCUMENT", "").strip(),
        )
