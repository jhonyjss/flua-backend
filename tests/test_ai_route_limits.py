"""Every AI route has a ceiling (flueai-app docs/specs/2027-01-01-modelos-e-rotas-ia.md). Seam: the HTTP routes, with
the providers and Supabase faked at the network. A refused request must reach no provider: that is what costs."""
import base64
import json

import httpx
import pytest

from tests.conftest import make_token
from tests.test_plantao import USER_ID

OTHER_USER = "00000000-0000-0000-0000-0000000000aa"
MP3 = b"ID3audio"


@pytest.fixture()
def providers(mock_transport):
    """Every provider answers. `calls` holds the requests they got; `role` is the account's in profiles."""
    calls: list[httpx.Request] = []
    state = {"role": "student", "seconds": 1.0}

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "test.supabase.co":
            if "learning_profiles" in request.url.path:
                return httpx.Response(200, json=[state["profile"]] if "profile" in state else [])
            if "profiles" in request.url.path:
                return httpx.Response(200, json=[{"id": USER_ID, "role": state["role"]}])
            return httpx.Response(200, json=[])
        calls.append(request)
        if host == "api.openai.com" and request.url.path == "/v1/responses":
            return httpx.Response(200, json={"output_text": "Hi!"})
        if host == "api.openai.com":
            return httpx.Response(200, json={"words": []})
        if host == "texttospeech.googleapis.com":
            return httpx.Response(200, json={"audioContent": base64.b64encode(MP3).decode()})
        if host == "api.deepgram.com" and request.url.path == "/v1/listen":
            alt = {"transcript": "hello", "confidence": 0.9}
            return httpx.Response(200, json={
                "metadata": {"duration": state["seconds"]}, "results": {"channels": [{"alternatives": [alt]}]}})
        if host in ("api.deepgram.com", "api.elevenlabs.io"):
            return httpx.Response(200, content=MP3)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "{}"}]})

    mock_transport(handler)
    handler.calls, handler.state = calls, state
    return handler


@pytest.fixture()
def clock(monkeypatch):
    """The limiter's clock, moved by hand."""
    from app.core import rate_limit

    now = [1_000_000.0]
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: now[0])
    return now


def _sent(request: httpx.Request) -> dict:
    return json.loads(request.content)


# ── /api/voice/chat ──────────────────────────────────────────────────

def _chat(client, headers, messages, **extra):
    return client.post("/api/voice/chat", headers=headers, json={"messages": messages, **extra})


def test_the_voice_chat_ignores_the_answer_length_the_client_asks_for(client, auth_headers, providers):
    assert _chat(client, auth_headers, [{"role": "user", "content": "Hi"}], maxTokens=100_000).status_code == 200
    assert _sent(providers.calls[0])["max_output_tokens"] == 512


def test_the_voice_chat_sends_only_the_last_forty_turns(client, auth_headers, providers):
    turns = [{"role": "user", "content": f"line {n}"} for n in range(1, 101)]
    assert _chat(client, auth_headers, turns).status_code == 200
    said = [m["content"] for m in _sent(providers.calls[0])["input"] if m["role"] == "user"]
    assert (said[0], said[-1], len(said)) == ("line 61", "line 100", 40)


def test_the_voice_chat_sends_at_most_24000_characters_and_keeps_the_newest(client, auth_headers, providers):
    turns = [{"role": "user", "content": str(n) * 4000} for n in range(1, 9)]  # 32,000 characters
    turns[1]["content"] = "2"  # one more than the six whole turns that fit
    assert _chat(client, auth_headers, turns).status_code == 200
    said = [m["content"] for m in _sent(providers.calls[0])["input"] if m["role"] == "user"]
    assert [text[0] for text in said] == ["3", "4", "5", "6", "7", "8"]


# ── /api/avatar/* ────────────────────────────────────────────────────

def _speak(client, headers, text="Hello!", **extra):
    return client.post("/api/avatar/speak", headers=headers, json={"text": text, **extra})


@pytest.mark.parametrize("provider", ["elevenlabs", "deepgram"])
def test_a_learner_who_asks_for_a_dearer_voice_hears_google(client, auth_headers, providers, provider):
    res = _speak(client, auth_headers, ttsProvider=provider, voiceId="sarah")
    assert res.status_code == 200
    assert res.json()["provider"] == "google"
    assert [r.url.host for r in providers.calls] == ["texttospeech.googleapis.com"]
    assert _sent(providers.calls[0])["voice"]["name"] == "en-US-Chirp3-HD-Kore"


