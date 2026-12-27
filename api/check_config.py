"""Local setup diagnostics. Never echo credentials or database error details."""

import sys

import psycopg
from app.config import Settings
from app.domain.contracts import Problem
from app.providers.sarvam import units
from app.storage.db import Store
from psycopg.conninfo import conninfo_to_dict


def issues(cfg, live=False):
    if cfg.environment != "development":
        yield "Use APP_ENV=development for local practice."
    if not cfg.url:
        yield "Set SUPABASE_URL to the HTTPS project origin."
    if not cfg.public_key:
        yield "Set SUPABASE_PUBLISHABLE_KEY."
    try:
        params = conninfo_to_dict(cfg.database)
    except psycopg.Error:
        params = {}
    role = params.get("user", "").split(".")[0]
    if not params.get("host") or role != "pramaan_dev_app":
        yield "Set DATABASE_URL to the direct or session pooler URL for pramaan_dev_app."
    if params.get("sslmode") not in {"require", "verify-ca", "verify-full"}:
        yield "Use sslmode=require or certificate verification in DATABASE_URL."
    if live and not cfg.sarvam_key:
        yield "Set SARVAM_API_KEY to enable live practice."
    for service in ("105b", "prism", "bulbul", "saaras", "document"):
        bound = getattr(cfg, f"practice_{service}_bound")
        if bound or (live and service == "105b"):
            try:
                units(bound)
            except Problem:
                yield f"Set PRACTICE_MAX_{service.upper()} to a verified positive cost."


def check_storage(cfg):
    with Store(cfg).connection() as db:
        db.execute("select voice_consent_granted from sessions limit 0")
        db.execute("select extracted_blocks from sources limit 0")
        db.execute("select attempt_kind from attempts limit 0")


def main():
    try:
        cfg = Settings.load()
    except ValueError:
        sys.exit("Check SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY and APP_ENV.")
    errors = list(issues(cfg, "--live" in sys.argv))
    if errors:
        sys.exit("\n".join(errors))
    print(
        "Settings format OK. Google login, provider keys and credit balance untested."
    )
    if "--database" in sys.argv:
        try:
            check_storage(cfg)
        except Problem:
            sys.exit("Database check failed. Verify the URL, role and migrations.")
        print("Connected as the development role and checked the practice tables.")


if __name__ == "__main__":
    main()
