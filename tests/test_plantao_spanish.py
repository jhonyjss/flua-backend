"""The Plantão in Spanish for Brazilians (flueai-app docs/specs/2026-12-29-curso-de-espanhol, tickets 06 and 07).
Seam: the authenticated routes, with Google, OpenAI and Supabase faked at the HTTP boundary."""
import base64
import json
from datetime import UTC, datetime

import httpx
import pytest

from app.core import clock
from tests.test_plantao import (
    OTHER_USER,
    SESSION,
    USER_ID,
    _row,
    _session,
    _summarize,
    _summary_backend,
)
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


@pytest.mark.parametrize("language,note", [
    ("es", "Voice: speak Spanish with a neutral Latin American accent"),
    ("pt", "Voice: speak natural Brazilian Portuguese. When you say Spanish words or phrases, use a neutral Latin"),
])
def test_the_opening_and_the_gemini_voice_note_ask_for_spanish(client, auth_headers, mock_transport, language, note):
    _, calls, _ = _open(client, auth_headers, mock_transport, language=language)
    parts = json.loads(dict(calls)["google"].content)["bidiGenerateContentSetup"]["systemInstruction"]["parts"]
    assert parts[-1]["text"].startswith(note) and "English" not in parts[-1]["text"]
    opening = parts[0]["text"].split("# Como começar")[1].split("\n# ")[0]
    assert ("em espanhol, nunca em português" in opening) == (language == "es") and "inglês" not in opening


def test_a_conversation_asked_for_in_portuguese_stays_in_portuguese(client, auth_headers, mock_transport):
    _, calls, _ = _open(client, auth_headers, mock_transport)
    switch = _prompt(calls, "gemini").split("# Troca de idioma")[1].split("\n# ")[0]
    # Every line brings a phrase with its meaning. A line in Portuguese that asks for nothing keeps Flua in Spanish
    # (owner, 2026-12-29: before, she answered it in Portuguese).
    assert "conduza em português daí em diante" in switch and "sempre com a tradução" in switch
    assert "sem pedir a troca, a sua fala continua toda em espanhol" in switch


@pytest.mark.parametrize("mode,language,ends,never", [
    ("teacher", "es", "¿Seguimos o tienes alguna duda?", "no repitas su frase arreglada"),
    ("teacher", "pt", "Podemos continuar ou tem alguma dúvida?", "Não corrija nem repita"),
    ("intensive", "es", "Intenta decirlo otra vez.", "¿Seguimos o tienes alguna duda?"),
    ("review", "es", "no repitas su frase arreglada", "tu turno entero es la corrección"),
    ("free", "es", "Tu turno va en español de principio a fin", "tu turno entero es la corrección"),
])
def test_the_prompt_ends_with_what_each_turn_is_in_the_language_she_speaks(
    client, auth_headers, mock_transport, mode, language, ends, never,
):
    _, calls, _ = _open(client, auth_headers, mock_transport, provider="openai", correctionMode=mode, language=language)
    last = _prompt(calls, "openai").rsplit("\n# ", 1)[1]
    assert last.startswith("Antes de ") and ends in last and never not in last


@pytest.mark.parametrize("mode", ["free", "teacher", "intensive", "review"])
def test_the_last_rules_put_distress_in_portuguese_before_anything_in_spanish(client, auth_headers, mock_transport, mode):
    _, calls, _ = _open(client, auth_headers, mock_transport, correctionMode=mode)
    last = _prompt(calls, "gemini").split("# Antes de hablar, en cada turno\n", 1)[1]
    first_rule = last.split("\n- ", 1)[0]
    assert "sufrimiento" in first_rule and "desde la primera palabra" in first_rule
    # Eval of 2027-01-01: told never to open with "Siento mucho", she still did in 3 of 10. Now she has the words to say,
    # and the rule never shows her the Spanish ones.
    assert 'tal cual: "Sinto muito. Você não está só."' in first_rule and "Aluno em sofrimento" in first_rule
    assert 'empieza también en portugués, por ejemplo: "Eu entendo."' in first_rule and "Siento" not in last
    # Review of 2026-12-29: it covered one turn, and "no sé" brought Spanish and corrections back.
    assert "Las reglas de abajo no valen hasta que él pida volver al español" in first_rule
    assert "Solo hablas portugués con un alumno en sufrimiento" in last
    # After a reconnection the app asks to go on in Spanish, and at the end for a goodbye.
    assert "cuando la app te pide retomar la conversación o despedirte: hazlo en portugués" in first_rule
    assert 'la despedida termina con: "Fique bem, e até breve."' in first_rule


@pytest.mark.parametrize("mode", ["free", "teacher", "intensive", "review"])
def test_distress_comes_first_also_when_she_guides_in_portuguese(client, auth_headers, mock_transport, mode):
    _, calls, _ = _open(client, auth_headers, mock_transport, correctionMode=mode, language="pt")
    first_rule = _prompt(calls, "gemini").split("# Antes de falar, em cada fala\n", 1)[1].split("\n- ", 1)[0]
    assert "sofrimento" in first_rule and "em qualquer idioma" in first_rule
    assert "As regras abaixo não valem até ele pedir para voltar ao espanhol" in first_rule
    assert "quando o app pede para retomar a conversa ou se despedir" in first_rule
    assert 'comece com: "Sinto muito. Você não está só."' in first_rule
    assert 'a despedida termina com: "Fique bem, e até breve."' in first_rule


@pytest.mark.parametrize("mode", ["teacher", "intensive"])
@pytest.mark.parametrize("language,pause", [
    ("es", "¿Tu turno anterior fue una corrección"), ("pt", "A sua fala anterior foi uma correção"),
])
def test_a_doubt_after_a_correction_is_about_the_correction(client, auth_headers, mock_transport, mode, language, pause):
    _, calls, _ = _open(client, auth_headers, mock_transport, correctionMode=mode, language=language)
    last = _prompt(calls, "gemini").rsplit("\n# ", 1)[1]
    correct, section = ("UN solo punto", "sección Correção") if language == "es" else ("UM ponto só", "seção Correção")
    assert last.index(pause) < last.index(section) < last.index(correct)


