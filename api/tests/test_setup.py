from dataclasses import replace
from shutil import copytree

from app.config import Settings
from check_config import issues

import pramaan


def test_local_files_preserve_credentials(tmp_path, monkeypatch):
    api = tmp_path / "api"
    copytree(pramaan.API / "migrations", api / "migrations")
    (api / ".env.example").write_text("SARVAM_API_KEY=\n")
    monkeypatch.setattr(pramaan, "API", api)
    monkeypatch.setattr(pramaan, "ROOT", tmp_path)
    monkeypatch.setenv("PRAMAAN_ENV_FILE", "external.env")
    pramaan.prepare_files()
    assert not (api / ".env").exists()
    monkeypatch.delenv("PRAMAAN_ENV_FILE")
    pramaan.prepare_files()
    assert (api / ".env").read_bytes() == (api / ".env.example").read_bytes()
    (api / ".env").write_text("private-marker")
    pramaan.prepare_files()
    assert (api / ".env").read_text() == "private-marker"
    assert "private-marker" not in (tmp_path / ".local/supabase.sql").read_text()


def test_settings_check_keeps_private_values_out_of_errors():
    cfg = Settings(
        "https://test.supabase.co",
        "sb_publishable_fake",
        "postgresql://pramaan_dev_app.test@pool.example/postgres?sslmode=require",
    )
    assert not list(issues(cfg))
    assert len(list(issues(cfg, live=True))) == 2
    live = replace(cfg, sarvam_key="synthetic", practice_105b_bound="0.01")
    assert not list(issues(live, live=True))
    for bad in ("private-marker", "postgresql://postgres:private-marker@host/db"):
        errors = list(issues(replace(live, database=bad, practice_prism_bound="0")))
        assert len(errors) == 3
        assert "private-marker" not in str(errors)