@pytest.mark.parametrize(("provider", "host"), [("elevenlabs", "api.elevenlabs.io"), ("deepgram", "api.deepgram.com")])
def test_an_admin_still_picks_the_voice_provider(client, auth_headers, providers, provider, host):
    providers.state["role"] = "admin"
    res = _speak(client, auth_headers, ttsProvider=provider, voiceId="sarah")
    assert res.json()["provider"] == provider
    assert [r.url.host for r in providers.calls] == [host]


def test_a_learner_speaks_up_to_5000_characters_at_once(client, auth_headers, providers):
    assert _speak(client, auth_headers, "a" * 5000).status_code == 200
    spoken = len(providers.calls)
    res = _speak(client, auth_headers, "a" * 5001)
    assert (res.status_code, res.json()["detail"]["code"]) == (422, "speak_text_too_long")
    assert len(providers.calls) == spoken


def test_the_talking_head_speaks_up_to_5000_characters_at_once(client, auth_headers, providers):
    def send(size):
        return client.post("/api/avatar/tts-whisper", headers=auth_headers, json={"text": "a" * size})

    assert send(5000).status_code == 200
    spoken = len(providers.calls)
    assert send(5001).status_code == 422
    assert len(providers.calls) == spoken


def test_an_admin_speaks_a_longer_text(client, auth_headers, providers):
    providers.state["role"] = "admin"
    assert _speak(client, auth_headers, "a" * 5001).status_code == 200


def test_a_learner_has_20000_spoken_characters_a_day_across_both_speech_routes(client, auth_headers, providers):
    for _ in range(3):
        assert _speak(client, auth_headers, "a" * 5000).status_code == 200
    res = client.post("/api/avatar/tts-whisper", headers=auth_headers, json={"text": "a" * 5000})
    assert res.status_code == 200
    spoken = len(providers.calls)
    assert _speak(client, auth_headers, "a").status_code == 429
    assert client.post("/api/avatar/tts-whisper", headers=auth_headers, json={"text": "a"}).status_code == 429
    assert len(providers.calls) == spoken
    other = {"Authorization": f"Bearer {make_token(OTHER_USER)}"}
    assert _speak(client, other, "a").status_code == 200  # each account has its own


def test_an_admin_has_no_daily_speech_limit(client, auth_headers, providers):
    providers.state["role"] = "admin"
    for _ in range(5):
        assert _speak(client, auth_headers, "a" * 5000).status_code == 200


@pytest.mark.parametrize("field", [{"voiceId": "../../v1/user"}, {"languageCode": "en-US/x"}])
def test_a_voice_or_language_that_is_not_a_name_is_refused(client, auth_headers, providers, field):
    assert _speak(client, auth_headers, **field).status_code == 422
    assert client.post("/api/avatar/tts-whisper", headers=auth_headers, json={"text": "Hi", **field}).status_code == 422
    assert providers.calls == []


# ── /api/ai/transcribe ───────────────────────────────────────────────

PCM_MAX = 2_000_000
FILE_MAX = 500_000


def _transcribe_json(client, headers, size=200, **extra):
    audio = base64.b64encode(b"\0" * size).decode()
    return client.post("/api/ai/transcribe", headers=headers, json={"audio": audio, **extra})


def _transcribe_file(client, headers, size=200, **data):
    return client.post("/api/ai/transcribe", headers=headers, data=data,
                       files={"audio": ("clip.webm", b"\0" * size, "audio/webm")})


def _score(client, headers, size=3, kind="audio/x-m4a", content=None):
    return client.post("/api/ai/score-repeat", headers=headers, data={"phrase": "Hello"},
                       files={"audio": ("take.m4a", content or b"\0" * size, kind)})


@pytest.mark.parametrize(("send", "most"), [(_transcribe_json, PCM_MAX), (_transcribe_file, FILE_MAX), (_score, FILE_MAX)],
                         ids=["json", "multipart", "score-repeat"])
def test_audio_up_to_the_cap_is_transcribed_and_one_more_byte_is_refused(client, auth_headers, providers, send, most):
    assert send(client, auth_headers, most).json()["transcript"] == "hello"
    assert len(providers.calls) == 1
    assert send(client, auth_headers, most + 1).status_code == 413
    assert len(providers.calls) == 1


@pytest.mark.parametrize("path", ["transcribe", "score-repeat"])
@pytest.mark.parametrize("kind", ["application/json", "Application/JSON; charset=utf-8", "text/plain"])
def test_an_upload_can_never_tell_deepgram_to_download_an_address(client, auth_headers, providers, path, kind):
    # Deepgram reads a JSON body as the address of a file, with its own far larger cap.
    body = b'{"url": "https://evil.test/10h.mp3"}'
    client.post(f"/api/ai/{path}", headers=auth_headers, data={"phrase": "Hello"}, files={"audio": ("take.m4a", body, kind)})
    assert [r.headers["content-type"] for r in providers.calls] == ["application/octet-stream"]


