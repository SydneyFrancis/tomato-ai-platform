from unittest.mock import AsyncMock

from app.deps import get_store, get_users
from app.main import app


def test_create_prompt(admin_client, mock_store):
    mock_store.create_prompt = AsyncMock(return_value={
        "prompt_id": "translate", "name": "Translation", "version": 1,
        "template": "Translate: {{text}}",
    })
    resp = admin_client.post("/api/prompts", json={
        "prompt_id": "translate", "name": "Translation", "template": "Translate: {{text}}",
    })
    assert resp.status_code == 200
    assert resp.json()["prompt_id"] == "translate"


def test_list_prompts(admin_client, mock_store):
    mock_store.list_prompts = AsyncMock(return_value=[
        {"prompt_id": "translate", "name": "Translation", "version": 1, "created_at": "2026-12-25"},
    ])
    resp = admin_client.get("/api/prompts")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


def test_get_prompt(admin_client, mock_store):
    mock_store.get_prompt = AsyncMock(return_value={
        "prompt_id": "translate", "name": "Translation", "version": 1,
        "template": "Translate: {{text}}", "versions": [1],
    })
    resp = admin_client.get("/api/prompts/translate")
    assert resp.status_code == 200
    assert resp.json()["prompt_id"] == "translate"


def test_get_prompt_not_found(admin_client, mock_store):
    mock_store.get_prompt = AsyncMock(return_value=None)
    resp = admin_client.get("/api/prompts/nonexistent")
    assert resp.status_code == 404


def test_update_prompt(admin_client, mock_store):
    mock_store.update_prompt = AsyncMock(return_value={
        "prompt_id": "translate", "name": "Translation", "version": 2,
        "template": "Translate to {{lang}}: {{text}}",
    })
    resp = admin_client.put("/api/prompts/translate", json={"template": "Translate to {{lang}}: {{text}}"})
    assert resp.status_code == 200
    assert resp.json()["version"] == 2


def test_create_dataset(admin_client, mock_store):
    mock_store.create_dataset = AsyncMock(return_value={
        "dataset_id": "ds1", "name": "Test eval", "prompt_id": "translate", "case_count": 2,
    })
    resp = admin_client.post("/api/datasets", json={
        "dataset_id": "ds1", "name": "Test eval", "prompt_id": "translate",
        "cases": [
            {"variables": {"text": "hello"}, "expected": "hola"},
            {"variables": {"text": "bye"}, "expected": "adiós"},
        ],
    })
    assert resp.status_code == 200
    assert resp.json()["case_count"] == 2


def test_list_datasets(admin_client, mock_store):
    mock_store.list_datasets = AsyncMock(return_value=[
        {"dataset_id": "ds1", "name": "Test eval", "prompt_id": "translate", "case_count": 2},
    ])
    resp = admin_client.get("/api/datasets")
    assert resp.status_code == 200
    assert len(resp.json()) == 1
