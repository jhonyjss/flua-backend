"""The voice chat's text model is the server's, with reasoning off (gpt-4o-mini shuts down on 2027-01-14)."""
import json

import httpx
import pytest


def _reply(request: httpx.Request, sent: list) -> httpx.Response:
    sent.append(json.loads(request.content))
    return httpx.Response(200, json={"output": [{"type": "message", "content": [
        {"type": "output_text", "text": "Hi! How are you today?"},
    ]}]})


def test_voice_chat_uses_the_server_model_not_the_clients(client, auth_headers, mock_transport, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "openai_api_key", "simulated")
    sent: list = []
    mock_transport(lambda request: _reply(request, sent))
    res = client.post("/api/voice/chat", headers=auth_headers, json={
        "messages": [{"role": "user", "content": "Hello"}], "model": "gpt-4o-mini",
    })
    assert res.status_code == 200 and res.json()["reply"] == "Hi! How are you today?"
    body, = sent
    assert body["model"] == get_settings().openai_voice_model == "gpt-6-luna"
    assert body["reasoning"] == {"effort": "none"}


def test_a_gpt4_model_gets_no_reasoning_field(client, auth_headers, mock_transport, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "openai_api_key", "simulated")
    monkeypatch.setattr(get_settings(), "openai_voice_model", "gpt-4.1-mini")
    sent: list = []
    mock_transport(lambda request: _reply(request, sent))
    assert client.post("/api/voice/chat", headers=auth_headers, json={
        "messages": [{"role": "user", "content": "Hello"}],
    }).status_code == 200
    assert "reasoning" not in sent[0]


@pytest.mark.parametrize(("model", "effort", "sends"), [
    ("gpt-6-luna", "none", True), ("gpt-6-luna", "low", False), ("gpt-6-luna", "", False), ("gpt-4.1-mini", "low", True),
])
def test_a_model_that_reasons_gets_no_temperature(client, auth_headers, mock_transport, monkeypatch, model, effort, sends):
    # OpenAI refuses a temperature when the model reasons; an empty effort leaves the model's own, "medium".
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "openai_voice_model", model)
    monkeypatch.setattr(get_settings(), "openai_text_reasoning_effort", effort)
    sent: list = []
    mock_transport(lambda request: _reply(request, sent))
    assert client.post("/api/voice/chat", headers=auth_headers, json={
        "messages": [{"role": "user", "content": "Hello"}],
    }).status_code == 200
    assert ("temperature" in sent[0]) == sends