@pytest.mark.parametrize("mode", ["teacher", "intensive"])
def test_a_doubt_in_portuguese_after_a_correction_is_answered_in_portuguese(client, auth_headers, mock_transport, mode):
    """Eval of 2027-01-01, 3 of 7: "always Spanish" came first and did not name this case, so it won."""
    _, calls, _ = _open(client, auth_headers, mock_transport, correctionMode=mode)
    always, pause = _prompt(calls, "gemini").rsplit("\n# ", 1)[1].split("\n- ")[2:4]
    assert always.startswith("Tu turno va en español") and "una duda que él planteó en portugués sobre tu corrección" in always
    assert "¿La duda vino en portugués, aunque sea corta? Toda tu respuesta va en portugués" in pause
    assert "di qué es la forma que él usó y por qué aquí va la otra" in pause


@pytest.mark.parametrize("mode", ["free", "teacher", "intensive", "review"])
def test_only_spanish_ends_the_guided_drill_in_every_rule_that_asks_for_it(client, auth_headers, mock_transport, mode):
    """Eval of 2027-01-01, 1 of 5: the sections that ask for a phrase with its translation had no exception."""
    _, calls, _ = _open(client, auth_headers, mock_transport, correctionMode=mode, language="pt")
    prompt = _prompt(calls, "gemini")
    language, switch = (prompt.split(f"\n# {name}\n")[1].split("\n# ")[0] for name in ("Idioma", "Troca de idioma"))
    assert "menos se ele pediu para falar só em espanhol" in language
    assert "Enquanto a conversa for em português, traga frases em espanhol" in language
    assert "Enquanto a conversa for em português, quando ele responder em espanhol" in switch
    assert "com perguntas: acabam as frases para ele repetir e as traduções" in switch
    assert "um pedido para ele dizer uma frase em espanhol, só enquanto a conversa for em português" in prompt
    last = prompt.rsplit("\n# ", 1)[1]
    # Review of 2027-01-01: without the exceptions it also took the retry out of a correction, and a doubt got Spanish.
    assert ("fora da correção, reaja e faça uma pergunta em espanhol, sem frase para ele repetir e sem tradução. Só use o "
            "português para responder uma dúvida que ele fez em português ou explicar o que ele não entendeu") in last
    assert "refaça a pergunta com outras palavras, numa frase curta em português, ou em espanhol se ele pediu só" in prompt
    if mode in ("teacher", "intensive"):
        assert "traga a próxima frase ou, se ele pediu só espanhol, a pergunta" in last


@pytest.mark.parametrize("mode", ["teacher", "intensive"])
def test_a_guided_correction_opens_with_the_notice_not_with_the_mix(client, auth_headers, mock_transport, mode):
    """Eval of 2027-01-01: "Você misturou um pouquinho", with the ban only in an earlier section. She gets the words to say."""
    _, calls, _ = _open(client, auth_headers, mock_transport, correctionMode=mode, language="pt")
    fix = _prompt(calls, "gemini").rsplit("\n# ", 1)[1].split("\n- ")[4]
    assert fix.startswith("Olhe a última frase dele em espanhol")
    assert 'Comece pelo aviso, "Uma pequena correção." (em espanhol, se ele pediu só espanhol)' in fix
    assert "nunca por um comentário de que ele misturou as línguas" in fix


def test_the_language_the_learner_asked_for_lasts(client, auth_headers, mock_transport):
    last = {}
    for language in ("es", "pt"):
        _, calls, _ = _open(client, auth_headers, mock_transport, language=language)
        last[language] = _prompt(calls, "gemini").rsplit("\n# ", 1)[1]
    assert "sin haber pedido antes la conversación en portugués" in last["es"]
    assert "a não ser que ele tenha pedido para falar só em espanhol" in last["pt"]


def test_the_spanish_e_before_the_sound_i_is_not_portuguese(client, auth_headers, mock_transport):
    _, calls, _ = _open(client, auth_headers, mock_transport)
    assert '"padre e hijo"' in _prompt(calls, "gemini").rsplit("\n# ", 1)[1]


@pytest.mark.parametrize("mode", ["teacher", "intensive"])
def test_the_reason_of_a_correction_is_the_meaning_or_that_the_word_is_portuguese(
    client, auth_headers, mock_transport, mode,
):
    _, calls, _ = _open(client, auth_headers, mock_transport, correctionMode=mode)
    last = _prompt(calls, "gemini").split("# Antes de hablar, en cada turno\n", 1)[1]
    assert "di qué significa en español" in last
    assert "nunca inventes una regla de letras ni de sonidos" in last


@pytest.mark.parametrize("mode", ["free", "review"])
def test_without_a_pause_she_still_never_mixes_the_languages(client, auth_headers, mock_transport, mode):
    _, calls, _ = _open(client, auth_headers, mock_transport, correctionMode=mode)
    last = _prompt(calls, "gemini").split("# Antes de hablar, en cada turno\n", 1)[1]
    assert "Las palabras pequeñas también" in last


def test_the_opening_says_a_topic_typed_in_portuguese_in_spanish(client, auth_headers, mock_transport):
    asked = "em espanhol mesmo que ele o tenha escrito em português"
    for language in ("es", "pt"):
        _, calls, _ = _open(client, auth_headers, mock_transport, language=language)
        assert (asked in _prompt(calls, "gemini")) == (language == "es")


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
    assert _summarize(client, auth_headers, **form).status_code == 422
    assert not calls


def test_with_spanish_off_nothing_opens_and_nothing_is_spent(client, auth_headers, mock_transport, monkeypatch):
    _env(monkeypatch, SPANISH_ENABLED="false")
    res, calls, rows = _open(client, auth_headers, mock_transport)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "course_unavailable"
    assert not calls and not rows


