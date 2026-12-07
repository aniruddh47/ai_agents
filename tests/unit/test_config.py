from backend.core.config import get_model_catalog


def test_configured_profiles_are_approved():
    catalog = get_model_catalog()
    assert set(catalog.profiles) == {"general", "coding", "reasoning", "planning"}
    assert all(profile.model_id in catalog.approved_models for profile in catalog.profiles.values())

