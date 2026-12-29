"""The Plantão in Spanish for Brazilians (flueai-app docs/specs/2026-12-29-curso-de-espanhol, tickets 06 and 07).
Seam: the authenticated routes, with Google, OpenAI and Supabase faked at the HTTP boundary."""
import base64
import json

import httpx
import pytest

from tests.test_plantao import OTHER_USER, SESSION, USER_ID, _row, _session, _summarize, _summary_backend
from tests.test_plantao_audio import WAV
from tests.test_plantao_gemini import _backend, _env
from tests.test_plantao_gemini import _start as gemini_start
from tests.test_plantao_tracking import _with_table

ES = {"targetLanguage": "es", "language": "es"}
GUIDED = {"targetLanguage": "es", "language": "pt"}
HISTORY = "/api/plantao/history"
CONTEXT = "/api/plantao/context"


@pytest.fixture(autouse=True)
def spanish_on(monkeypatch):
    _env(monkeypatch, SPANISH_ENABLED="true", GEMINI_API_KEY="test", GEMINI_PLANTAO_ALL="true")


def _prompt(calls, provider):
    if provider == "openai":
        return _session(calls)["instructions"]
    parts = json.loads(dict(calls)["google"].content)["bidiGenerateContentSetup"]["systemInstruction"]["parts"]
    return "\n".join(part["text"] for part in parts)


def _open(client, auth_headers, mock_transport, *, provider="gemini", store=None, **form):
    calls, rows = [], []
    mock_transport(_with_table(rows, _backend(calls, store=store or [])))
    res = gemini_start(
        client, auth_headers, plantao={**ES, **form, "openaiOnly": provider == "openai"}, language="es",
    )
    return res, calls, rows


# ── The conversation (ticket 06) ──────────────────────────────────────────────


@pytest.mark.parametrize("mode", ["free", "teacher", "intensive", "review"])
@pytest.mark.parametrize("provider", ["gemini", "openai"])
def test_both_providers_teach_spanish_with_the_memory_of_this_course_only(
    client, auth_headers, mock_transport, provider, mode,
):
    store = [_row(1, topic="SóInglês"), {**_row(2, topic="Cafetería"), "target_language": "es"}]
    res, calls, rows = _open(client, auth_headers, mock_transport, provider=provider, store=store, correctionMode=mode)
    assert res.status_code == 200 and res.json()["provider"] == provider
    assert rows[0]["target_language"] == "es" and rows[0]["language"] == "es"
    prompt = _prompt(calls, provider)
    assert "professora de espanhol" in prompt and "espanhol latino-americano" in prompt
    assert "professora de inglês" not in prompt and "inglês americano" not in prompt
    assert "Cafetería" in prompt and "SóInglês" not in prompt
    assert ("ficam para a revisão final no app" in prompt) == (mode in ("free", "review"))


def test_the_learner_chooses_who_guides_portuguese_or_spanish(client, auth_headers, mock_transport):
    _, calls, _ = _open(client, auth_headers, mock_transport, language="pt", level="starting")
    guided = _prompt(calls, "gemini")
    _, calls, _ = _open(client, auth_headers, mock_transport, language="es", level="starting")
    immersion = _prompt(calls, "gemini")
    assert "Conduza a conversa em português do Brasil" in guided
    assert "Conduza a conversa em português do Brasil" not in immersion
    assert "Conduza a conversa em espanhol" in immersion


@pytest.mark.parametrize("language", ["es", "pt"])
def test_mixed_speech_is_an_attempt_and_regional_forms_are_right(client, auth_headers, mock_transport, language):
    _, calls, _ = _open(client, auth_headers, mock_transport, language=language)
    prompt = _prompt(calls, "gemini")
    assert "é uma tentativa em espanhol, não uma troca de idioma" in prompt
    assert "vosotros" in prompt and "nunca são erro" in prompt
    assert "No máximo UMA correção por fala" in prompt


def test_the_reserve_opens_in_spanish_when_google_fails(client, auth_headers, mock_transport):
    calls, rows = [], []
    mock_transport(_with_table(rows, _backend(calls, google=lambda _: httpx.Response(429, json={}))))
    res = gemini_start(client, auth_headers, plantao=GUIDED, language="es")
    assert res.status_code == 200 and res.json()["provider"] == "openai"
    assert [kind for kind, _ in calls] == ["moderation", "google", "openai"]
    assert "professora de espanhol" in _session(calls)["instructions"]
    assert "prática de espanhol" in _session(calls)["audio"]["input"]["transcription"]["prompt"]
    assert rows[0]["target_language"] == "es" and rows[0]["fallback_reason"] == "quota"


@pytest.mark.parametrize("form", [
    {"targetLanguage": "es", "language": "en"},  # nobody guides a Brazilian's Spanish in English
    {"targetLanguage": "en", "language": "es"},
    {"targetLanguage": "pt", "language": "es"},
    {"targetLanguage": "fr", "language": "pt"},
])
def test_a_language_without_a_plantao_never_opens_in_english(client, auth_headers, mock_transport, form):
    calls = []
    mock_transport(_backend(calls))
    assert gemini_start(client, auth_headers, plantao=form).status_code == 422
    assert not calls