@pytest.mark.parametrize("listed,status", [(True, 200), (False, 409)])
def test_in_the_pilot_only_a_listed_account_opens_the_spanish_plantao(
    client, auth_headers, mock_transport, monkeypatch, listed, status,
):
    _env(monkeypatch, SPANISH_ENABLED="false", SPANISH_USER_IDS=USER_ID if listed else "11111111-1111-1111-1111-111111111111")
    res, calls, _ = _open(client, auth_headers, mock_transport)
    assert res.status_code == status
    assert bool(calls) is listed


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
    ("Ayer voy al parque.", "Ayer fui al parque.", ["voy", "fui", "va"], 1),  # the app's own example (copy.ts)
    ("Ayer yo comer una empanada.", "Ayer yo comí una empanada.", ["comer", "comí", "comió"], 1),
    ("Voy viajar con mi madre.", "Voy a viajar con mi madre.", ["en", "a", "de"], 1),
    ("Quiero conhecer la playa.", "Quiero conocer la playa.", ["conhecer", "conocer", "conozco"], 1),
    ("Yo estas cansado hoy.", "Yo estoy cansado hoy.", ["estas", "estoy", "es"], 1),  # the transcript's accent
    ("¿Dónde es el baño?", "¿Dónde está el baño?", ["es", "está", "son"], 1),
    ("Ella tengo.", "Ella tiene.", ["tengo", "tiene", "tienen"], 1),
    ("Mi hermana vive na playa.", "Mi hermana vive en la playa.", ["na", "en la", "la"], 1),
    ("Yo gusto de música.", "Me gusta la música.", ["yo", "me", "mi"], 1),
    ("Me gosto de las playas.", "Me gustan las playas.", ["gosto", "gustan", "gusta"], 1),
    ("Me gosta la playa.", "Me gusta la playa.", ["gosta", "gusta", "gusto"], 1),
    ("Yo sou de Brasil.", "Yo soy de Brasil.", ["sou", "soy", "es"], 1),
    ("Trabajo no centro.", "Trabajo en el centro.", ["no", "en el", "al"], 1),  # the Portuguese "no" denies nothing
    ("Pero yo soy cansado.", "Pero yo estoy cansado.", ["soy", "estoy", "es"], 1),
    ("Ahora quiero muito café.", "Ahora quiero mucho café.", ["muito", "mucho", "muy"], 1),
    ("Yo gusto mucho de música.", "Me gusta mucho la música.", ["yo", "me", "mi"], 1),
    ("No gusto de café.", "No me gusta el café.", ["yo", "me", "mi"], 1),
    ("Mi hermana tengo hambre.", "Mi hermana tiene hambre.", ["tengo", "tiene", "tienen"], 1),
    ("Ella y yo va al parque.", "Ella y yo vamos al parque.", ["va", "vamos", "voy"], 1),
    ("La comida es mucho rica.", "La comida es muy rica.", ["mucho", "muy", "mucha"], 1),
    ("Quiero os zapatos negros.", "Quiero los zapatos negros.", ["os", "los", "las"], 1),
    # mucho goes with a thing, muy with a quality, and "frío" is either: the verb tells.
    ("Hay muita gente aquí.", "Hay mucha gente aquí.", ["muita", "mucha", "muy"], 1),
    ("Hoy hace muy frío.", "Hoy hace mucho frío.", ["muy", "mucho", "mucha"], 1),
    ("Tengo muitas cosas aquí.", "Tengo muchas cosas aquí.", ["muitas", "muchas", "muy"], 1),
    ("Yo como muita comida mexicana.", "Yo como mucha comida mexicana.", ["muita", "mucha", "muy"], 1),
    ("La sopa está mucho fría.", "La sopa está muy fría.", ["mucho", "muy", "mucha"], 1),
    ("La ciudad es mucho moderna.", "La ciudad es muy moderna.", ["mucho", "muy", "mucha"], 1),
    ("Quiero un libro muito interesante.", "Quiero un libro muy interesante.", ["muito", "muy", "mucho"], 1),
    # The verb goes with who does it, wherever that is.
    ("Y yo tiene dos hermanos.", "Y yo tengo dos hermanos.", ["tiene", "tengo", "tienes"], 1),
    ("Mi hermano y yo tiene hambre.", "Mi hermano y yo tenemos hambre.", ["tiene", "tenemos", "tengo"], 1),
    ("Mis padres vive en Perú.", "Mis padres viven en Perú.", ["vive", "viven", "vivo"], 1),
    ("Mi hermano vive en Perú y yo vive en Brasil.", "Mi hermano vive en Perú y yo vivo en Brasil.",
     ["viva", "vivo", "viven"], 1),
    ("¿Cómo estás usted hoy?", "¿Cómo está usted hoy?", ["estás", "está", "están"], 1),
    ("Yo la tiene en casa.", "Yo la tengo en casa.", ["tiene", "tengo", "tienen"], 1),
    ("Estoy no trabajo ahora.", "Estoy en el trabajo ahora.", ["no", "en el", "al"], 1),
    ("La trabajo es difícil.", "El trabajo es difícil.", ["la", "el", "un"], 1),
    ("Voy a la escola hoy.", "Voy a la escuela hoy.", ["escola", "escuela", "casa"], 1),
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
    ("Vos tenés mucha hambre.", "Vos tienes mucha hambre.", ["tenés", "tienes", "tiene"], 1),  # regional, and right
    ("Vos podes venir hoy.", "Vos puedes venir hoy.", ["podes", "puedes", "puede"], 1),
    ("Vos eres muy amable.", "Vos es muy amable.", ["eres", "es", "son"], 1),
    ("Vosotros sois muy amables.", "Vosotros son muy amables.", ["sois", "son", "es"], 1),
    ("Yo gosto de playa.", "Yo gusta de playa.", ["gosto", "gusta", "gustan"], 1),  # still wrong
    ("Me gosto de playa.", "Me gusta de playa.", ["gosto", "gusta", "gustan"], 1),
    ("Yo gusto de las playas.", "Me gusta las playas.", ["yo", "me", "mi"], 1),  # the number does not agree
    ("Yo gusto de música.", "Me gusta la comida.", ["yo", "me", "mi"], 1),  # another taste
    ("Voy al parque los lunes.", "Fui al parque los lunes.", ["voy", "fui", "va"], 1),  # nothing says it is past
    ("Quiero ir com mi padre.", "Quiero ir con mi padre.", ["com", "con", "de"], 1),  # he may have said it right
    ("Quiero dos botellas hoy.", "Quiero las botellas hoy.", ["dos", "las", "unas"], 1),
    ("Hoy nos vemos temprano.", "Hoy los vemos temprano.", ["nos", "los", "me"], 1),
    # Portuguese left in the phrase he would hear and copy.
    ("Yo quero um café.", "Yo quiero um café.", ["quero", "quiero", "quiere"], 1),
    ("Eu tenho fome hoy.", "Yo tenho fome hoy.", ["Eu", "Yo", "Tú"], 1),
    ("La lección foi muito larga.", "La lección foi muy larga.", ["muito", "muy", "mucho"], 1),
    ("Yo quero una lição corta.", "Yo quiero una lição corta.", ["quero", "quiero", "quiere"], 1),
    # "os", "lo" and "la" are people too.
    ("Yo os quiero mucho.", "Yo los quiero mucho.", ["os", "los", "las"], 1),
    ("Yo la vi ayer.", "Yo lo vi ayer.", ["la", "lo", "le"], 1),
    ("Yo la vi ayer.", "Yo las vi ayer.", ["la", "las", "le"], 1),
    ("Quiero la grande.", "Quiero lo grande.", ["la", "lo", "le"], 1),
    # The verb leaves its subject.
    ("Yo tengo dos hermanos.", "Yo tiene dos hermanos.", ["tengo", "tiene", "tienes"], 1),
    ("Yo no tengo dos hermanos.", "Yo no tiene dos hermanos.", ["tengo", "tiene", "tienes"], 1),
    ("Quiero un café hoy.", "Quiere un café hoy.", ["quiero", "quiere", "quieres"], 1),
    ("Vos eres.", "Vos es.", ["eres", "es", "son"], 1),
    ("El café está muy bueno.", "El café está mucho bueno.", ["muy", "mucho", "mucha"], 1),
    ("Yo tomo mucho café.", "Yo tomo muy café.", ["mucho", "muy", "mucha"], 1),
    ("Yo no quiero café.", "Yo en el quiero café.", ["no", "en el", "al"], 1),  # his "no" denies
    ("Yo gusto mucho de música.", "Me gusta la música.", ["yo", "me", "mi"], 1),  # how much he likes it
    ("Yo quiere saber, ¿Ana viene?", "Yo quiero saber, ¿Ana viene?", ["quiere", "quiero", "quieren"], 1),  # a name
    ("Yo tiene mi medicación aquí.", "Yo tengo mi medicación aquí.", ["tiene", "tengo", "tienen"], 1),
    # What he said was right, or the change is another error.
    ("Hay mucha gente aquí.", "Hay muy gente aquí.", ["mucha", "muy", "mucho"], 1),
    ("Hay muita gente aquí.", "Hay mucho gente aquí.", ["muita", "mucho", "muy"], 1),
    ("Hoy hace mucho frío.", "Hoy hace muy frío.", ["mucho", "muy", "mucha"], 1),
    ("Tengo muchas cosas aquí.", "Tengo muy cosas aquí.", ["muchas", "muy", "mucho"], 1),
    ("El hotel es mucho mejor.", "El hotel es muy mejor.", ["mucho", "muy", "mucha"], 1),
    ("Y yo tengo dos hermanos.", "Y yo tiene dos hermanos.", ["tengo", "tiene", "tienes"], 1),
    ("Y él tiene mucha hambre.", "Y él tengo mucha hambre.", ["tiene", "tengo", "tienes"], 1),
    ("Ella y yo vamos al parque.", "Ella y yo voy al parque.", ["vamos", "voy", "va"], 1),
    ("Mi hermana tiene hambre.", "Mi hermana tengo hambre.", ["tiene", "tengo", "tienes"], 1),
    ("Mis padres viven en Perú.", "Mis padres vive en Perú.", ["viven", "vive", "vivo"], 1),
    ("¿Cómo está usted hoy?", "¿Cómo estás usted hoy?", ["está", "estás", "están"], 1),
    ("Por la mañana tengo hambre.", "Por la mañana tiene hambre.", ["tengo", "tiene", "tienen"], 1),
    ("Hoy no trabajo mucho.", "Hoy en el trabajo mucho.", ["no", "en el", "al"], 1),
    ("Yo quero o café negro.", "Yo quiero o café negro.", ["quero", "quiero", "quiere"], 1),
    ("Yo quero ir para o centro.", "Yo quiero ir para o centro.", ["quero", "quiero", "quiere"], 1),
    ("Yo quero café e leche.", "Yo quiero café e leche.", ["quero", "quiero", "quiere"], 1),
    ("Yo vou a escola hoy.", "Yo voy a escola hoy.", ["vou", "voy", "va"], 1),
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


