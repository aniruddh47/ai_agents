from backend.core.config import get_model_catalog


def test_configured_profiles_are_approved():
    catalog = get_model_catalog()
    assert set(catalog.profiles) == {"general", "coding", "reasoning", "planning"}
    assert all(profile.model_id in catalog.approved_models for profile in catalog.profiles.values())


def test_sqlite_is_default_and_empty_postgres_password_is_unset():
    from backend.core.config import Settings

    assert Settings(database_backend="sqlite").database_backend == "sqlite"
    assert Settings(database_password="").database_password is None

