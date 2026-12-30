"""Portuguese for English speakers, exercising the authenticated routes with synthetic providers."""
import base64
import json

import httpx
import pytest

from app.services import plantao_audio
from app.services.plantao_portuguese import portuguese_cards
from tests.test_plantao import (
    OTHER_USER,
    SESSION,
    USER_ID,
    _row,
    _session,
    _start,
    _summarize,
    _summary_backend,
)
from tests.test_plantao_audio import WAV
from tests.test_plantao_gemini import _backend, _env
from tests.test_plantao_gemini import _start as gemini_start
from tests.test_plantao_tracking import _with_table
from tests.test_session_metrics import LESSON_BODY, recording_supabase
from tests.test_users import PROFILE_ROW, make_supabase_handler

PT = {"targetLanguage": "pt", "language": "en"}
HISTORY = "/api/plantao/history"
CONTEXT = "/api/plantao/context"
QUIZ = "/api/revenuecat/wallet/challenge"
NATURAL = "Eu gosto de café."
TURNS = [{"speaker": "learner", "text": "Eu gosta de café."},
         {"speaker": "flua", "text": "Small correction. Eu gosto de café."},
         {"speaker": "learner", "text": "Eu quero pão."}]
TIP = "Use gosto with eu."
CARD = {"nextStep": "Talk about your breakfast.", "highlight": None, "corrections": [{
    "source": "spoken", "category": "grammar", "said": TURNS[0]["text"], "natural": NATURAL, "tip": TIP,
    "exercise": {"question": "Eu ___ de maçãs.", "options": ["gosta", "gosto", "gostam"], "answer": 1},
}]}
SUMMARY = {"topics": ["Breakfast"], "reached": "Expressed a preference.", "nextTopics": ["Snacks"],
           "recurringErrors": [], "pendingQuestion": None}


def test_profile_uses_same_account_and_only_updates_language(client, auth_headers, mock_transport):
    captured = {}
    row = {**PROFILE_ROW, "target_language": "pt", "explanation_language": "en"}
    mock_transport(make_supabase_handler({"profiles": [row]}, captured))
    path = "/api/users/me/profile"
    res = client.patch(path, headers=auth_headers, json={"targetLanguage": "pt", "explanationLanguage": "en"})
    assert res.status_code == 200
    assert captured["patch"] == {"target_language": "pt", "explanation_language": "en"}
    assert res.json()["targetLanguage"] == "pt" and res.json()["id"] == USER_ID
    assert client.patch(path, headers=auth_headers, json={"targetLanguage": "xx"}).status_code == 422


@pytest.mark.parametrize("target,second", [("pt", "en"), ("en", "pt")])
def test_context_and_history_isolate_target_and_owner(client, auth_headers, mock_transport, target, second):
    store = [{**_row(1), "target_language": second}, {**_row(2), "target_language": target},
             {**_row(3, user_id=OTHER_USER), "target_language": target}]
    mock_transport(_summary_backend(store))
    query = "?targetLanguage=pt" if target == "pt" else ""
    ctx = client.get(CONTEXT + query, headers=auth_headers).json()
    assert ctx["targetLanguage"] == target
    assert ctx["lastTopic"] == "Assunto 2"
    history = client.get(HISTORY + query, headers=auth_headers).json()["items"]
    assert [h["topic"] for h in history] == ["Assunto 2"]
    assert history[0]["targetLanguage"] == target


@pytest.mark.parametrize("mode", ["free", "teacher", "intensive", "review"])
@pytest.mark.parametrize("provider", ["gemini", "openai"])
def test_both_providers_teach_pt_with_english_help_and_filtered_memory(
    client, auth_headers, mock_transport, monkeypatch, provider, mode,
):
    _env(monkeypatch, GEMINI_API_KEY="test", GEMINI_PLANTAO_ALL="true")
    calls, rows = [], []
    store = [_row(1, topic="EnglishOnly"), {**_row(2, topic="Cafe"), "target_language": "pt"}]
    mock_transport(_with_table(rows, _backend(calls, store=store)))
    form = {**PT, "correctionMode": mode, "openaiOnly": provider == "openai"}
    res = gemini_start(client, auth_headers, plantao=form, language="pt")
    assert res.status_code == 200
    assert rows[0]["target_language"] == "pt" and rows[0]["language"] == "en"
    if provider == "openai":
        prompt = _session(calls)["instructions"]
    else:
        setup_body = json.loads(dict(calls)["google"].content)["bidiGenerateContentSetup"]
        parts = setup_body["systemInstruction"]["parts"]
        assert "native Brazilian accent" in parts[-1]["text"]
        prompt = parts[0]["text"]
    assert "Guide in English" in prompt and "Teach Brazilian Portuguese" in prompt
    assert "Cafe" in prompt and "EnglishOnly" not in prompt
    assert ("Save corrections for the final review" in prompt) == (mode == "review")