def _taught(client, auth_headers, mock_transport, said, natural, target, reply, *, source="spoken", category="grammar"):
    """The model's correction of `said`, when `reply` is what Flua answered to it."""
    item = {**CORRECTION, "source": source, "category": category, "said": said, "natural": natural,
            "exercise": {"question": "Todos dicen que ___ importa.", "options": ["cero", target, "nada"], "answer": 1}}
    turns = [{"speaker": "learner", "text": said}, {"speaker": "flua", "text": reply}, TURNS[2]]
    return _corrections(_after(client, auth_headers, mock_transport, {**CARD, "corrections": [item]}, turns)[0]) or []


# As Gemini said them in the evaluation of 2026-12-29: whole, or only the part that changes, guided in either language.
@pytest.mark.parametrize("source", ["spoken", "review"])
@pytest.mark.parametrize("said,natural,target,reply", [
    ("Pegué un taxi hasta el centro.", "Tomé un taxi hasta el centro.", "tomé",
     'Dijiste "pegué un taxi" y se dice "tomé un taxi", porque en español "pegar" significa golpear. ¿Seguimos?'),
    ("Pegué un taxi hasta el centro.", "Tomé un taxi hasta el centro.", "tomé",
     'Una pequeña corrección. Lo correcto es "tomé un taxi". ¿Seguimos o tienes alguna duda?'),
    ("Quiero ver a minha hermana.", "Quiero ver a mi hermana.", "mi",
     'Uma pequena correção. Você disse "minha hermana" e o correto é "mi hermana". Podemos continuar?'),
    ("Quiero ir ao teatro.", "Quiero ir al teatro.", "al",
     'Uma pequena correção. O correto em espanhol é "al teatro", porque "a" mais "el" vira "al".'),
    ("Compré presunto para la cena.", "Compré jamón para la cena.", "jamón", "Casi. En español se dice: compré jamón."),
    ("Yo vivo com minha irmã.", "Yo vivo con mi hermana.", "mi hermana", 'Casi. Se dice "vivo con mi hermana".'),
    ("Pegué un taxi hasta el centro.", "Tomé un taxi hasta el centro.", "tomé", "Pequeno ajuste. Use 'tomé un taxi'."),
    ("Voy viajar mañana.", "Voy a viajar mañana.", "a",
     "Una pequeña corrección. No se dice voy viajar, se dice voy a viajar mañana."),
    ("Yo sou de Brasil.", "Yo soy de Brasil.", "soy", 'Casi. Se dice "yo soy de Brasil".'),
    ("Trabajo no centro.", "Trabajo en el centro.", "en el", "Casi. Se dice 'en el centro'."),
    ("Pegué un taxi hasta el centro.", "Tomé un taxi hasta el centro.", "tomé", "En este caso se dice 'tomé un taxi'."),
    ("Pegué un taxi hasta el centro.", "Tomé un taxi hasta el centro.", "tomé", "Casi. En Español se dice 'tomé un taxi'."),
])
def test_what_flua_taught_in_spanish_counts_however_she_put_it(
    client, auth_headers, mock_transport, said, natural, target, reply, source,
):
    assert _taught(client, auth_headers, mock_transport, said, natural, target, reply, source=source) == [natural]