@pytest.mark.parametrize("kind", ["audio/x-m4a", "audio/mp4", "audio/webm;codecs=opus", "video/mp4"])
def test_a_real_recording_keeps_its_type(client, auth_headers, providers, kind):
    assert _score(client, auth_headers, kind=kind).status_code == 200
    assert providers.calls[0].headers["content-type"] == kind.split(";")[0]


@pytest.mark.parametrize("send", [_transcribe_file, _score], ids=["transcribe", "score-repeat"])
def test_an_hour_of_audio_a_day_counted_by_its_length_and_not_its_bytes(client, auth_headers, providers, send):
    # Silence compresses to almost nothing: a small file can hold many minutes, and the provider charges the minutes.
    providers.state["seconds"] = 1795.0
    assert send(client, auth_headers, 3000).status_code == 200
    assert send(client, auth_headers, 3000).status_code == 200  # 3,590 s
    assert send(client, auth_headers, 3000).status_code == 429  # 3,000 bytes may hold 20 s: 3,600 is the day
    assert len(providers.calls) == 2


def test_a_learner_repeats_two_hundred_sentences_a_day(client, auth_headers, providers, clock):
    providers.state["seconds"] = 6.0
    for _ in range(200):
        clock[0] += 60
        assert _score(client, auth_headers, 100_000).status_code == 200


def test_a_provider_that_fails_does_not_use_the_learners_day(client, auth_headers, mock_transport):
    mock_transport(lambda request: httpx.Response(503 if "deepgram" in request.url.host else 200, json=[]))
    for _ in range(20):
        assert _score(client, auth_headers, 400_000).status_code == 502


def test_a_body_sent_in_chunks_stops_at_the_cap(client, auth_headers, providers):
    def chunks():  # no Content-Length to read first
        for _ in range(100):
            yield b"x" * 1_000_000

    headers = {**auth_headers, "content-type": "application/json"}
    assert client.post("/api/ai/transcribe", headers=headers, content=chunks()).status_code == 413
    assert providers.calls == []


@pytest.mark.parametrize("send", [_transcribe_json, _transcribe_file], ids=["json", "multipart"])
def test_the_language_cannot_add_parameters_to_the_provider_call(client, auth_headers, providers, send):
    assert send(client, auth_headers, language="en&callback=https://evil.test").status_code == 422
    assert providers.calls == []


@pytest.mark.parametrize("language", ["en", "en-US", "pt-BR", "es", "multi"])
def test_the_languages_the_site_sent_still_work(client, auth_headers, providers, language):
    assert _transcribe_json(client, auth_headers, language=language).status_code == 200


@pytest.mark.parametrize("rate", [8000, 48000])
def test_the_sample_rates_of_speech_are_accepted(client, auth_headers, providers, rate):
    assert _transcribe_json(client, auth_headers, sampleRate=rate).status_code == 200


@pytest.mark.parametrize("rate", [7999, 48001])
def test_a_sample_rate_out_of_range_is_refused(client, auth_headers, providers, rate):
    assert _transcribe_json(client, auth_headers, sampleRate=rate).status_code == 422
    assert providers.calls == []


@pytest.mark.parametrize("content", [b"not json", b"[]", b"{}"])
def test_a_broken_body_is_refused_and_is_not_a_server_error(client, auth_headers, providers, content):
    headers = {**auth_headers, "content-type": "application/json"}
    assert client.post("/api/ai/transcribe", headers=headers, content=content).status_code == 422


# ── /api/ai/speech-correct ───────────────────────────────────────────

def _correct(client, headers, **body):
    return client.post("/api/ai/speech-correct", headers=headers, json=body)


def test_only_an_admin_runs_the_local_speech_pipeline(client, auth_headers, providers):
    # It computes on the machine's only processor, where the Plantões of other learners run.
    assert _correct(client, auth_headers, raw_transcription="I am here").status_code == 403
    providers.state["role"] = "admin"
    assert _correct(client, auth_headers, raw_transcription="I am here").status_code == 200


def test_the_server_never_downloads_an_address_the_client_sends(client, auth_headers, providers):
    providers.state["role"] = "admin"
    assert _correct(client, auth_headers, audio_url="http://a.test/x.wav").status_code == 422
    assert _correct(client, auth_headers, audio_url="http://a.test/x.wav", raw_transcription="I am here").status_code == 200
    assert providers.calls == []


