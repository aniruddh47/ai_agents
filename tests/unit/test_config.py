from backend.core.config import get_model_catalog


def test_configured_profiles_are_approved():
    catalog = get_model_catalog()
    assert set(catalog.profiles) == {"general", "coding", "reasoning", "planning"}
    assert all(profile.model_id in catalog.approved_models for profile in catalog.profiles.values())

from backend.core.config import DatabaseSettings, Settings, get_database_settings


def test_database_synchronization_config_is_enabled(monkeypatch):
    monkeypatch.setenv("DATABASE_SYNCHRONIZATION", "true")
    get_database_settings.cache_clear()
    config = get_database_settings()
    get_database_settings.cache_clear()
    assert config.synchronization is True
    assert config.backend == "postgresql"
    assert Settings(database_synchronization=False).database_synchronization is False


def test_database_environment_values_override_yaml(monkeypatch):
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
    assert config.password.get_secret_value() == "test-password"
    assert "test-password" not in repr(config)


def test_empty_database_password_is_treated_as_missing(monkeypatch):
    monkeypatch.setenv("DB_PASS", "")
    settings = DatabaseSettings()

    assert settings.password is None