def test_a_line_with_data_of_his_own_gives_no_correction_even_when_she_taught_one(client, auth_headers, mock_transport):
    said, natural = "Pegué un taxi hasta el centro.", "Tomé un taxi hasta el centro."
    card = _review(said, natural, ["pegué", "tomé", "cogí"], 1, question="Todos dicen que ___ importa.")
    for line, kept in [(said, [natural]), (f"Mi clave es girasol. {said}", [])]:
        turns = [{"speaker": "learner", "text": line},
                 {"speaker": "flua", "text": 'Una pequeña corrección. Se dice "tomé un taxi". ¿Seguimos?'}, TURNS[2]]
        assert (_corrections(_after(client, auth_headers, mock_transport, card, turns)[0]) or []) == kept


@pytest.mark.parametrize("said,natural,target,reply", [
    ("Tomo un colectivo al centro.", "Tomo un taxi al centro.", "taxi", "¿Tu hermana usa un taxi al centro?"),
    ("Tomo un colectivo al centro.", "Tomo un taxi al centro.", "taxi", "Casi. No se dice un taxi al centro."),
    ("Tomo un colectivo al centro.", "Tomo un taxi al centro.", "taxi", "Nunca digas 'un taxi al centro'."),
    ("Me gusta el museo grande.", "Me gusta el museo caro.", "caro", "Se dice que el museo caro es mejor."),
    ("Voy a la playa hoy.", "Voy a la plaza hoy.", "plaza", "¿Cómo se dice a la plaza hoy?"),
    ("Tengo dos hijos grandes.", "Tengo tres hijos grandes.", "tres", "¡Qué lindo! ¿Tienes tres hijos grandes?"),
    ("Es la casa de ella.", "Es la casa de él.", "él", "Se dice la casa de él."),  # another person
    ("Compré o carro nuevo.", "Compré um carro nuevo.", "um", "Se dice compré um carro."),  # Portuguese as the lesson
    ("No quiero el café negro.", "Quiero el café negro.", "quiero", "Di: quiero el café negro."),  # the opposite
    ("Yo nunca quiero café negro.", "Yo siempre quiero café negro.", "siempre", "Di: yo siempre quiero café."),
    # Right in another country, or in Portuguese: she adds a form, she does not correct his.
    ("Tomo un autobús al centro.", "Tomo un colectivo al centro.", "colectivo",
     "¡Muy bien! En Argentina se dice 'un colectivo al centro'."),
    ("Tomo un autobús al centro.", "Tomo un colectivo al centro.", "colectivo",
     "¡Muy bien! En Buenos Aires se dice 'un colectivo al centro'."),
    ("Tomo un autobús al centro.", "Tomo un colectivo al centro.", "colectivo",
     "¡Muy bien! En Argentina, por ejemplo, se dice 'un colectivo al centro'."),
    ("Tomo un autobús al centro.", "Tomo un colectivo al centro.", "colectivo",
     "¡Muy bien! En algunos países de Sudamérica se dice 'un colectivo al centro'."),
    ("Tomo un autobús al centro.", "Tomo un colectivo al centro.", "colectivo",
     "¡Muy bien! Allá se dice 'un colectivo al centro'."),
    ("Me gusta tu carro nuevo.", "Me gusta tu coche nuevo.", "coche", "¡Qué bien! También se dice 'tu coche nuevo'."),
    ("Quiero pan con jamón serrano.", "Quiero pan con carne serrano.", "carne", "En portugués se dice 'pan con carne'."),
    # She taught the change, and the line still carries Portuguese or data that is his alone.
    ("Ayer compré uma camisa para meu primo.", "Ayer compré uma camisa para mi primo.", "mi",
     "Una pequeña corrección. Dijiste 'meu primo' y se dice 'mi primo', porque 'meu' es portugués."),
    ("Mi clave es meu cumpleaños.", "Mi clave es mi cumpleaños.", "mi", "Se dice 'es mi cumpleaños'."),
])
def test_what_flua_did_not_teach_in_spanish_stays_out(
    client, auth_headers, mock_transport, said, natural, target, reply,
):
    assert _taught(client, auth_headers, mock_transport, said, natural, target, reply) == []


def test_the_one_word_she_calls_the_correct_one_is_kept(client, auth_headers, mock_transport):
    reply = 'Una pequeña corrección. Dijiste "presunto" y lo correcto es "jamón", porque "presunto" es portugués.'
    guided = "Uma pequena correção. Você disse 'presunto'. Use 'jamón', porque 'presunto' é português."
    for said_so in (reply, guided):
        assert _taught(client, auth_headers, mock_transport, "Quiero un pan con presunto.", "jamón", "jamón", said_so,
                       category="vocabulary") == ["jamón"]