def test_with_spanish_off_nothing_opens_and_nothing_is_spent(client, auth_headers, mock_transport, monkeypatch):
    _env(monkeypatch, SPANISH_ENABLED="false")
    res, calls, rows = _open(client, auth_headers, mock_transport)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "course_unavailable"
    assert not calls and not rows


def test_a_session_that_could_not_be_recorded_gives_no_voice_and_spends_no_free_minutes(client, auth_headers, mock_transport):
    # Before the migration the table refuses the language: the read works, the write does not.
    held = {}
    table = _with_table([], _backend([], plan_level=None, free_consumed=0, reservations=held))

    def handler(request):
        if request.method == "POST" and request.url.path.endswith("/plantao_sessions"):
            return httpx.Response(400, json={"code": "23514", "message": "violates check constraint"})
        return table(request)

    mock_transport(handler)
    res = gemini_start(client, auth_headers, plantao=ES, language="es")
    assert res.status_code == 503 and "clientSecret" not in res.text
    assert held == {}


def test_context_and_history_show_only_the_spanish_course(client, auth_headers, mock_transport):
    store = [_row(1), {**_row(2), "target_language": "es", "language": "es"},
             {**_row(3, user_id=OTHER_USER), "target_language": "es"}]
    mock_transport(_summary_backend(store))
    query = "?targetLanguage=es"
    context = client.get(CONTEXT + query, headers=auth_headers).json()
    assert context["targetLanguage"] == "es" and context["lastTopic"] == "Assunto 2"
    items = client.get(HISTORY + query, headers=auth_headers).json()["items"]
    assert [(item["topic"], item["targetLanguage"], item["language"]) for item in items] == [("Assunto 2", "es", "es")]


# ── After the Plantão (ticket 07) ─────────────────────────────────────────────

TURNS = [{"speaker": "learner", "text": "¿Mañana tú tiene clase de español?"},
         {"speaker": "flua", "text": "Una pequeña corrección. Di “¿Mañana tú tienes clase de español?” ¿Seguimos?"},
         {"speaker": "learner", "text": "Sí, seguimos. Quiero un jugo de piña."}]
SAID, NATURAL = "¿Mañana tú tiene clase de español?", "¿Mañana tú tienes clase de español?"
TIP = "Com tú, o verbo termina em s: tú tienes."
CORRECTION = {
    "source": "spoken", "category": "grammar", "said": SAID, "natural": NATURAL, "tip": TIP,
    "exercise": {"question": "¿Tú ___ hambre?", "options": ["tiene", "tienes", "tengo"], "answer": 1},
}
CARD = {"nextStep": "Conte o que você vai comer amanhã.", "highlight": None, "corrections": [CORRECTION]}
SUMMARY = {"topics": ["comida"], "reached": "Pediu um suco.", "nextTopics": ["restaurante"],
           "recurringErrors": [], "pendingQuestion": None}


def _after(client, auth_headers, mock_transport, card, turns, *, trace_target="es", **patch):
    """The summary with its assessment, on a Plantão opened in `trace_target`; returns (response, calls, store)."""
    calls, store = [], []
    trace = [{"session_id": SESSION, "user_id": USER_ID, "target_language": trace_target, "provider": "gemini"}]
    fallback = _with_table(trace, _summary_backend(store, calls=calls, model_says={**SUMMARY, "assessment": card}))

    def handler(request):
        if request.url.path.endswith("/interactions"):
            calls.append(("clip", json.loads(request.content)))
            return httpx.Response(200, json={"steps": [{"type": "model_output", "content": [
                {"type": "audio", "data": base64.b64encode(WAV).decode()}]}]})
        return fallback(request)

    mock_transport(handler)
    res = _summarize(client, auth_headers, **{**ES, **patch}, includeAssessment=True, turns=turns)
    return res, calls, store


def _review(said, natural, options, answer, question="Ella ___ aquí."):
    return {**CARD, "corrections": [{**CORRECTION, "source": "review", "said": said, "natural": natural,
                                     "exercise": {"question": question, "options": options, "answer": answer}}]}


def _corrections(res):
    assert res.status_code == 200, res.text
    card = res.json().get("assessment")
    return [item["natural"] for item in card["corrections"]] if card else None


@pytest.mark.parametrize("source", ["spoken", "review"])
def test_the_summary_is_in_portuguese_and_the_corrected_phrase_plays_in_spanish(
    client, auth_headers, mock_transport, source,
):
    card = {**CARD, "corrections": [{**CORRECTION, "source": source}]}
    turns = TURNS if source == "spoken" else [TURNS[0], TURNS[2]]
    res, calls, store = _after(client, auth_headers, mock_transport, card, turns)
    assert _corrections(res) == [NATURAL]
    prompt = dict(calls)["summary"]["input"][0]["content"]
    assert "prática de espanhol" in prompt and "Escreva em português" in prompt and "inglês" not in prompt
    assert store[0]["target_language"] == "es" and "mañana" not in json.dumps(store, ensure_ascii=False).lower()

    clip = client.post("/api/plantao/correction-audio", headers=auth_headers, json={
        "natural": NATURAL, "audioToken": res.json()["assessment"]["corrections"][0]["audioToken"]})
    assert clip.status_code == 200
    spoken = json.dumps(dict(calls)["clip"], ensure_ascii=False)
    assert "Latin American Spanish" in spoken and "English" not in spoken


