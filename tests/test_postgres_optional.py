import pytest
from postgres_support import require_postgres_dsn


def test_missing_configuration_is_an_explicit_skip(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_POSTGRES_DSN", raising=False)
    monkeypatch.delenv("HARNESS_TEST_POSTGRES_DSN", raising=False)
    with pytest.raises(pytest.skip.Exception, match="HARNESS_TEST_POSTGRES_DSN"):
        require_postgres_dsn(tmp_path)


def test_explicit_live_database_is_rejected_not_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_POSTGRES_DSN", "postgresql+asyncpg://localhost/app")
    monkeypatch.setenv("HARNESS_TEST_POSTGRES_DSN", "postgresql+asyncpg://localhost/app")
    with pytest.raises(ValueError, match="live service"):
        require_postgres_dsn(tmp_path)


def test_explicit_test_database_keeps_the_selected_target(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_POSTGRES_DSN", raising=False)
    monkeypatch.setenv("HARNESS_TEST_POSTGRES_DSN", "postgresql+asyncpg://localhost/dedicated_test")
    assert require_postgres_dsn(tmp_path).endswith("/dedicated_test")