def test_immersion_and_legacy_reconnect_without_target(client, auth_headers, mock_transport):
    rows, calls = [], []
    mock_transport(_with_table(rows, _backend(calls)))
    assert _start(client, auth_headers, targetLanguage="pt", language="pt").status_code == 200
    assert "Speak Brazilian Portuguese" in _session(calls)["instructions"]
    calls.clear()
    for form in [{"targetLanguage": "en"}, {"resume": True}, {"openaiOnly": True}]:
        res = _start(client, auth_headers, **form)
        assert res.status_code == 422
        assert res.json()["detail"]["code"] == "plantao_target_mismatch"
    assert not calls


def test_invalid_target_is_not_echoed_or_routed_to_other_voice_modes(client, auth_headers):
    for body in [{"mode": "lesson", "language": "pt"},
                 {"mode": "plantao", "language": "en", "plantao": {
                     **PT, "topic": "sensitive", "sessionId": SESSION, "level": "basic",
                 }}]:
        res = client.post("/api/realtime/session", headers=auth_headers, json={**body, "studentName": "SensitiveName"})
        assert res.status_code == 422 and "sensitive" not in res.text.lower()
        assert "no-store" in res.headers["cache-control"]
    for path in [HISTORY, CONTEXT]:
        assert client.get(path + "?targetLanguage=xx", headers=auth_headers).status_code == 422


@pytest.mark.parametrize("source", ["spoken", "review"])
def test_summary_review_and_signed_audio_portuguese(client, auth_headers, mock_transport, monkeypatch, source):
    monkeypatch.setattr(plantao_audio.get_settings(), "gemini_api_key", "simulated")
    calls, store = [], []
    trace = [{"session_id": SESSION, "user_id": USER_ID, "target_language": "pt", "provider": "openai"}]
    card = {**CARD, "corrections": [{**CARD["corrections"][0], "source": source}]}
    fallback = _with_table(trace, _summary_backend(store, calls=calls, model_says={**SUMMARY, "assessment": card}))

    def handler(request):
        # An OpenAI fallback session's clip is voiced in Kore (Gemini): OpenAI's speech endpoint shuts down on 2027-01-06.
        if request.url.path.endswith("/interactions"):
            part = json.loads(request.content)["input"][0]["content"][0]
            assert part["text"] == NATURAL and "Brazilian Portuguese" in part["annotations"][0]["style"]
            return httpx.Response(200, json={"steps": [{"type": "model_output", "content": [
                {"type": "audio", "data": base64.b64encode(WAV).decode()}
            ]}]})
        return fallback(request)

    mock_transport(handler)
    turns = TURNS if source == "spoken" else [TURNS[0], TURNS[2]]
    result = _summarize(client, auth_headers, **PT, includeAssessment=True, turns=turns)
    assert result.status_code == 200
    prompt = dict(calls)["summary"]["input"][0]["content"]
    assert "Write concise English notes" in prompt and "tips and nextStep in English" in prompt
    correction = result.json()["assessment"]["corrections"][0]
    assert correction["tip"] == TIP and correction["exercise"]["answer"] == 1
    assert plantao_audio.authorized_session(OTHER_USER, correction["audioToken"], NATURAL) is None
    clip = client.post("/api/plantao/correction-audio", headers=auth_headers,
                       json={"audioToken": correction["audioToken"], "natural": NATURAL})
    assert clip.status_code == 200
    assert store[0]["target_language"] == "pt" and NATURAL not in json.dumps(store, ensure_ascii=False)
    assert _summarize(client, auth_headers).status_code == 422


