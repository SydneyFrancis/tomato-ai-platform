import pytest
from pydantic import ValidationError

from app.config import Settings


@pytest.mark.parametrize(("name", "value"), [
    ("TOMATO_CACHE_SIMILARITY_THRESHOLD", "1.5"), ("TOMATO_CACHE_TTL_SECONDS", "0"),
])
def test_cache_settings_out_of_range_are_refused(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("name", ["TOMATO_INTERNAL_TOKEN", "TOMATO_DATABASE_URL"])
def test_no_start_without_its_secrets(monkeypatch, name):
    monkeypatch.setenv(name, "")
    with pytest.raises(ValidationError):
        Settings()