@pytest.mark.parametrize("said,natural,options,answer", [
    ("Yo soy cansado hoy.", "Yo estoy cansado hoy.", ["soy", "estoy", "es"], 1),
    ("Quiero muito café.", "Quiero mucho café.", ["muito", "mucho", "muy"], 1),
    ("La viaje fue bueno.", "El viaje fue bueno.", ["La", "El", "Las"], 1),
])
def test_a_brazilians_errors_reach_the_final_review(
    client, auth_headers, mock_transport, said, natural, options, answer,
):
    turns = [{"speaker": "learner", "text": said}, TURNS[2]]
    card = _review(said, natural, options, answer, question="Todos dicen que ___ importa.")
    assert _corrections(_after(client, auth_headers, mock_transport, card, turns)[0]) == [natural]


@pytest.mark.parametrize("said,natural,options,answer", [
    ("Yo quiero café.", "Yo odio café.", ["quiero", "odio", "tengo"], 1),  # another meaning
    ("Yo quiero café.", "Yo no quiero café.", ["quiero", "no quiero", "tengo"], 1),  # the opposite
    ("Mi número es largo.", "Mi número está largo.", ["es", "está", "son"], 1),  # a phone number's sentence
    ("Yo vivo en casa.", "Yo vivo em casa.", ["en", "em", "de"], 1),  # Portuguese as the right answer
])
def test_an_unsafe_or_wrong_suggestion_never_reaches_the_learner(
    client, auth_headers, mock_transport, said, natural, options, answer,
):
    turns = [{"speaker": "learner", "text": said}, TURNS[2]]
    res = _after(client, auth_headers, mock_transport, _review(said, natural, options, answer), turns)[0]
    assert not _corrections(res)


@pytest.mark.parametrize("said,natural,options,answer,kept", [
    ("Ella esta en casa.", "Ella está en casa.", ["esta", "está", "es"], 1, False),  # only a written accent
    ("Ella tiene veinte anos.", "Ella tiene veinte años.", ["anos", "años", "días"], 1, True),  # the ñ is a letter
    ("Quiero un suco de piña.", "jugo", ["suco", "jugo", "agua"], 1, True),  # one word she taught
])
def test_what_she_corrected_aloud_is_reviewed_unless_only_the_accent_mark_changed(
    client, auth_headers, mock_transport, said, natural, options, answer, kept,
):
    turns = [{"speaker": "learner", "text": said},
             {"speaker": "flua", "text": f"Una pequeña corrección. Se dice “{natural}” ¿Seguimos?"}, TURNS[2]]
    item = {**CORRECTION, "category": "vocabulary", "said": said, "natural": natural,
            "exercise": {"question": "Todos dicen que ___ importa.", "options": options, "answer": answer}}
    res = _after(client, auth_headers, mock_transport, {**CARD, "corrections": [item]}, turns)[0]
    assert _corrections(res) == ([natural] if kept else None)


def test_a_spanish_summary_needs_a_spanish_session(client, auth_headers, mock_transport):
    res, calls, store = _after(client, auth_headers, mock_transport, CARD, TURNS, trace_target="en")
    assert res.status_code == 422 and res.json()["detail"]["code"] == "unknown_session"
    assert not calls and not store


def test_the_spanish_challenge_has_its_own_twenty_cards(client, auth_headers, monkeypatch):
    from app.services import plantao_purchases as purchases
    from app.services.plantao_spanish import spanish_cards

    monkeypatch.setattr(purchases.plantao_wallet, "enabled", lambda: True)
    cards = {card["prompt"]: card for card in spanish_cards()}
    assert len(cards) == 20
    for card in cards.values():
        assert card["sentence"].count("___") == 1 and len(set(card["options"])) == 3 and card["explanation"]
    asked = []

    async def serve(name, params):
        if not asked:
            asked.extend(params["p_candidate"])
        return {"id": SESSION, "questions": [{k: q[k] for k in ("prompt", "sentence", "options")} for q in asked]}

    monkeypatch.setattr(purchases, "_call", serve)
    # An open challenge keeps its language when the account asks from another course.
    for query in ["?targetLanguage=es", "?targetLanguage=pt", ""]:
        res = client.post("/api/revenuecat/wallet/challenge" + query, headers=auth_headers)
        assert res.status_code == 200 and res.json()["targetLanguage"] == "es"
        assert "correct" not in res.text
    for question in asked:
        assert question["options"][question["correct"]] == cards[question["prompt"]]["options"][0]