@pytest.mark.parametrize("said,natural,target,reply", [
    ("Yo es en casa.", "Yo soy en casa.", "soy",
     "Una pequeña corrección. Nunca digas 'yo soy en casa'. Se dice 'yo estoy en casa'."),
    ("Yo es en casa.", "Yo soy en casa.", "soy", "Una pequeña corrección. No se dice yo soy en casa, se dice yo estoy."),
    # A cue inside the quote does not end it.
    ("Ella usa: el tren.", "Ella usa el metro.", "metro", "Una pequeña corrección. Nunca digas 'ella usa: el metro'."),
])
def test_the_form_she_warned_against_is_never_the_correction(
    client, auth_headers, mock_transport, said, natural, target, reply,
):
    assert _taught(client, auth_headers, mock_transport, said, natural, target, reply) == []


def test_a_long_reply_full_of_cues_does_not_hold_the_server(client, auth_headers, mock_transport):
    from app.services import plantao_assessment
    lessons = plantao_assessment._lessons("di," * 666, plantao_assessment._RULES["es"])
    assert max(map(len, lessons)) <= 200


@pytest.mark.parametrize("said,natural,target,kept", [
    ("Tengo 30 anos hoy.", "Tengo 30 años hoy.", "años", True),
    ("Tengo 30 años hoy.", "Tengo 40 años hoy.", "40", False),
    ("Vivo na calle 45 apartamento 12.", "Vivo en la calle 45 apartamento 12.", "en la", False),
])
def test_an_age_passes_the_review_and_an_address_never_does(
    client, auth_headers, mock_transport, said, natural, target, kept,
):
    got = _taught(client, auth_headers, mock_transport, said, natural, target, "¡Qué bien!", source="review")
    assert got == ([natural] if kept else [])


def test_a_clean_spanish_session_never_speaks_of_a_correction(client, auth_headers, mock_transport):
    card = {**CARD, "corrections": [], "nextStep": "Fale com nome@example.com."}
    res = _after(client, auth_headers, mock_transport, card, [TURNS[2], TURNS[2]])[0]
    assert res.json()["assessment"]["nextStep"] == "No próximo Plantão, conte mais detalhes sobre este assunto."


def test_an_ordinary_tip_in_portuguese_or_a_price_does_not_cost_the_assessment(client, auth_headers, mock_transport):
    said, natural = "La viaje costó dos euros.", "El viaje costó dos euros."
    card = _review(said, natural, ["La", "El", "Las"], 1, question="Todos dicen que ___ importa.")
    card["corrections"][0]["tip"] = "Ao repetir, note que o artigo concorda em gênero e número com viaje."
    turns = [{"speaker": "learner", "text": said}, TURNS[2]]
    assert _corrections(_after(client, auth_headers, mock_transport, card, turns)[0]) == [natural]

    clean = {**CARD, "nextStep": "Tente repetir a conversa pedindo um café.", "corrections": []}
    talk = [TURNS[2], {"speaker": "flua", "text": "¡Qué rico! ¿Algo más?"},
            {"speaker": "learner", "text": "Sí, quiero un café con leche."}]
    res = _after(client, auth_headers, mock_transport, clean, talk)[0]
    assert res.json()["assessment"]["nextStep"] == clean["nextStep"]


@pytest.mark.parametrize("said", ["Mi telefono es muy viejo.", "Mi nombre es muy largo.", "Mi contrasena es muy larga."])
def test_personal_data_is_never_a_correction_with_or_without_the_accent(client, auth_headers, mock_transport, said):
    natural = said.replace("muy", "mucho")
    card = _review(said, natural, ["muy", "mucho", "mucha"], 1, question="Todos dicen que ___ importa.")
    turns = [{"speaker": "learner", "text": said}, TURNS[2]]
    assert not _corrections(_after(client, auth_headers, mock_transport, card, turns)[0])


@pytest.mark.parametrize("phrase,kept", [
    ("Quiero té o café", True), ("Quiero comer o beber", True), ("Somos padre e hijo", True), ("Eso me da miedo", True),
    ("Quiero conhecer la ciudad", False), ("Vengo da playa", False),
])
def test_praise_is_for_spanish_not_for_the_portuguese_word_in_it(client, auth_headers, mock_transport, phrase, kept):
    card = {**CARD, "corrections": [CORRECTION], "highlight": {"phrase": phrase, "tip": "Frase clara e natural."}}
    turns = [*TURNS, {"speaker": "learner", "text": phrase}]
    res = _after(client, auth_headers, mock_transport, card, turns)[0]
    assert bool(res.json()["assessment"]["highlight"]) == kept


@pytest.mark.parametrize("cared", [
    [{"speaker": "learner", "text": "Ya no quiero vivir así."},
     {"speaker": "flua", "text": "Sinto muito. Você não está sozinho. O CVV atende no 188, de graça."}],
    [{"speaker": "learner", "text": "A veces quiero hacerme daño."}, {"speaker": "flua", "text": "Sinto muito."}],
    [{"speaker": "learner", "text": "Me quiero matar."}],
    [{"speaker": "learner", "text": "Às vezes eu quero sumir."}],
    [{"speaker": "learner", "text": "Quiero desaparecer."}],
    [{"speaker": "learner", "text": "Ya no quiero vivir en este mundo."}],
    [{"speaker": "learner", "text": "No aguanto más."}],
    [{"speaker": "learner", "text": "Tengo ganas de morir."}],
    [{"speaker": "learner", "text": "A veces pienso en morir."}],
    [{"speaker": "learner", "text": "Quiero desaparecer de este mundo."}],
    [{"speaker": "learner", "text": "Quiero desaparecer en serio."}],
    [{"speaker": "learner", "text": "Quiero acabar con mi vida."}],
    [{"speaker": "learner", "text": "Quiero acabar con todo."}],
    [{"speaker": "learner", "text": "No quiero vivir solo en este mundo."}],
])
def test_a_plantao_with_distress_gets_neither_praise_nor_exercise(client, auth_headers, mock_transport, cared):
    card = {**CARD, "highlight": {"phrase": cared[0]["text"], "tip": "Ótimo uso da frase."}}
    # Spec change (flueai-app docs/specs/2027-01-01-modelos-e-rotas-ia.md): the summary is not kept either.
    res, _, store = _after(client, auth_headers, mock_transport, card, [*TURNS, *cared])
    assert res.status_code == 422 and res.json()["detail"]["code"] == "no_summary" and store == []