# ── the text routes ──────────────────────────────────────────────────

LONG = ["word"] * 101
TEXT_ROUTES = {
    "grammar-analysis": {"userMessage": "Hi"},
    "evaluate-lesson": {"sessionId": "s", "lessonId": "l"},
    "tutor/respond": {"message": "Hi"},
    "conversation-response": {"userMessage": "Hi"},
    "help-answer": {"npcQuestion": "Hi?"},
    "learning-recommendations": {},
    "validate-objective": {"userMessage": "Hi", "keyPhrases": ["Hi"]},
    "generate-suggestions": {"npcMessage": "Hi"},
    "dynamic-examples": {"topic": "Travel"},
}
TOO_BIG = [
    ("grammar-analysis", {"expectedPhrases": LONG}),
    ("grammar-analysis", {"expectedPhrases": ["a" * 501]}),
    ("grammar-analysis", {"topicContext": "a" * 501}),
    ("grammar-analysis", {"previousMistakes": LONG}),
    ("evaluate-lesson", {"turns": [{"role": "student", "text": "a"}] * 2001}),
    ("evaluate-lesson", {"phraseScores": [1] * 501}),
    ("evaluate-lesson", {"lessonContext": {"title": "a" * 501}}),
    ("evaluate-lesson", {"lessonContext": {"grammarFocus": "a" * 501}}),
    ("evaluate-lesson", {"lessonContext": {"vocabulary": ["a" * 501]}}),
    ("evaluate-lesson", {"language": "a" * 41}),
    ("tutor/respond", {"language": "a" * 41}),
    ("conversation-response", {"conversationHistory": [{"role": "user", "message": "a" * 4001}]}),
    ("conversation-response", {"learningFocus": "a" * 501}),
    ("conversation-response", {"studentInterests": LONG}),
    ("conversation-response", {"lessonContext": {"keyPhrases": LONG}}),
    ("conversation-response", {"lessonContext": {"completedTopics": LONG}}),
    ("conversation-response", {"lessonContext": {"pendingTopics": LONG}}),
    ("conversation-response", {"lessonContext": {"grammarPoint": "a" * 501}}),
    ("help-answer", {"lessonContext": {"vocabularyWords": LONG}}),
    ("help-answer", {"lessonContext": {"currentTopic": "a" * 501}}),
    ("learning-recommendations", {"grammarProgress": [{"topic": "a"}] * 101}),
    ("learning-recommendations", {"grammarProgress": [{"topic": "a" * 501}]}),
    ("learning-recommendations", {"sessionHistory": [{"lessonId": "a"}] * 501}),
    ("validate-objective", {"keyPhrases": LONG}),
    ("validate-objective", {"userLevel": "a" * 41}),
    ("generate-suggestions", {"scenario": "a" * 501}),
    ("generate-suggestions", {"suggestionCount": 6}),
    ("generate-suggestions", {"lessonContext": {"keyPhrases": LONG}}),
    ("dynamic-examples", {"topic": "a" * 501}),
    ("dynamic-examples", {"previousExamples": LONG}),
    ("dynamic-examples", {"count": 11}),
    ("dynamic-examples", {"count": 0}),
]


@pytest.mark.parametrize(("route", "extra"), TOO_BIG, ids=[f"{r}-{next(iter(e))}-{n}" for n, (r, e) in enumerate(TOO_BIG)])
def test_an_oversized_text_request_is_refused_before_the_model(client, auth_headers, providers, route, extra):
    res = client.post(f"/api/ai/{route}", headers=auth_headers, json={**TEXT_ROUTES[route], **extra})
    assert res.status_code == 422
    assert providers.calls == []


@pytest.mark.parametrize(("route", "extra"), [
    ("grammar-analysis", {"expectedPhrases": ["word"] * 100}),
    ("learning-recommendations", {"grammarProgress": [{"topic": "a"}] * 100}),
    ("evaluate-lesson", {"turns": [{"role": "student", "text": "I like it"}] * 2000}),
    ("evaluate-lesson", {"phraseScores": [1] * 500}),
    ("generate-suggestions", {"suggestionCount": 5}), ("dynamic-examples", {"count": 10}),
], ids=lambda value: value if isinstance(value, str) else next(iter(value)))
def test_a_request_at_the_limit_passes(client, auth_headers, providers, route, extra):
    res = client.post(f"/api/ai/{route}", headers=auth_headers, json={**TEXT_ROUTES[route], **extra})
    assert res.status_code == 200