@pytest.mark.parametrize("trace", [[], [{"user_id": OTHER_USER, "target_language": "pt", "session_id": SESSION}],
                                   [{"user_id": USER_ID, "target_language": "en", "session_id": SESSION}]])
def test_portuguese_summary_requires_own_matching_trace(client, auth_headers, mock_transport, trace):
    calls, store = [], []
    mock_transport(_with_table(trace, _summary_backend(store, calls=calls)))
    res = _summarize(client, auth_headers, **PT)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "unknown_session"
    assert not calls and not store


def test_metrics_pt_only_for_plantao(client, auth_headers, mock_transport):
    writes = []
    mock_transport(recording_supabase(writes))
    for mode, status in [("plantao", 201), ("lesson", 422)]:
        res = client.post("/api/realtime/session-metrics", headers=auth_headers,
                          json={**LESSON_BODY, "language": "pt", "mode": mode})
        assert res.status_code == status
    assert len(writes) == 1 and writes[0]["row"]["language"] == "pt"


def test_pt_challenge_owner_and_server_key(client, auth_headers, monkeypatch):
    from app.services import plantao_purchases as purchases

    monkeypatch.setattr(purchases.plantao_wallet, "enabled", lambda: True)
    cards = {item["prompt"]: item for item in portuguese_cards()}
    assert len(cards) == 20 and all(item["sentence"].count("___") == 1 for item in cards.values())
    pending = []

    async def serve(name, params):
        assert name == "plantao_wallet_challenge" and params["p_user_id"] == USER_ID
        if not pending:
            for q in params["p_candidate"]:
                original = cards[q["prompt"]]
                assert q["options"][q["correct"]] == original["options"][0]
                pending.append({k: q[k] for k in ("prompt", "sentence", "options")})
        return {"id": SESSION, "questions": pending}

    monkeypatch.setattr(purchases, "_call", serve)
    assert client.post(QUIZ + "?targetLanguage=xx", headers=auth_headers).status_code == 422
    for query in ["?targetLanguage=pt", ""]:
        res = client.post(QUIZ + query, headers=auth_headers)
        assert res.status_code == 200 and res.json()["targetLanguage"] == "pt"
        assert len(res.json()["questions"]) == 5 and "correct" not in res.text


@pytest.mark.parametrize("failed_trace", [True, False])
def test_pt_wallet_fallback_and_trace_failure_release(
    client, auth_headers, mock_transport, monkeypatch, failed_trace,
):
    from cryptography.fernet import Fernet

    from tests.test_plantao_wallet import kinds, setup

    _env(monkeypatch, PLANTAO_MEDIA_KEY=Fernet.generate_key().decode(),
         PLANTAO_WALLET_LAUNCH_AT="2026-01-01T00:00:00Z", PLANTAO_WALLET_ENABLED="true",
         GEMINI_API_KEY="test", GEMINI_PLANTAO_ALL="true")

    def tracking(handler):
        def backend(request):
            if failed_trace and request.method == "POST" and request.url.path.endswith("/plantao_sessions"):
                return httpx.Response(503, text="internal-only")
            return handler(request)

        mock_transport(backend)

    calls = setup(tracking, google_fails=True)
    res = gemini_start(client, auth_headers, plantao={**PT, "walletVersion": 1})
    assert res.status_code == (503 if failed_trace else 200)
    assert "internal-only" not in res.text
    assert kinds(calls) == ["balance", "moderation", "reserve", "google", "openai",
                            "cancel" if failed_trace else "issue"]
    assert "Teach Brazilian Portuguese" in _session(calls)["instructions"]


def test_pt_review_rejects_unrelated_replacement_and_negation():
    from app.schemas.plantao import PlantaoTurn
    from app.services.plantao_assessment import assess

    turns = [PlantaoTurn(**turn) for turn in TURNS]
    for replacement in ("odeio", "não gosto", "repita", "senha"):
        bad = {**CARD["corrections"][0], "source": "review", "natural": f"Eu {replacement} de café.",
               "exercise": {"question": "Eu ___ de leite.", "options": ["gosta", replacement, "gostam"], "answer": 1}}
        assert assess({**CARD, "corrections": [bad]}, turns, USER_ID, SESSION, "pt") is None