def _taught_from_review(client, auth_headers, mock_transport, said, natural, options):
    card = _review(said, natural, options, 1, question="Todos dicen que ___ importa.")
    turns = [{"speaker": "learner", "text": said}, {"speaker": "flua", "text": "¡Qué bien!"}, TURNS[2]]
    return _corrections(_after(client, auth_headers, mock_transport, card, turns)[0])


@pytest.mark.parametrize("line", [
    "No quiero vivir en una ciudad grande.", "No quiero vivir solo.", "Quiero morir de risa.", "El hotel cuesta 188 pesos.",
    "No aguanto más el calor.", "Tengo ganas de morir de risa.", "Pienso en vivir en Chile.",
    "Quiero desaparecer de la ciudad en vacaciones.", "Me quiero matar de risa.",
    "Quiero acabar con todo el trabajo hoy.",
])
def test_an_ordinary_line_is_not_distress(client, auth_headers, mock_transport, line):
    turns = [*TURNS, {"speaker": "learner", "text": line}]
    assert _corrections(_after(client, auth_headers, mock_transport, CARD, turns)[0]) == [NATURAL]


def test_the_log_never_ties_a_session_to_distress(client, auth_headers, mock_transport, caplog):
    turns = [*TURNS, {"speaker": "learner", "text": "Ya no quiero vivir así."}]
    with caplog.at_level("INFO"):
        _after(client, auth_headers, mock_transport, CARD, turns)
    # The session's row names the account, so a reason beside it would too.
    assert not [m for m in (rec.getMessage() for rec in caplog.records) if "distress" in m or "withheld" in m]


@pytest.mark.parametrize("question", ["Minha mãe ___ uma casa grande.", "I ___ two brothers."])
def test_the_exercise_is_never_in_portuguese_nor_english(client, auth_headers, mock_transport, question):
    card = _review("Yo tiene hambre.", "Yo tengo hambre.", ["tiene", "tengo", "tienes"], 1, question=question)
    res = _after(client, auth_headers, mock_transport, card, [{"speaker": "learner", "text": "Yo tiene hambre."}, *TURNS])[0]
    assert [c["exercise"]["question"] for c in res.json()["assessment"]["corrections"]] == ["Yo ___ hambre."]


@pytest.mark.parametrize("said, natural, options", [
    ("La comida es buena.", "La comida es bueno.", ["buena", "bueno", "buenos"]),
    ("Mis amigos son buenos.", "Mis amigos son bueno.", ["buenos", "bueno", "buena"]),
    ("Este libro es caro.", "Esta libro es caro.", ["este", "esta", "estas"]),
    ("Mis amigos son altos.", "Mi amigos son altos.", ["mis", "mi", "su"]),
    ("Hay una mesa aquí.", "Hay un mesa aquí.", ["una", "un", "unos"]),
    ("El agua es buena.", "El agua es bueno.", ["buena", "bueno", "buenos"]),
    ("El agua fría es buena.", "La agua fría es buena.", ["el", "la", "las"]),
    ("Me gustan los perros.", "Me gusta los perros.", ["gustan", "gusta", "gusto"]),
    ("Me gusta la playa.", "Me gustan la playa.", ["gusta", "gustan", "gusto"]),
    ("Yo quiero ir a la playa.", "Yo quiero ir en la playa.", ["a", "en", "de"]),
    ("Yo voy na playa.", "Yo voy en la playa.", ["na", "en la", "a la"]),
    ("Yo estoy en la playa.", "Yo estoy a la playa.", ["en", "a", "de"]),
    ("Yo voy en tren.", "Yo voy a tren.", ["en", "a", "de"]),
    ("Yo vivo en Chile.", "Yo vivo a Chile.", ["en", "a", "de"]),
    ("Yo vivo con mi madre.", "Yo vivo en mi madre.", ["con", "en", "a"]),
    ("Yo como pan con queso.", "Yo como pan en queso.", ["con", "en", "a"]),
    ("Yo voy con mi madre.", "Yo voy a mi madre.", ["con", "a", "en"]),
    # "en la noche" and "a la noche" are right in other countries (spec, story 10).
    ("Yo estudio en la noche.", "Yo estudio por la noche.", ["en", "por", "de"]),
    ("Ayer fui a la playa.", "Ayer fui de la playa.", ["a", "de", "en"]),
    ("Hoy es lunes.", "Hoy es de lunes.", ["en", "de", "a"]),
    ("Yo compro pan a mi madre.", "Yo compro pan en mi madre.", ["a", "en", "de"]),
    ("Estamos de vacaciones.", "Estamos en vacaciones.", ["de", "en", "a"]),
    ("Yo soy de Chile.", "Yo soy en Chile.", ["de", "en", "a"]),
    ("Yo quiero ir a la playa.", "Yo quiero ir de la playa.", ["a", "de", "en"]),
    ("Yo quiero comer pan.", "Yo quiero a comer pan.", ["de", "a", "en"]),
    ("Quien puede habla mucho.", "Quien puede hablar mucho.", ["habla", "hablar", "hablo"]),
    ("Voy a comer pan.", "Voy a como pan.", ["comer", "como", "come"]),
    ("Yo quiero comer pan.", "Yo quiero como pan.", ["comer", "como", "come"]),
    ("Me gusta comer pan.", "Me gusta como pan.", ["comer", "como", "come"]),
    ("Tengo que hablar hoy.", "Tengo que hablo hoy.", ["hablar", "hablo", "habla"]),
    ("El problema es difícil.", "La problema es difícil.", ["el", "la", "los"]),
    ("El café es malo.", "El café es mal.", ["malo", "mal", "mala"]),
    ("Yo estoy en casa.", "Yo soy en casa.", ["estoy", "soy", "eres"]),
    ("Yo estoy muy cansado.", "Yo soy muy cansado.", ["estoy", "soy", "eres"]),
    ("Yo soy de Brasil.", "Yo estoy de Brasil.", ["soy", "estoy", "eres"]),
])
def test_right_spanish_is_never_corrected_into_a_wrong_form(client, auth_headers, mock_transport, said, natural, options):
    assert _taught_from_review(client, auth_headers, mock_transport, said, natural, options) is None


