import json
import os
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from syllabus_server import ai, grader
from syllabus_server.app import create_app
from syllabus_server.db import connect


RESULT = {"verdict": "pass", "criteria": [], "feedback": "Верно.", "fixes": ""}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SYLLABUS_DATA_DIR", str(tmp_path))
    return TestClient(create_app(connect(tmp_path / "test.sqlite3")), base_url="http://127.0.0.1:5173")


def test_model_selection_and_key_stay_on_server(client, tmp_path):
    assert client.get("/api/ai/settings").json()["provider"] == "claude"
    body = {"provider": "api", "base_url": "https://models.example/v1", "model": "example-model", "api_key": "test-secret"}
    response = client.put("/api/ai/settings", json=body, headers={"Origin": "http://127.0.0.1:5173"})
    assert response.status_code == 200
    assert response.json()["has_api_key"] and response.json()["ready"]
    assert "test-secret" not in response.text
    assert "test-secret" not in (tmp_path / "ai-settings.json").read_text(encoding="utf-8")
    if os.name != "nt":
        assert (tmp_path / "ai-settings.json").stat().st_mode & 0o077 == 0
    assert client.put("/api/ai/settings", json={"provider": "codex"}).status_code == 200
    assert client.get("/api/ai/settings").json()["provider"] == "codex"
    result = client.put("/api/ai/settings", json={**body, "api_key": None, "model": "another-model"})
    assert result.json()["has_api_key"]
    assert client.put("/api/ai/settings", json={**body, "base_url": "https://other.example/v1", "api_key": None}).status_code == 400
    cleared = client.put("/api/ai/settings", json={**body, "api_key": ""}).json()
    assert not cleared["has_api_key"] and not cleared["ready"]


def test_other_origins_cannot_change_model_or_trigger_a_check(client):
    headers = {"Origin": "http://example.com"}
    assert client.put("/api/ai/settings", headers=headers, json={"provider": "codex"}).status_code == 403
    assert client.post("/api/ai/test", headers=headers).status_code == 403
    assert client.put("/api/ai/settings", json={
        "provider": "api", "base_url": "http://models.example:8000/v1", "model": "sample", "api_key": "test-key",
    }).status_code == 400


def test_active_model_grades_answers_through_the_configured_api(client, monkeypatch):
    requests = []

    def complete(request, timeout):
        requests.append((request, json.loads(request.data)))
        return BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(RESULT)}}]}).encode())

    monkeypatch.setattr(ai, "build_opener", lambda handler: SimpleNamespace(open=complete))
    response = client.put("/api/ai/settings", json={
        "provider": "api", "base_url": "https://models.example/v1", "model": "sample", "api_key": "test-key",
    })
    assert response.status_code == 200
    assert client.post("/api/ai/test").json() == {"ok": True}
    response = client.post("/api/grade", json={
        "scope": "intro1.what.1", "item_id": "open", "question": "Что проверяем?",
        "rubric": ["Ответ по делу"], "answer": "Работу преподавателя", "confidence": None,
    })
    assert response.status_code == 200
    assert response.json()["verdict"] == "pass"
    assert response.json()["attempt"] == 1
    assert len(requests) == 2
    request, data = requests[-1]
    assert request.full_url == "https://models.example/v1/chat/completions"
    assert request.get_header("Authorization") == "Bearer test-key"
    assert data["model"] == "sample"
    assert "Работу преподавателя" in data["messages"][1]["content"]


def test_codex_uses_isolated_noninteractive_cli(client, monkeypatch):
    monkeypatch.setattr(ai, "find_codex", lambda: "codex-test")
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-key")

    def run(args, **kwargs):
        assert args[0] == "codex-test"
        assert args[args.index("--sandbox") + 1] == "read-only"
        assert args[args.index("--ask-for-approval") + 1] == "never"
        assert "shell_tool" in args and "mcp_servers={}" in args and "--ephemeral" in args
        assert "OPENAI_API_KEY" not in kwargs["env"]
        assert "два плюс два" in kwargs["input"]
        Path(args[args.index("--output-last-message") + 1]).write_text(json.dumps(RESULT), encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(ai.subprocess, "run", run)
    assert client.put("/api/ai/settings", json={"provider": "codex"}).json()["ready"]
    assert client.post("/api/ai/test").status_code == 200


def test_default_keeps_claude_and_invalid_model_output_is_rejected(client, monkeypatch):
    monkeypatch.setattr(grader, "find_exe", lambda: "claude-test")
    monkeypatch.setattr(grader, "run_stream", lambda *args: {"structured_output": RESULT})
    assert client.post("/api/ai/test").status_code == 200
    monkeypatch.setattr(grader, "run_stream", lambda *args: {"structured_output": {"verdict": "unknown"}})
    assert client.post("/api/ai/test").status_code == 503
