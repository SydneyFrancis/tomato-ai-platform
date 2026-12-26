import pytest
from pydantic import ValidationError

from app.config import Settings


@pytest.mark.parametrize("name", ["TOMATO_INTERNAL_TOKEN", "TOMATO_DATABASE_URL"])
def test_no_start_without_its_secrets(monkeypatch, name):
    monkeypatch.setenv(name, "")
    with pytest.raises(ValidationError):
        Settings()