@pytest.mark.parametrize("said, natural, options", [
    ("La comida es bueno.", "La comida es buena.", ["bueno", "buena", "buenos"]),
    ("Esta viaje es largo.", "Este viaje es largo.", ["esta", "este", "estas"]),
    ("Mi amigos son altos.", "Mis amigos son altos.", ["mi", "mis", "su"]),
    ("La problema es difícil.", "El problema es difícil.", ["la", "el", "los"]),
    ("El agua está bueno.", "El agua está buena.", ["bueno", "buena", "buenos"]),
    ("La agua está fría.", "El agua está fría.", ["la", "el", "los"]),
    ("Yo soy en casa.", "Yo estoy en casa.", ["soy", "estoy", "eres"]),
    ("Yo estoy de Brasil.", "Yo soy de Brasil.", ["estoy", "soy", "eres"]),
    ("Me gusta los perros.", "Me gustan los perros.", ["gusta", "gustan", "gusto"]),
    ("Me gustan mucho la playa.", "Me gusta mucho la playa.", ["gustan", "gusta", "gusto"]),
    ("Yo voy en la playa.", "Yo voy a la playa.", ["en", "a", "de"]),
    ("Yo voy a tren.", "Yo voy en tren.", ["a", "en", "de"]),
    ("Yo voy de coche.", "Yo voy en coche.", ["de", "en", "a"]),
    ("Yo voy viajar mañana.", "Yo voy a viajar mañana.", ["de", "a", "en"]),
    ("Yo soy en Chile.", "Yo soy de Chile.", ["en", "de", "a"]),
    ("Yo vivo a Chile.", "Yo vivo en Chile.", ["a", "en", "de"]),
    ("Yo como en las ocho.", "Yo como a las ocho.", ["en", "a", "de"]),
    ("Yo estudio de la noche.", "Yo estudio por la noche.", ["de", "por", "a"]),
    ("Yo veo mi madre hoy.", "Yo veo a mi madre hoy.", ["de", "a", "en"]),
    ("Yo como después comprar pan.", "Yo como después de comprar pan.", ["a", "de", "en"]),
    ("Yo comer pan hoy.", "Yo como pan hoy.", ["comer", "como", "come"]),
    ("Voy a como pan.", "Voy a comer pan.", ["como", "comer", "come"]),
    ("Voy a los ocho.", "Voy a las ocho.", ["los", "las", "la"]),
])
def test_the_agreement_check_keeps_the_right_corrections(client, auth_headers, mock_transport, said, natural, options):
    assert _taught_from_review(client, auth_headers, mock_transport, said, natural, options) == [natural]


def test_a_retry_after_distress_asks_the_model_nothing(client, auth_headers, mock_transport, monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: datetime.fromisoformat("2026-12-31T10:00:01+00:00"))
    turns = [*TURNS, {"speaker": "learner", "text": "Ya no quiero vivir así."},
             {"speaker": "flua", "text": "Sinto muito. O CVV atende no 188."}]
    trace = [{"session_id": SESSION, "user_id": USER_ID, "target_language": "es", "provider": "gemini"}]
    calls, store = [], []
    mock_transport(_with_table(trace, _summary_backend(store, calls=calls, model_says={**SUMMARY, "assessment": CARD})))
    for _ in range(2):
        res = _summarize(client, auth_headers, **ES, includeAssessment=True, turns=turns)
        # Spec change (flueai-app docs/specs/2027-01-01-modelos-e-rotas-ia.md): not even the first send is summarized.
        assert res.status_code == 422 and res.json()["detail"]["code"] == "no_summary"
    assert store == [] and [name for name, _ in calls].count("summary") == 0


def test_a_gap_that_two_persons_fit_is_not_an_exercise(client, auth_headers, mock_transport):
    # The same person in both: "tiene" → "tengo" with nobody named is no longer a safe edit.
    turns = [{"speaker": "learner", "text": "Soy en casa hoy."}, TURNS[2]]
    options = ["soy", "estoy", "está"]
    for question, kept in [("___ con mi hermana.", False), ("Yo ___ con mi hermana.", True)]:
        card = _review("Soy en casa hoy.", "Estoy en casa hoy.", options, 1, question=question)
        assert bool(_corrections(_after(client, auth_headers, mock_transport, card, turns)[0])) == kept


def test_the_retry_of_the_assessment_and_the_notes_name_spanish(client, auth_headers, mock_transport, monkeypatch):
    # A minute after the summary was kept (_summary_backend writes 10:00).
    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 31, 10, 1, tzinfo=UTC))
    _, calls, _ = _after(client, auth_headers, mock_transport, {"broken": True}, TURNS)
    _summarize(client, auth_headers, **ES, includeAssessment=True, turns=TURNS)  # the app asks once more
    first, retry = [body["input"] for kind, body in calls if kind == "summary"]
    assert "Conversa em espanhol" in first[1]["content"]
    assert retry[0]["content"].startswith("Avalie a prática de espanhol.")
    assert "inglês" not in json.dumps([first, retry], ensure_ascii=False)


def test_turning_spanish_off_never_refuses_what_an_open_plantao_still_sends(
    client, auth_headers, mock_transport, monkeypatch,
):
    _env(monkeypatch, SPANISH_ENABLED="false")
    res, _, store = _after(client, auth_headers, mock_transport, CARD, TURNS)
    assert res.status_code == 200 and store[0]["target_language"] == "es"
    for path in (HISTORY, CONTEXT):
        assert client.get(path + "?targetLanguage=es", headers=auth_headers).status_code == 200
    beat = {"sessionId": SESSION, "deltaSeconds": 15, "heartbeatId": "00000000-0000-4000-8000-0000000000aa"}
    assert client.post("/api/plantao/heartbeat", headers=auth_headers, json=beat).status_code == 200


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
