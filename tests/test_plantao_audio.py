import base64
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app.services import plantao_audio as audio

USER = "00000000-0000-0000-0000-000000000001"
SESSION = "99999999-0000-0000-0000-000000000001"
PHRASE = "Yesterday I bought a ticket."
PATH = "/api/plantao/correction-audio"
WAV = b"RIFF1234WAVE" + bytes(64)


def body():
    return {"natural": PHRASE, "audioToken": audio.issue_audio_token(USER, SESSION, PHRASE)}


@pytest.mark.parametrize("provider", ["gemini", "openai"])
def test_uses_actual_voice(client, auth_headers, mock_transport, monkeypatch, provider):
    monkeypatch.setattr(audio.get_settings(), "gemini_api_key", "simulated")
    lookup = AsyncMock(return_value={"provider": provider})
    monkeypatch.setattr(audio.db, "select_one", lookup)
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        if provider == "openai":
            return httpx.Response(200, content=WAV)
        return httpx.Response(200, json={"steps": [{"type": "model_output", "content": [
            {"type": "audio", "data": base64.b64encode(WAV).decode()}
        ]}]})

    mock_transport(handler)
    result = client.post(PATH, headers=auth_headers, json=body())
    assert result.status_code == 200
    assert result.headers["cache-control"] == "private, no-store"
    assert base64.b64decode(result.json()["audio"]) == WAV
    lookup.assert_awaited_once_with("plantao_sessions", {"user_id": USER, "session_id": SESSION})
    sent, = requests
    assert SESSION not in str(sent) and USER not in str(sent)
    if provider == "gemini":
        assert sent["input"][0]["content"][0]["text"] == PHRASE
        assert sent["generation_config"]["speech_config"] == [{"voice": audio.get_settings().gemini_live_voice}]
        assert sent["store"] is False
    else:
        assert sent["voice"] == "marin"
        assert sent["input"] == PHRASE


def test_grant_scope_and_validation(client, auth_headers, monkeypatch):
    lookup = AsyncMock()
    monkeypatch.setattr(audio.db, "select_one", lookup)
    assert client.post(PATH, json=body()).status_code == 401
    for change in [
        {"natural": "Another phrase."}, {"audioToken": audio.issue_audio_token("other", SESSION, PHRASE)},
        {"audioToken": body()["audioToken"].replace(SESSION, USER)},
    ]:
        assert client.post(PATH, headers=auth_headers, json=body() | change).status_code == 403
    for change in [{"natural": PHRASE * 8}, {"provider": "openai"}]:
        result = client.post(PATH, headers=auth_headers, json=body() | change)
        assert result.status_code == 422 and PHRASE not in result.text
    monkeypatch.setattr(audio, "TOKEN_TTL", -1)
    assert client.post(PATH, headers=auth_headers, json=body()).status_code == 403
    lookup.assert_not_awaited()


def test_missing_session_limit_and_failures(client, auth_headers, monkeypatch, mock_transport):
    request = body()
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(audio.db, "select_one", lookup)
    assert client.post(PATH, headers=auth_headers, json=request).status_code == 503
    lookup.return_value = {"provider": "openai"}
    mock_transport(lambda request: httpx.Response(200, content=PHRASE.encode()))
    result = client.post(PATH, headers=auth_headers, json=request)
    assert result.status_code == 503 and PHRASE not in result.text
    assert client.post(PATH, headers=auth_headers, json=request).status_code == 429
    assert lookup.await_count == 2
    for _ in range(5):
        assert client.post(PATH, headers=auth_headers, json={}).status_code == 422
    assert client.post(PATH, headers=auth_headers, json={}).status_code == 429
