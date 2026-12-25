from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app.config import settings
from app.core import crypto


@pytest.fixture()
def production_env(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(settings, "jwt_secret", "strong-production-jwt-secret-value")
    monkeypatch.setattr(
        settings, "oauth_state_secret", "distinct-oauth-state-secret-long-enough"
    )
    monkeypatch.setattr(settings, "token_encryption_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "backend_url", "https://api.real-example.org")
    monkeypatch.setattr(settings, "frontend_url", "https://app.real-example.org")
    for name in (
        "meta_redirect_uri",
        "instagram_redirect_uri",
        "pinterest_redirect_uri",
        "threads_redirect_uri",
    ):
        monkeypatch.setattr(settings, name, None)
    crypto.reset_cache()
    try:
        yield
    finally:
        crypto.reset_cache()


def test_production_missing_database_url_fails_fast(production_env, monkeypatch):
    monkeypatch.setattr(settings, "database_url", "")
    with pytest.raises(RuntimeError, match="DATABASE_URL is required in production"):
        settings.validate_production_config()


@pytest.mark.parametrize(
    "url",
    [
        "sqlite:///./social_saas.db",
        "sqlite:///:memory:",
        "sqlite+pysqlite:///./local.db",
        "  SQLITE:///./local.db  ",
    ],
)
def test_production_rejects_sqlite_urls(production_env, monkeypatch, url):
    monkeypatch.setattr(settings, "database_url", url)
    with pytest.raises(RuntimeError, match="SQLite is not allowed in production"):
        settings.validate_production_config()


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user:pass@ep-example.neon.tech/neondb",
        "postgres://user:pass@ep-example.neon.tech/neondb",
        "postgresql+psycopg://user:pass@ep-example.neon.tech/neondb",
        "postgresql+psycopg2://user:pass@ep-example.neon.tech/neondb",
        "POSTGRESQL://user:pass@ep-example.neon.tech/neondb",
    ],
)
def test_production_accepts_supported_postgresql_urls(production_env, monkeypatch, url):
    monkeypatch.setattr(settings, "database_url", url)
    settings.validate_production_config()


def test_production_rejects_unsupported_database_scheme(production_env, monkeypatch):
    monkeypatch.setattr(settings, "database_url", "mysql://user:pass@host/db")
    with pytest.raises(RuntimeError, match="DATABASE_URL must be a PostgreSQL URL"):
        settings.validate_production_config()


def test_render_signal_alone_rejects_sqlite(monkeypatch):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setattr(settings, "database_url", "sqlite:///./social_saas.db")
    assert settings.is_production is True
    with pytest.raises(RuntimeError, match="SQLite is not allowed in production"):
        settings.validate_production_config()


@pytest.mark.parametrize("url", ["sqlite:///./social_saas.db", ""])
def test_local_development_allows_sqlite_and_missing_url(monkeypatch, url):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(settings, "database_url", url)
    assert settings.is_production is False
    settings.validate_production_config()
