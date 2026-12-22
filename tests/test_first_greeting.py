from unittest.mock import AsyncMock

import pytest

from app.routers import first_greeting as voice

WAV = b"RIFF1234WAVE" + bytes(64)
URL = "/api/first-conversation/greeting/welcome.wav"


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(voice, "_cache", {})
    monkeypatch.setattr(voice, "_retry_after", {})
    monkeypatch.setattr(voice.get_settings(), "first_conversation_enabled", True)


def test_only_fixed_lines_and_one_render(client, monkeypatch):
    render = AsyncMock(return_value=WAV)
    monkeypatch.setattr(voice.plantao_audio, "_kore", render)
    assert client.get(URL.replace("welcome", "other")).status_code == 422
    assert client.get(URL + "?text=ignored").content == WAV
    assert client.get(URL).content == WAV
    render.assert_awaited_once_with(voice._LINES["welcome"], "Brazilian Portuguese")
    assert client.get(URL.replace("welcome", "goal")).content == WAV
    monkeypatch.setattr(voice.get_settings(), "first_conversation_enabled", False)
    assert client.get(URL).status_code == 404
    assert render.await_count == 2


def test_failed_generation_is_bounded(client, monkeypatch):
    render = AsyncMock(return_value=b"not a wav")
    monkeypatch.setattr(voice.plantao_audio, "_kore", render)
    assert client.get(URL).status_code == 503
    assert client.get(URL).status_code == 503
    assert render.await_count == 1
