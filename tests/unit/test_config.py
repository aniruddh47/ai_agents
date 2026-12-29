from backend.core.config import (
    DatabaseSettings,
    Settings,
    get_database_settings,
    get_model_catalog,
)
from backend.core.exceptions import ConfigurationError


def test_configured_profiles_are_approved():
    catalog = get_model_catalog()
    assert set(catalog.profiles) == {"haiku", "sonnet", "opus", "groq"}
    assert all(profile.model_id in catalog.approved_models for profile in catalog.profiles.values())


def test_sqlite_is_default_and_empty_postgres_password_is_unset():
    assert Settings(database_backend="sqlite").database_backend == "sqlite"
    assert Settings(database_password="").database_password is None


def test_required_postgres_rejects_sqlite_configuration():
    settings = Settings(mantis_require_postgres=True, database_backend="sqlite")

    try:
        settings.validate_database_requirement()
    except ConfigurationError as exc:
        assert "DATABASE_BACKEND" in str(exc)
    else:
        raise AssertionError("PostgreSQL requirement did not reject SQLite")


def test_database_environment_values_override_defaults(monkeypatch):
    monkeypatch.setenv("DATABASE_SYNCHRONIZATION", "true")
    monkeypatch.setenv("DB_TYPE", "postgres")
    monkeypatch.setenv("DB_HOST", "db.example.test")
    monkeypatch.setenv("DB_NAME", "mantis_test")
    monkeypatch.setenv("DB_USER", "mantis_test_user")
    monkeypatch.setenv("DB_SCHEMA", "mantis_test_schema")
    monkeypatch.setenv("DB_PASS", "test-password")
    monkeypatch.setenv("DB_PORT", "5544")
    get_database_settings.cache_clear()
    try:
        config = get_database_settings()
    finally:
        get_database_settings.cache_clear()

    assert config.synchronization is True
    assert config.backend == "postgresql"
    assert config.host == "db.example.test"
    assert config.database == "mantis_test"
    assert config.user == "mantis_test_user"
    assert config.database_schema == "mantis_test_schema"
    assert config.port == 5544
    assert config.password is not None
    assert config.password.get_secret_value() == "test-password"
    assert "test-password" not in repr(config)


def test_empty_database_password_is_treated_as_missing(monkeypatch):
    monkeypatch.setenv("DB_PASS", "")
    settings = DatabaseSettings()

    assert settings.password is None


def test_application_port_is_configurable(monkeypatch):
    monkeypatch.setenv("PORT", "8123")
    assert Settings().port == 8123