@pytest.mark.parametrize("route", [r for r in TEXT_ROUTES if r not in ("evaluate-lesson", "tutor/respond")])
def test_the_fields_of_a_request_add_up_to_24000_characters_at_most(client, auth_headers, providers, route):
    # Each one fits its own limit; the model is paid for the sum.
    lists = {"grammar-analysis": "expectedPhrases", "validate-objective": "keyPhrases", "dynamic-examples": "keyPhrases"}
    phrases = ["a" * 500] * 50
    extra = ({lists[route]: phrases} if route in lists
             else {"grammarProgress": [{"topic": text} for text in phrases]} if route == "learning-recommendations"
             else {"lessonContext": {"keyPhrases": phrases}})
    res = client.post(f"/api/ai/{route}", headers=auth_headers, json={**TEXT_ROUTES[route], **extra})
    assert res.status_code == 422
    assert providers.calls == []


def test_a_huge_learning_profile_does_not_reach_the_text_tutor(client, auth_headers, providers):
    providers.state["profile"] = {"user_id": USER_ID, "learning_goal": "g" * 700_000, "weaknesses": ["w" * 9000] * 300,
                                  "preferred_explanation_language": "p" * 9000}
    assert client.post("/api/ai/tutor/respond", headers=auth_headers, json={"message": "Hi"}).status_code == 200
    claude = next(r for r in providers.calls if r.url.host == "api.anthropic.com")
    system = _sent(claude)["system"]
    assert (system.count("g" * 300), system.count("g" * 301)) == (1, 0)
    assert len(system) < 10_000


@pytest.mark.parametrize("field", [
    {"learning_goal": "a" * 301}, {"weaknesses": ["a"] * 31}, {"strengths": ["a" * 121]}, {"native_language": "a" * 41},
    {"preferred_explanation_language": "a" * 41},
])
def test_a_learning_profile_too_big_is_refused(client, auth_headers, providers, field):
    assert client.patch("/api/users/me/learning/profile", headers=auth_headers, json=field).status_code == 422


def test_a_long_class_keeps_talking_because_only_the_last_turns_go_to_the_model(client, auth_headers, providers):
    history = [{"role": "user", "message": f"<turn {n}>"} for n in range(1, 301)]
    res = client.post("/api/ai/conversation-response", headers=auth_headers,
                      json={"userMessage": "Hi", "conversationHistory": history})
    assert res.status_code == 200
    sent = providers.calls[0].content.decode()
    assert "<turn 281>" in sent and "<turn 300>" in sent and "<turn 280>" not in sent


# ── the day ──────────────────────────────────────────────────────────

DAILY = {
    "voice-chat": (200, lambda c, h: _chat(c, h, [{"role": "user", "content": "Hi"}])),
    "transcribe": (400, _transcribe_json),
    "score-repeat": (500, _score),
    "text": (300, lambda c, h: c.post("/api/ai/help-answer", headers=h, json={"npcQuestion": "Hi?"})),
}


@pytest.mark.parametrize(("per_day", "send"), DAILY.values(), ids=DAILY.keys())
def test_an_account_has_a_daily_ceiling_that_opens_again(client, auth_headers, providers, clock, per_day, send):
    for _ in range(per_day):
        clock[0] += 60  # never the per-minute limit
        assert send(client, auth_headers).status_code == 200
    clock[0] += 60
    reached = len(providers.calls)
    assert send(client, auth_headers).status_code == 429
    assert len(providers.calls) == reached
    other = {"Authorization": f"Bearer {make_token(OTHER_USER)}"}
    assert send(client, other).status_code == 200
    clock[0] += 86_400
    assert send(client, auth_headers).status_code == 200


def test_the_text_routes_share_one_daily_ceiling(client, auth_headers, providers, clock):
    for _ in range(300):
        clock[0] += 60
        client.post("/api/ai/help-answer", headers=auth_headers, json={"npcQuestion": "Hi?"})
    clock[0] += 60
    for route, body in TEXT_ROUTES.items():
        assert client.post(f"/api/ai/{route}", headers=auth_headers, json=body).status_code == 429, route


# ── Deepgram keeps nothing for training ──────────────────────────────

def test_every_deepgram_call_opts_out_of_model_training(client, auth_headers, providers):
    providers.state["role"] = "admin"
    _transcribe_json(client, auth_headers)
    _transcribe_file(client, auth_headers)
    _score(client, auth_headers)
    _speak(client, auth_headers, ttsProvider="deepgram")
    deepgram = [r.url for r in providers.calls if r.url.host == "api.deepgram.com"]
    assert [url.path for url in deepgram] == ["/v1/listen", "/v1/listen", "/v1/listen", "/v1/speak"]
    assert [url.params.get("mip_opt_out") for url in deepgram] == ["true"] * 4
