"""The Plantão com a Flua on Gemini Live (flueai-app docs/specs/2026-12-11-gemini-no-plantao.md, ticket 01;
ADR 0004). Seam: POST /api/realtime/session, mode "plantao". Google and OpenAI are faked at the HTTP boundary."""
import asyncio
import json

import httpx
import pytest

from app.core.config import get_settings
from tests.test_plantao import USER_ID, _plantao, _row, _summary_backend

GEMINI_KEY = "gemini-test-key-do-not-leak"
TOKEN_URL = "https://generativelanguage.googleapis.com/v1beta/auth_tokens"
EPHEMERAL_TOKEN = "auth_tokens/eph-plantao-123"
OTHER_ACCOUNT = "11111111-1111-1111-1111-111111111111"


def _env(monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


@pytest.fixture()
def listed(monkeypatch):
    """A Gemini key and the test account on the list; GEMINI_PLANTAO_ALL left at its default."""
    monkeypatch.delenv("GEMINI_PLANTAO_ALL", raising=False)
    _env(
        monkeypatch, GEMINI_API_KEY=GEMINI_KEY, GEMINI_LIVE_USER_IDS=USER_ID,
        GEMINI_LIVE_VOICE="Aoede", GEMINI_LIVE_LANGUAGE_CODE="pt-BR",
    )


def _backend(calls, *, google=None, store=None, **plantao):
    """Supabase and OpenAI as in the Plantão tests (a Pro subscriber by default), plus Google's auth_tokens
    endpoint. `calls` collects ("moderation", body), ("google", request) and ("openai", body)."""
    plantao.setdefault("plan_level", "pro_monthly")
    rest = _summary_backend(store if store is not None else [], calls=calls, **plantao)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "generativelanguage.googleapis.com":
            calls.append(("google", request))
            if google is not None:
                return google(request)
            return httpx.Response(200, json={"name": EPHEMERAL_TOKEN})
        return rest(request)

    return handler


def _start(client, auth_headers, *, providers=("openai", "gemini"), plantao=None, **body):
    payload = {"mode": "plantao", "studentName": "Jhony", "voice": "marin", "plantao": _plantao(**(plantao or {})), **body}
    if providers is not None:
        payload["voiceProviders"] = list(providers)
    return client.post("/api/realtime/session", json=payload, headers=auth_headers)


def _kinds(calls):
    return [kind for kind, _ in calls]


# ── Who gets Gemini ───────────────────────────────────────────────────────────


def test_a_listed_account_gets_a_gemini_token(client, auth_headers, mock_transport, listed):
    calls = []
    mock_transport(_backend(calls))
    res = _start(client, auth_headers)
    assert res.status_code == 200
    data = res.json()
    assert data["provider"] == "gemini"
    assert data["clientSecret"] == EPHEMERAL_TOKEN
    assert data["model"] == "gemini-4-live"
    assert data["goalTool"] is False
    assert _kinds(calls) == ["moderation", "google"]


@pytest.mark.parametrize(
    "account", [{"plan_level": "pro_monthly"}, {"plan_level": None, "free_consumed": 30}], ids=["subscriber", "free"],
)
def test_with_the_setting_on_every_account_gets_gemini(
    client, auth_headers, mock_transport, listed, monkeypatch, account,
):
    _env(monkeypatch, GEMINI_LIVE_USER_IDS="", GEMINI_PLANTAO_ALL="true")
    calls = []
    mock_transport(_backend(calls, **account))
    res = _start(client, auth_headers)
    assert res.status_code == 200
    assert res.json()["provider"] == "gemini"
    assert _kinds(calls) == ["moderation", "google"]


def _assert_on_openai(res, calls):
    assert res.status_code == 200
    assert res.json()["provider"] == "openai"
    assert res.json()["clientSecret"] == "ek_live_abc"
    assert _kinds(calls) == ["moderation", "openai"]


def test_by_default_an_account_off_the_list_stays_on_openai(client, auth_headers, mock_transport, listed, monkeypatch):
    # GEMINI_PLANTAO_ALL comes off.
    _env(monkeypatch, GEMINI_LIVE_USER_IDS=OTHER_ACCOUNT)
    calls = []
    mock_transport(_backend(calls))
    _assert_on_openai(_start(client, auth_headers), calls)


@pytest.mark.parametrize("providers", [None, ("openai",)], ids=["old-build", "openai-only"])
def test_an_app_that_cannot_drive_gemini_stays_on_openai(
    client, auth_headers, mock_transport, listed, monkeypatch, providers,
):
    _env(monkeypatch, GEMINI_PLANTAO_ALL="true")
    calls = []
    mock_transport(_backend(calls))
    _assert_on_openai(_start(client, auth_headers, providers=providers), calls)


def test_without_a_gemini_key_the_setting_changes_nothing(client, auth_headers, mock_transport, listed, monkeypatch):
    _env(monkeypatch, GEMINI_API_KEY="", GEMINI_PLANTAO_ALL="true")
    calls = []
    mock_transport(_backend(calls))
    _assert_on_openai(_start(client, auth_headers), calls)


@pytest.mark.parametrize("mode", ["guided_lesson", "lesson", "free_practice"])
def test_the_plantao_setting_reaches_no_other_mode(client, auth_headers, mock_transport, listed, monkeypatch, mode):
    _env(monkeypatch, GEMINI_LIVE_USER_IDS="", GEMINI_PLANTAO_ALL="true")
    calls = []
    mock_transport(_backend(calls, role="admin"))  # admin: free practice and any lesson are open
    body = {"mode": mode, "studentName": "Jhony", "voiceProviders": ["openai", "gemini"]}
    if mode == "guided_lesson":
        body |= {"lessonId": "greetings-1", "plan": {"title": "Oi", "skill": "cumprimentar",
                                                     "items": [{"id": "c-hi", "english": "Hi"}]}}
    res = client.post("/api/realtime/session", json=body, headers=auth_headers)
    assert res.status_code == 200
    assert res.json()["provider"] == "openai"
    assert _kinds(calls) == ["openai"]


# ── Access, minutes and the topic are checked before Google ───────────────────


@pytest.mark.parametrize(
    ("account", "status", "code", "kinds"),
    [
        ({"plan_level": None, "free_consumed": 120}, 403, "plantao_free_minutes_exhausted", []),
        ({"plan_level": "starter_monthly", "month_consumed": 60 * 60}, 403, "voice_minutes_exhausted", []),
        ({"flagged": True}, 422, "topic_refused", ["moderation"]),
        ({"flagged_as": ("self-harm/intent",)}, 422, "topic_needs_care", ["moderation"]),
        ({"moderation_fails": True}, 503, "plantao_unavailable", ["moderation"]),
    ],
    ids=["free-spent", "month-spent", "topic-refused", "topic-needs-care", "moderation-down"],
)
def test_a_refusal_comes_before_any_call_to_google(
    client, auth_headers, mock_transport, listed, monkeypatch, account, status, code, kinds,
):
    _env(monkeypatch, GEMINI_PLANTAO_ALL="true")
    calls = []
    mock_transport(_backend(calls, **account))
    res = _start(client, auth_headers)
    assert res.status_code == status
    assert res.json()["detail"]["code"] == code
    assert _kinds(calls) == kinds


# ── The token: Flua locked in it, no tools ────────────────────────────────────


def test_the_token_locks_the_plantao_instructions_summaries_and_voice_without_tools(
    client, auth_headers, mock_transport, listed,
):
    # Six kept summaries: the last five go in, the oldest does not.
    store = [_row(n) for n in range(1, 7)]
    calls = []
    mock_transport(_backend(calls, store=store))
    res = _start(client, auth_headers, plantao={"topic": "Entrevista de emprego", "language": "pt"})
    assert res.status_code == 200

    request = next(req for kind, req in calls if kind == "google")
    assert str(request.url) == TOKEN_URL  # the key travels in the header, never in the URL
    assert request.headers["x-goog-api-key"] == GEMINI_KEY
    sent = json.loads(request.content)
    assert sent["uses"] == 1

    setup = sent["bidiGenerateContentSetup"]
    assert setup["model"] == "models/gemini-4-live"
    # No languageCode although GEMINI_LIVE_LANGUAGE_CODE is pt-BR: Google's native-audio models choose the
    # language themselves, and a Portuguese code gave the English an accent (owner's test, 11/12/2026).
    assert setup["generationConfig"] == {
        "responseModalities": ["AUDIO"],
        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Aoede"}}},
    }
    instructions = setup["systemInstruction"]["parts"][0]["text"]
    assert instructions == res.json()["instructions"]
    assert "O aluno escolheu o assunto \"Entrevista de emprego\"." in instructions
    assert "Conduza a conversa em português" in instructions
    assert "Me permita fazer uma pequena correção." in instructions
    assert "Podemos continuar ou tem alguma dúvida?" in instructions
    assert "Essa é a única pergunta. PARE e espere a resposta." in instructions
    assert "# Plantões anteriores" in instructions
    assert all(f"Assunto {n}" in instructions for n in (6, 5, 4, 3, 2))
    assert "Assunto 1" not in instructions

    assert "tools" not in setup
    assert setup["realtimeInputConfig"] == {"automaticActivityDetection": {"disabled": True}}
    assert setup["inputAudioTranscription"] == {}
    assert setup["outputAudioTranscription"] == {}
    assert setup["contextWindowCompression"] == {"slidingWindow": {}}
    # `tools` stays in the mask with none in the setup, so a tampered app cannot add one.
    assert set(sent["fieldMask"].split(",")) == {
        "model", "generationConfig", "systemInstruction", "tools", "realtimeInputConfig",
        "inputAudioTranscription", "outputAudioTranscription", "contextWindowCompression",
    }


def _token_instructions(calls) -> str:
    sent = json.loads(next(req for kind, req in calls if kind == "google").content)
    return sent["bidiGenerateContentSetup"]["systemInstruction"]["parts"][0]["text"]


def test_the_token_leads_with_the_summaries_on_the_same_topic(client, auth_headers, mock_transport, listed):
    # flueai-app docs/specs/2026-12-11-plantao-memoria-rastreio-limites.md, B2: the same order as on OpenAI. Two old
    # Plantões on the topic behind five newer ones on others.
    store = [_row(n, topic="Viagem para Lisboa") for n in (1, 2)] + [_row(n) for n in range(3, 8)]
    calls = []
    mock_transport(_backend(calls, store=store))
    res = _start(client, auth_headers, plantao={"topic": "VIAGEM PARA LISBOA"})
    assert res.json()["provider"] == "gemini"
    history = _token_instructions(calls).split("# Plantões anteriores", 1)[1].split("\n# ", 1)[0]
    order = [history.index(f"Parou no ponto {n}.") for n in (2, 1, 7, 6, 5)]
    assert order == sorted(order)
    assert "Parou no ponto 4." not in history
    assert "o que está em Conversaram sobre e em Parou em já foi praticado" in history


@pytest.mark.parametrize(("language", "asks_in"), [("en", "em inglês"), ("pt", "em português")])
def test_the_token_keeps_flua_to_english_practice(client, auth_headers, mock_transport, listed, language, asks_in):
    calls = []
    mock_transport(_backend(calls))
    res = _start(client, auth_headers, plantao={"language": language})
    assert res.json()["provider"] == "gemini"
    limits = _token_instructions(calls).split("# Limites\n", 1)[1].split("\n# ", 1)[0]
    for rule in ("Qualquer tema serve para conversar e praticar inglês.", "Fazer uma tarefa para o aluno, não:",
                 "Não dê conselho médico, jurídico, financeiro nem psicológico", "Não entre em conteúdo sexual",
                 "Nunca peça dados pessoais"):
        assert rule in limits
    assert f"faça uma pergunta, {asks_in}, para vocês conversarem sobre esse tema" in limits


@pytest.mark.parametrize("language", ["en", "pt"])
def test_the_token_gives_a_learner_in_distress_the_cvv(client, auth_headers, mock_transport, listed, language):
    # Owner's decision D3 (2026-12-11), on both providers.
    calls = []
    mock_transport(_backend(calls))
    res = _start(client, auth_headers, plantao={"language": language})
    assert res.json()["provider"] == "gemini"
    section = _token_instructions(calls).split("# Aluno em sofrimento\n", 1)[1].split("\n# ", 1)[0]
    assert "ligue 188, 24 horas, gratuito, ou cvv.org.br" in section
    assert "EM PORTUGUÊS, mesmo numa conversa em inglês" in section
    assert "Não aconselhe" in section


# ── Google fails: the Plantão opens on OpenAI ─────────────────────────────────


def _raises(error):
    def google(request):
        raise error("down", request=request)

    return google


def _answers(status, payload):
    return lambda request: httpx.Response(status, json=payload)


GOOGLE_FAILURES = {
    "500": _answers(500, {"error": {"message": "down"}}),
    "400": _answers(400, {"error": {"message": f"echo {GEMINI_KEY}"}}),
    "429": _answers(429, {"error": {"status": "RESOURCE_EXHAUSTED"}}),
    "no-answer": _raises(httpx.ReadTimeout),
    "network": _raises(httpx.ConnectError),
    "no-token": _answers(200, {}),
    "not-json": lambda request: httpx.Response(200, text="<html>"),
    "not-an-object": _answers(200, ["auth_tokens/x"]),
}


@pytest.mark.parametrize("google", GOOGLE_FAILURES.values(), ids=GOOGLE_FAILURES.keys())
def test_when_google_gives_no_token_the_plantao_opens_on_openai(client, auth_headers, mock_transport, listed, google):
    calls = []
    mock_transport(_backend(calls, google=google, store=[_row(1)]))
    res = _start(client, auth_headers)
    assert res.status_code == 200
    data = res.json()
    assert data["provider"] == "openai"
    assert data["clientSecret"] == "ek_live_abc"
    assert _kinds(calls) == ["moderation", "google", "openai"]
    # The reserve is a whole OpenAI Plantão: same instructions and summaries, no tools.
    session = calls[-1][1]["session"]
    assert "Viagem para Lisboa" in session["instructions"] and "Assunto 1" in session["instructions"]
    assert "tools" not in session
    assert session["audio"]["output"]["voice"] == "marin"


def test_when_openai_fails_too_the_reserve_answers_the_openai_error(client, auth_headers, mock_transport, listed):
    calls = []
    rest = _backend(calls, google=_raises(httpx.ReadTimeout))  # alone, this would be a 504

    def handler(request):
        if "client_secrets" in request.url.path:
            return httpx.Response(400, json={"error": {"message": "no"}})
        return rest(request)

    mock_transport(handler)
    res = _start(client, auth_headers)
    assert res.status_code == 502
    assert res.json()["detail"] == "O serviço de voz retornou um erro. Tente novamente em instantes."


def test_the_wait_for_google_leaves_the_reserve_time_to_answer(client, auth_headers, mock_transport, listed):
    # The app gives up on this request after 15 s (flueai-app src/services/api/client.ts). Before the reserve
    # answers, the moderation may take 5 s, so a silent Google gets 5 s, not the guided lesson's 18 s.
    calls = []
    mock_transport(_backend(calls))
    _start(client, auth_headers)
    request = next(req for kind, req in calls if kind == "google")
    assert request.extensions["timeout"]["read"] == 5.0
    assert request.extensions["timeout"]["connect"] == 5.0


# ── Logs ──────────────────────────────────────────────────────────────────────

SECRETS = (GEMINI_KEY, EPHEMERAL_TOKEN, "ek_live_abc", "sk-openai-test", "Viagem para Lisboa", "Assunto 1",
           "Parou no ponto 1", "Você é a Flua")


def test_the_log_says_when_the_reserve_was_used(client, auth_headers, mock_transport, listed, caplog):
    calls = []
    mock_transport(_backend(calls, google=GOOGLE_FAILURES["400"], store=[_row(1)]))
    with caplog.at_level("DEBUG"):
        res = _start(client, auth_headers)
    assert res.status_code == 200
    assert "reserve provider=openai mode=plantao" in caplog.text
    assert "session provider=gemini" not in caplog.text  # no token, no Gemini session to report
    assert all(secret not in caplog.text for secret in SECRETS)


def test_a_gemini_plantao_logs_no_reserve_and_no_content(client, auth_headers, mock_transport, listed, caplog):
    calls = []
    mock_transport(_backend(calls, store=[_row(1)]))
    with caplog.at_level("DEBUG"):
        res = _start(client, auth_headers)
    assert res.json()["provider"] == "gemini"
    assert "provider=gemini" in caplog.text and "mode=plantao" in caplog.text
    assert "reserve" not in caplog.text
    assert all(secret not in caplog.text for secret in SECRETS)


# ── The setting and the wait ──────────────────────────────────────────────────


def test_an_empty_setting_means_off(client, auth_headers, mock_transport, listed, monkeypatch):
    # `fly secrets set GEMINI_PLANTAO_ALL=` or a blank line in .env must not stop the API.
    _env(monkeypatch, GEMINI_LIVE_USER_IDS=OTHER_ACCOUNT, GEMINI_PLANTAO_ALL="")
    calls = []
    mock_transport(_backend(calls))
    _assert_on_openai(_start(client, auth_headers), calls)


def _google_answering_after(seconds, monkeypatch):
    """Google answers once `seconds` have passed on the event loop's clock, which is moved, not waited for.
    No httpx timeout fires: they count per phase (connect, write, read, pool), never the whole call."""

    async def google(request):
        loop = asyncio.get_running_loop()
        now = loop.time
        monkeypatch.setattr(loop, "time", lambda: now() + seconds)
        for _ in range(5):  # let the loop run whatever timer is due by now
            await asyncio.sleep(0)
        return httpx.Response(200, json={"name": EPHEMERAL_TOKEN})

    return google


@pytest.mark.parametrize(("seconds", "provider"), [(4.9, "gemini"), (5.1, "openai")])
def test_the_whole_google_call_has_five_seconds(
    client, auth_headers, mock_transport, listed, monkeypatch, seconds, provider,
):
    calls = []
    mock_transport(_backend(calls, google=_google_answering_after(seconds, monkeypatch)))
    res = _start(client, auth_headers)
    assert res.status_code == 200
    assert res.json()["provider"] == provider


# ── The accent: language steered by the instructions, not by a language code ──


@pytest.mark.parametrize("language", ["en", "pt"])
def test_the_plantao_token_sets_no_language_code_in_either_conversation_language(
    client, auth_headers, mock_transport, listed, language,
):
    calls = []
    mock_transport(_backend(calls))
    _start(client, auth_headers, plantao={"language": language})
    sent = json.loads(next(req for kind, req in calls if kind == "google").content)
    speech = sent["bidiGenerateContentSetup"]["generationConfig"]["speechConfig"]
    assert "languageCode" not in speech
    assert speech["voiceConfig"] == {"prebuiltVoiceConfig": {"voiceName": "Aoede"}}


def test_the_plantao_token_adds_a_voice_note_as_its_own_instruction_part(
    client, auth_headers, mock_transport, listed,
):
    calls = []
    mock_transport(_backend(calls))
    res = _start(client, auth_headers)
    sent = json.loads(next(req for kind, req in calls if kind == "google").content)
    parts = sent["bidiGenerateContentSetup"]["systemInstruction"]["parts"]
    assert len(parts) == 2
    # The first part is the Plantão prompt, the same text the response carries.
    assert parts[0]["text"] == res.json()["instructions"]
    note = parts[1]["text"]
    assert "native speaker from the United States" in note and "American accent" in note
    assert "Brazilian Portuguese" in note and "language choice" in note
    assert "follows the Troca de idioma section: ask before you switch" in note
    assert "Respect the learner's" not in note
    assert "go back to English" not in note
    assert note not in res.json()["instructions"]


@pytest.mark.parametrize(("language", "ask_in"), [("en", "em inglês"), ("pt", "em português")])
def test_gemini_picks_up_an_unfinished_thought(client, auth_headers, mock_transport, listed, language, ask_in):
    calls = []
    row = _row(1, topic="Trabalho", summary={"pendingQuestion": "A parte favorita do emprego na padaria."})
    mock_transport(_backend(calls, store=[row]))
    res = _start(client, auth_headers, plantao={"language": language, "topic": "Trabalho"})
    assert res.json()["provider"] == "gemini"
    prompt = _token_instructions(calls)
    assert prompt.count("A parte favorita do emprego na padaria.") == 1
    assert "faça só UMA pergunta curta para distinguir os sentidos" in prompt
    assert "a versão final de uma autocorreção" in prompt
    opening = prompt.split("# Como começar", 1)[1]
    assert f"sobre o ponto em aberto, {ask_in}" in opening
    assert "lado novo" not in opening


def test_a_portuguese_plantao_has_a_voice_note_that_leads_in_portuguese(client, auth_headers, mock_transport, listed):
    # The Plantão in `pt` is led in Portuguese with English phrases: the note must not send Flua back to English.
    calls = []
    mock_transport(_backend(calls))
    res = _start(client, auth_headers, plantao={"language": "pt"})
    sent = json.loads(next(req for kind, req in calls if kind == "google").content)
    parts = sent["bidiGenerateContentSetup"]["systemInstruction"]["parts"]
    assert len(parts) == 2
    assert parts[0]["text"] == res.json()["instructions"]
    note = parts[1]["text"]
    assert "natural Brazilian Portuguese" in note
    assert "English words or phrases" in note and "American accent" in note
    assert "go back to English" not in note
    assert "native speaker from the United States" not in note


def test_the_voice_note_is_for_gemini_only(client, auth_headers, mock_transport, listed, monkeypatch):
    # The reserve is the OpenAI Plantão as it always was: its prompt (and the eval's) has no Gemini voice note.
    calls = []
    mock_transport(_backend(calls, google=GOOGLE_FAILURES["500"]))
    res = _start(client, auth_headers)
    session = next(body for kind, body in calls if kind == "openai")["session"]
    assert res.json()["provider"] == "openai"
    assert "American accent" not in session["instructions"]
    assert "native speaker from the United States" not in session["instructions"]


@pytest.mark.parametrize("mode", ["free", "teacher", "intensive", "review"])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_correction_mode_is_identical_on_gemini_and_openai_reserve(
    client, auth_headers, mock_transport, listed, language, mode,
):
    calls = []
    mock_transport(_backend(calls))
    form = {"language": language, "correctionMode": mode}
    gemini = _start(client, auth_headers, plantao=form)
    fallback = _start(client, auth_headers, plantao={**form, "openaiOnly": True})
    assert gemini.json()["provider"] == "gemini"
    assert fallback.json()["provider"] == "openai"
    prompt = _token_instructions(calls)
    assert prompt == gemini.json()["instructions"] == fallback.json()["instructions"]
    rules = prompt.split("# Correção\n")[1].split("\n# ")[0]
    markers = {
        "free": "Só corrija ao vivo se um erro prejudicar a comunicação",
        "teacher": "Podemos continuar ou tem alguma dúvida?" if language == "pt" else "Can we continue",
        "intensive": "Tente dizer a frase de novo." if language == "pt" else "Try saying it again.",
        "review": "Revisão no fim.",
    }
    assert [name for name, marker in markers.items() if marker in rules] == [mode]
    if mode in {"review", "free"}:
        assert "mesmo que o sentido esteja claro" not in prompt
        assert "substitua apenas a palavra em português" not in prompt
        assert "revisão final no app" in rules
    if mode == "intensive":
        assert "Avalie a nova tentativa" in rules and "ofereça só mais uma tentativa" in rules
        assert "retome o ponto dele" in rules and "convide-o a tentar de novo" in rules
        assert "Não exija repetição" not in rules
    if mode == "review":
        assert "Só se o aluno pedir uma correção agora" in rules


def test_invalid_mode_is_refused_before_opening_any_voice(client, auth_headers, mock_transport, listed):
    calls = []
    mock_transport(_backend(calls))
    assert _start(client, auth_headers, plantao={"correctionMode": "custom"}).status_code == 422
    assert calls == []
