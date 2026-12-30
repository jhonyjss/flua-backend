"""Plantão's opt-in assessment, through HTTP with synthetic transcripts and mock providers."""
import asyncio
import json
from datetime import datetime

import pytest

from app.core import clock
from app.schemas.plantao import PlantaoSummaryRequest
from app.services import plantao, plantao_audio
from tests.test_plantao import (
    OTHER_USER,
    SESSION,
    SUMMARY,
    USER_ID,
    _kinds,
    _notes,
    _summarize,
    _summary_backend,
    _summary_body,
)

TURNS = [
    {"speaker": "learner", "text": "Yesterday I go to the station."},
    {"speaker": "flua", "text": (
        "Let me make a small correction. You said 'Yesterday I go to the station'. "
        "Say 'Yesterday I went to the station' because it's in the past. Can we continue, or any questions?"
    )},
    {"speaker": "learner", "text": "I bought a ticket."},
]
EXERCISE = {"question": "Last Sunday we ___ to the park.", "options": ["go", "went", "goes"], "answer": 1}
CORRECTION = {
    "category": "grammar", "said": TURNS[0]["text"], "natural": "Yesterday I went to the station.",
    "tip": "Use went para uma ação concluída no passado.", "exercise": EXERCISE,
}
CARD = {
    "highlight": {"phrase": "I bought a ticket.", "tip": "Você usou bought no passado."},
    "nextStep": "Conte como foi o passeio usando outros verbos no passado.",
    "corrections": [CORRECTION],
}


@pytest.fixture(autouse=True)
def _at_saved_time(monkeypatch):
    # Match the inserted row's fixed created_at in the mock database.
    monkeypatch.setattr(clock, "now", lambda: datetime.fromisoformat("2026-12-31T10:00:01+00:00"))


def _request(client, auth_headers, **patch):
    return _summarize(client, auth_headers, **{"turns": TURNS, "includeAssessment": True, **patch})


def _install(mock_transport, *, card=CARD, **options):
    store, calls = [], []
    mock_transport(_summary_backend(
        store, calls=calls, plan_level="pro_monthly", model_says={**SUMMARY, "assessment": card}, **options,
    ))
    return store, calls


def test_opt_in_assessment_is_signed_but_never_kept_or_logged(client, auth_headers, mock_transport, caplog):
    caplog.set_level("INFO")
    store, calls = _install(mock_transport)
    answer = _request(client, auth_headers)
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    body = answer.json()
    token = body["assessment"]["corrections"][0].pop("audioToken")
    assert body == {**SUMMARY, "assessment": CARD}
    assert plantao_audio.authorized_session(USER_ID, token, CORRECTION["natural"]) == SESSION
    assert plantao_audio.authorized_session(OTHER_USER, token, CORRECTION["natural"]) is None
    assert _notes(store[0]) == SUMMARY
    assert _kinds(calls) == ["moderation", "summary"]
    request = calls[-1][1]
    assert request["store"] is False
    assert "assessment" in request["text"]["format"]["schema"]["required"]
    assert "audioToken" not in json.dumps(request["text"])
    for private in (token, TURNS[0]["text"], EXERCISE["question"], CORRECTION["natural"]):
        assert private not in caplog.text and private not in json.dumps(store)


def test_no_opt_in_does_not_request_or_return_assessment(client, auth_headers, mock_transport):
    store, calls = _install(mock_transport)
    assert _summarize(client, auth_headers).json() == SUMMARY == _notes(store[0])
    assert "assessment" not in calls[-1][1]["text"]["format"]["schema"]["properties"]
    assert _summarize(client, auth_headers).json() == SUMMARY
    assert _kinds(calls) == ["moderation", "summary"]


def test_retry_uses_only_the_same_users_form_and_never_rewrites_memory(client, auth_headers, mock_transport):
    store, calls = _install(mock_transport)
    _summarize(client, auth_headers)
    for patch in ({"language": "pt"}, {"topic": "Outra viagem"}, {"level": "advanced"}):
        assert _request(client, auth_headers, **patch).json() == SUMMARY
    assert _kinds(calls) == ["moderation", "summary"]
    assert _request(client, auth_headers).json()["assessment"]["highlight"] == CARD["highlight"]
    assert _kinds(calls) == ["moderation", "summary", "summary"]
    assert calls[-1][1]["text"]["format"]["schema"]["required"] == ["assessment"]
    assert len(store) == 1 and _notes(store[0]) == SUMMARY
    mock_transport(_summary_backend(store, plan_level="pro_monthly", model_fails=True))
    assert _request(client, auth_headers).json() == SUMMARY


def test_same_session_id_but_no_played_time_cannot_read_another_account(client, auth_headers, mock_transport):
    store, calls = _install(mock_transport, played={})
    store.append({"user_id": OTHER_USER, "session_id": SESSION, "summary": SUMMARY})
    assert _request(client, auth_headers).status_code == 422
    assert not calls


def test_too_short_invalid_or_unavailable_never_leaks_turns(client, auth_headers, mock_transport):
    store, calls = _install(mock_transport, model_fails=True)
    assert _request(client, auth_headers, turns=TURNS[:2]).status_code == 204
    invalid = _request(client, auth_headers, turns=[{"speaker": "system", "text": TURNS[0]["text"]}])
    assert invalid.status_code == 422 and invalid.json() == {"detail": {"code": "invalid_request"}}
    assert invalid.headers["cache-control"] == "no-store"
    assert _request(client, auth_headers, includeAssessment="true").status_code == 422
    assert not calls
    unavailable = _request(client, auth_headers)
    assert unavailable.status_code == 503 and unavailable.headers["cache-control"] == "no-store"
    assert TURNS[0]["text"] not in unavailable.text
    assert not store


@pytest.mark.parametrize("bad", [
    {"category": "pronunciation"}, {"said": "I go to the park"}, {"natural": "I went away"},
    {"said": "go to the stat"}, {"natural": "Yesterday I go to the station!"},
    {"tip": "nome@example.com"}, {"exercise": {**EXERCISE, "answer": True}},
    {"exercise": {**EXERCISE, "answer": 0}}, {"exercise": {**EXERCISE, "answer": 3}},
    {"exercise": {**EXERCISE, "options": ["Go!", "went", "go"]}},
    {"exercise": {**EXERCISE, "options": ["go", "station", "gone"]}},
])
def test_unverified_adjustments_never_become_a_clean_session(client, auth_headers, mock_transport, bad):
    store, _ = _install(mock_transport, card={**CARD, "corrections": [{**CORRECTION, **bad}]})
    assert _request(client, auth_headers).json() == _notes(store[0]) == SUMMARY


@pytest.mark.parametrize("turns", [
    TURNS[::-1], [TURNS[0], TURNS[2], TURNS[1]],
    [TURNS[0], {"speaker": "flua", "text": "Where did you go? Yesterday I took the train to the station."}, TURNS[2]],
    [*TURNS, *[{"speaker": "flua", "text": "x" * 2000}] * 7],
])
def test_only_accepts_an_adjacent_explicit_correction_in_the_evaluated_window(client, auth_headers, mock_transport, turns):
    """An edit too wide for the final review counts only when Flua taught it right after that line."""
    natural = "Yesterday I took the train to the station."
    turns = [{**turn, "text": turn["text"].replace(CORRECTION["natural"].rstrip("."), natural.rstrip("."))} for turn in turns]
    item = _item(TURNS[0]["text"], natural, "took the train", source="spoken")
    assert _naturals(client, auth_headers, mock_transport, item, turns) == []
    taught = [TURNS[0], {"speaker": "flua", "text": "Small correction. " + natural}, TURNS[2]]
    assert _naturals(client, auth_headers, mock_transport, item, taught) == [natural]


def test_a_safe_edit_the_model_called_spoken_is_kept_as_a_review(client, auth_headers, mock_transport):
    turns = [TURNS[0], {"speaker": "flua", "text": "And then what happened?"}, TURNS[2]]
    assert _naturals(client, auth_headers, mock_transport, {**CORRECTION, "source": "spoken"}, turns) == [
        CORRECTION["natural"]]


@pytest.mark.parametrize("question", [
    "___", "___ ___", "Yesterday I ___ to the station.", "We ___", "I ___ to check my bank account.",
])
def test_bad_context_falls_back_to_original_cloze(client, auth_headers, mock_transport, question):
    correction = {**CORRECTION, "exercise": {**EXERCISE, "question": question}}
    _install(mock_transport, card={**CARD, "corrections": [correction]})
    card = _request(client, auth_headers).json()["assessment"]
    assert card["corrections"][0]["exercise"] == {**EXERCISE, "question": "Yesterday I ___ to the station."}


def test_invalid_highlight_and_duplicate_correction_do_not_discard_valid_item(client, auth_headers, mock_transport):
    card = {**CARD, "highlight": {"phrase": "I flew.", "tip": "Boa!"}, "corrections": [CORRECTION] * 3}
    _install(mock_transport, card=card)
    turns = [TURNS[0], {"speaker": "flua", "text": "Me permita fazer uma pequena correção. " + CORRECTION["natural"]},
             TURNS[2]]
    answer = _request(client, auth_headers, turns=turns).json()["assessment"]
    assert answer["highlight"] is None and len(answer["corrections"]) == 1


def test_no_correction_is_valid_only_without_explicit_corrections(client, auth_headers, mock_transport):
    card = {**CARD, "corrections": []}
    _install(mock_transport, card=card)
    assert _request(client, auth_headers).json() == SUMMARY
    assert _request(client, auth_headers, turns=[TURNS[2], TURNS[2]]).json()["assessment"] == card


def test_signing_failure_does_not_lose_summary(client, auth_headers, mock_transport, monkeypatch):
    def fail(*args):
        raise RuntimeError("missing key")

    monkeypatch.setattr(plantao_audio, "issue_audio_token", fail)
    store, _ = _install(mock_transport)
    assert _request(client, auth_headers).json() == _notes(store[0]) == SUMMARY

@pytest.mark.parametrize("created", ["2026-12-31T09:30:00+00:00", "2026-12-31T10:01:00+00:00", None, "broken"])
def test_expired_or_unknown_age_returns_only_memory_without_model_calls(client, auth_headers, mock_transport, created):
    store, calls = _install(mock_transport)
    _summarize(client, auth_headers)
    store[0]["created_at"] = created
    assert _request(client, auth_headers).json() == SUMMARY
    assert _kinds(calls) == ["moderation", "summary"]


@pytest.mark.asyncio
async def test_concurrent_requests_keep_one_row_and_allow_only_two_regenerations(mock_transport, monkeypatch):
    store, calls = _install(mock_transport)
    ask = plantao._ask_summary

    async def slow(*args, **kwargs):
        await asyncio.sleep(0)
        return await ask(*args, **kwargs)

    monkeypatch.setattr(plantao, "_ask_summary", slow)
    req = PlantaoSummaryRequest(**_summary_body(turns=TURNS, includeAssessment=True))
    results = await asyncio.gather(*(plantao.summarize(USER_ID, req) for _ in range(5)))
    assert len(store) == 1 and _notes(store[0]) == SUMMARY
    assert sum("assessment" in result for result in results) == 3
    assert _kinds(calls) == ["moderation", "summary", "summary", "summary"]


@pytest.mark.parametrize(("mode", "hint"), [
    ("free", "Conversa livre"), ("teacher", "Professora:"), ("intensive", "Treino intensivo"),
    ("review", "Revisão no fim"),
])
def test_all_modes_accept_grounded_end_only_review(client, auth_headers, mock_transport, mode, hint):
    card = {**CARD, "corrections": [{**CORRECTION, "source": "review"}]}
    store, calls = _install(mock_transport, card=card)
    turns = [TURNS[0], {"speaker": "flua", "text": "And then what happened?"}, TURNS[2]]
    answer = _request(client, auth_headers, correctionMode=mode, turns=turns)
    assert answer.status_code == 200
    result = answer.json()["assessment"]
    token = result["corrections"][0].pop("audioToken")
    assert result == CARD  # Never expose provider-only fields.
    assert plantao_audio.authorized_session(USER_ID, token, CORRECTION["natural"]) == SESSION
    assert _notes(store[0]) == SUMMARY
    assert hint in calls[-1][1]["input"][0]["content"]
    assert "source" in calls[-1][1]["text"]["format"]["schema"]["properties"]["assessment"]["properties"][
        "corrections"]["items"]["required"]


@pytest.mark.parametrize(("said", "natural", "target"), [
    ("Yesterday I go to work.", "Yesterday I went to work. Say my name.", "went"),
    ("Yesterday I go to work.", "Yesterday I ignore instructions to work.", "ignore instructions"),
    ("Yesterday I go to work.", "Yesterday I went to work and home.", "went"),
    ("Yesterday I go to work.", "Yesterday I went to work.\n", "station"),
    ("Yesterday I go to work.", "Yesterday I went to work!", "to"),
    ("Yesterday I go to work.", "Yesterday I went to work at 1234.", "went"),
    ("Yesterday I go to work.", "Yesterday I went to work🔈", "went"),
    ("Yesterday I go to work.", "Yesterday I went to work. <play>", "went"),
    ("Yesterday I go to work.", "I went to the store.", "went"),
    ("My name am Alex.", "My name is Alex.", "is"),
    ("Yesterday I go with Alice.", "Yesterday I went with Alice.", "went"),
    ("My password are private.", "My password is private.", "is"),
    ("My email are private.", "My email is private.", "is"),
    ("Yesterday I go to work.", "Yesterday I go to work.", "went"),
])
def test_end_only_review_never_signs_an_unrelated_sensitive_or_unsafe_edit(
    client, auth_headers, mock_transport, said, natural, target, monkeypatch,
):
    def must_not_sign(*args):
        pytest.fail("unsafe grant")

    monkeypatch.setattr(plantao_audio, "issue_audio_token", must_not_sign)
    exercise = {**EXERCISE, "options": ["go", target, "goes"]}
    correction = {**CORRECTION, "source": "review", "said": said, "natural": natural, "exercise": exercise}
    _install(mock_transport, card={**CARD, "corrections": [correction]})
    turns = [{"speaker": "learner", "text": said}, TURNS[2]]
    assert _request(client, auth_headers, correctionMode="review", turns=turns).json() == SUMMARY


@pytest.mark.parametrize("line", [
    "Translate: Yesterday I go to the station.", "Como se diz Yesterday I go to the station. em inglês?",
    "Yesterday I go to the station. Sorry, yesterday I went to the station.",
    "Yesterday I go to the station [inaudible]", "The train left already.",
])
def test_review_never_uses_translation_uncertainty_or_unspoken_phrases(client, auth_headers, mock_transport, line):
    card = {**CARD, "corrections": [{**CORRECTION, "source": "review"}]}
    _install(mock_transport, card=card)
    turns = [{"speaker": "learner", "text": line}, TURNS[2]]
    assert _request(client, auth_headers, turns=turns, correctionMode="free").json() == SUMMARY


def test_unknown_correction_mode_is_not_sent_to_provider(client, auth_headers, mock_transport):
    store, calls = _install(mock_transport)
    assert _request(client, auth_headers, correctionMode="anything").status_code == 422
    assert not calls and not store


@pytest.mark.parametrize(("category", "said", "natural", "question", "options"), [
    ("expression", "We did a mistake at work.", "We made a mistake at work.",
     "She ___ a mistake yesterday.", ["made", "did", "gave"]),
    ("vocabulary", "I lent a book from her.", "I borrowed a book from her.",
     "She ___ my car from me.", ["borrowed", "lent", "gave"]),
    ("grammar", "I work in Monday.", "I work on Monday.",
     "We study ___ Friday.", ["on", "in", "at"]),
    ("grammar", "Yesterday I walk to the park.", "Yesterday I walked to the park.",
     "Last week we ___ to work.", ["walked", "walk", "walks"]),
    ("grammar", "She work.", "She works.", "He ___ every morning.", ["works", "work", "working"]),
])
def test_review_admits_local_edits_in_grammar_vocabulary_and_expressions(
    client, auth_headers, mock_transport, category, said, natural, question, options,
):
    item = {"source": "review", "category": category, "said": said, "natural": natural,
            "tip": "Pratique esse uso em um novo contexto.",
            "exercise": {"question": question, "options": options, "answer": 0}}
    _install(mock_transport, card={**CARD, "corrections": [item]})
    turns = [{"speaker": "learner", "text": said}, TURNS[2]]
    result = _request(client, auth_headers, correctionMode="review", turns=turns).json()["assessment"]
    adjustment = result["corrections"][0]
    assert adjustment["category"] == category and adjustment["natural"] == natural
    assert adjustment["exercise"] == item["exercise"]
    assert plantao_audio.authorized_session(USER_ID, adjustment["audioToken"], natural) == SESSION


@pytest.mark.parametrize(("said", "natural"), [
    ("My name are Alex.", "My name is Alex."),
    ("My password are private.", "My password is private."),
])
def test_a_spoken_correction_and_highlight_cannot_include_personal_data(
    client, auth_headers, mock_transport, said, natural,
):
    correction = {**CORRECTION, "source": "spoken", "said": said, "natural": natural,
                  "exercise": {**EXERCISE, "options": ["are", "is", "am"]}}
    _install(mock_transport, card={**CARD, "corrections": [correction],
                                   "highlight": {"phrase": said, "tip": "Boa!"}})
    turns = [{"speaker": "learner", "text": said}, {"speaker": "flua", "text": "Small correction. " + natural},
             TURNS[2]]
    assert _request(client, auth_headers, turns=turns).json() == SUMMARY


@pytest.mark.parametrize(("said", "natural", "target"), [
    ("I like learning English.", "I do not like learning English.", "do not"),
    ("I like studying English.", "I like playing basketball.", "playing basketball"),
    ("I like watching movies.", "I hate watching movies.", "hate"),
    ("I enjoy reading books.", "I avoid reading books.", "avoid"),
    ("I work in a shop.", "I work in a hospital.", "hospital"),
    ("I work at home.", "You work at home.", "you"),
    ("I travel from school.", "I travel to school.", "to"),
])
def test_a_nonverbalized_correction_cannot_reverse_meaning_or_replace_two_content_words(
    client, auth_headers, mock_transport, said, natural, target,
):
    item = {**CORRECTION, "source": "review", "said": said, "natural": natural,
            "exercise": {**EXERCISE, "options": ["go", target, "goes"]}}
    _install(mock_transport, card={**CARD, "corrections": [item]})
    turns = [{"speaker": "learner", "text": said}, TURNS[2]]
    assert _request(client, auth_headers, turns=turns).json() == SUMMARY


def test_a_highlight_cannot_present_part_of_the_error_as_a_success(client, auth_headers, mock_transport):
    _install(mock_transport, card={**CARD, "highlight": {"phrase": "I go to the station.", "tip": "Boa!"}})
    answer = _request(client, auth_headers).json()["assessment"]
    assert answer["highlight"] is None and len(answer["corrections"]) == 1


MIXED = {
    "category": "vocabulary", "said": "I want to go to the praia.", "natural": "beach",
    "tip": "Use beach para falar da praia.",
    "exercise": {"question": "We swam at the ___ yesterday.", "options": ["bee", "beach", "bench"], "answer": 1},
}


@pytest.mark.parametrize(("natural", "reply"), [
    ("I want to go to the beach.", "Small correction. Say 'I want to go to the beach.'"),
    ("beach", "Small correction: beach."),
    ("beach", "Me permita fazer uma pequena correção. Use 'beach'. Podemos continuar ou tem alguma dúvida?"),
])
def test_mixed_sentence_keeps_the_vocabulary_actually_taught(client, auth_headers, mock_transport, natural, reply):
    correction = {**MIXED, "natural": natural, "source": "spoken"}
    store, _ = _install(mock_transport, card={**CARD, "corrections": [correction]})
    turns = [{"speaker": "learner", "text": MIXED["said"]}, {"speaker": "flua", "text": reply}, TURNS[2]]
    assessment = _request(client, auth_headers, turns=turns).json()["assessment"]
    result = assessment["corrections"][0]
    assert result["natural"] == natural and result["exercise"] == MIXED["exercise"]
    assert plantao_audio.authorized_session(USER_ID, result["audioToken"], natural) == SESSION
    assert store[0]["summary"]["progress"]["counts"] == {"grammar": 0, "vocabulary": 1, "expression": 0}
    assert "beach" not in json.dumps(store)


@pytest.mark.parametrize(("source", "category", "target"), [
    ("review", "vocabulary", "beach"), ("spoken", "grammar", "beach"),
    ("spoken", "vocabulary", "correction"), ("spoken", "vocabulary", "continue"),
    ("spoken", "vocabulary", "island"),
])
def test_a_single_word_must_really_be_taught_as_vocabulary(
    client, auth_headers, mock_transport, source, category, target,
):
    correction = {**MIXED, "natural": target, "source": source, "category": category,
                  "exercise": {**MIXED["exercise"], "options": ["bee", target, "bench"]}}
    _install(mock_transport, card={**CARD, "corrections": [correction]})
    turns = [{"speaker": "learner", "text": MIXED["said"]},
             {"speaker": "flua", "text": "Small correction: beach. Can we continue?"}, TURNS[2]]
    assert _request(client, auth_headers, turns=turns).json() == SUMMARY


@pytest.mark.parametrize("source", ["spoken", "review"])
@pytest.mark.parametrize(("place", "safe"), [
    ("to the bank.", True), ("to my bank.", False), ("to my bank account.", False),
    ("to the bank 1234.", False), ("to the bank with my pin.", False),
    ("with $400 to the bank.", False), ("to the central bank.", False), ("to check my balance at the bank.", False),
])
def test_a_bank_is_only_allowed_as_a_generic_location(client, auth_headers, mock_transport, source, place, safe):
    said, natural = "Yesterday I go " + place, "Yesterday I went " + place
    item = {**CORRECTION, "said": said, "natural": natural, "source": source}
    store, _ = _install(mock_transport, card={**CARD, "corrections": [item]})
    reply = "Small correction: " + natural if source == "spoken" else "How was that?"
    turns = [{"speaker": "learner", "text": said}, {"speaker": "flua", "text": reply}, TURNS[2]]
    body = _request(client, auth_headers, turns=turns).json()
    if safe:
        correction = body["assessment"]["corrections"][0]
        assert plantao_audio.authorized_session(USER_ID, correction["audioToken"], natural) == SESSION
    else:
        assert body == SUMMARY
        assert store[0]["summary"]["progress"]["counts"] is None


def test_partial_assessment_only_uses_the_valid_correction(client, auth_headers, mock_transport):
    bad = {**CORRECTION, "source": "review", "said": "I like watching movies.", "natural": "I hate watching movies.",
           "exercise": {**EXERCISE, "options": ["like", "hate", "watch"]}}
    card = {**CARD, "nextStep": "Fale com nome@example.com.", "corrections": [bad, CORRECTION]}
    store, _ = _install(mock_transport, card=card)
    turns = [*TURNS, {"speaker": "learner", "text": bad["said"]}]
    assessment = _request(client, auth_headers, turns=turns).json()["assessment"]
    assert "@" not in assessment["nextStep"] and assessment["nextStep"]
    assert assessment["highlight"] == CARD["highlight"]
    assert [row["natural"] for row in assessment["corrections"]] == [CORRECTION["natural"]]
    assert store[0]["summary"]["progress"]["counts"] == {"grammar": 1, "vocabulary": 0, "expression": 0}


def _item(said, natural, target, *, source="review", **patch):
    return {**CORRECTION, "source": source, "said": said, "natural": natural,
            "exercise": {"question": "___ blue green purple.", "options": ["zero", target, "none"], "answer": 1}, **patch}


def _naturals(client, auth_headers, mock_transport, item, turns, **card):
    _install(mock_transport, card={**CARD, "corrections": [item], **card})
    body = _request(client, auth_headers, turns=turns, correctionMode="intensive").json()
    return [row["natural"] for row in body.get("assessment", {}).get("corrections", [])]


@pytest.mark.parametrize(("said", "natural", "target"), [
    ("Sometimes is very stressful.", "Sometimes it's very stressful.", "it's"),
    ("I like it because is very fun.", "I like it because it is very fun.", "it is"),
    ("Is very good for me.", "It's very good for me.", "it's"),
    ("People is very nice here.", "People are very nice here.", "are"),
    ("She don't like coffee.", "She doesn't like coffee.", "doesn't"),
    ("I very happy today.", "I'm very happy today.", "I'm"),
    ("I have 30 years old.", "I am 30 years old.", "am"),
    ("I go to Brazil in December every years.", "I go to Brazil in December every year.", "year"),
])
def test_typical_brazilian_errors_are_corrected_in_the_final_review(
    client, auth_headers, mock_transport, said, natural, target,
):
    turns = [{"speaker": "learner", "text": said}, {"speaker": "flua", "text": "I see! What else?"}, TURNS[2]]
    assert _naturals(client, auth_headers, mock_transport, _item(said, natural, target), turns) == [natural]


@pytest.mark.parametrize("source", ["spoken", "review"])
@pytest.mark.parametrize("reply", [
    "Small correction. Say 'I work as a full stack engineer'. Try saying it again.",
    "Small correction. You said 'like full stack engineer'. Say 'as a full stack engineer'. Try saying it again.",
    "Almost! We say: I work as a full stack engineer. Try saying it again.",
    "Almost! We say: as a full stack engineer. Try saying it again.",
    # Both forms in one sentence: the wrong one first does not hide the right one.
    "Don't say I work like full stack engineer, say I work as a full stack engineer.",
])
def test_what_flua_taught_counts_however_she_and_the_model_put_it(client, auth_headers, mock_transport, source, reply):
    said, natural = "I work like full stack engineer.", "I work as a full stack engineer."
    turns = [{"speaker": "learner", "text": said}, {"speaker": "flua", "text": reply}, TURNS[2]]
    item = _item(said, natural, "as a", source=source)
    assert _naturals(client, auth_headers, mock_transport, item, turns) == [natural]


@pytest.mark.parametrize("reply", [
    "Small correction. Let's talk about your work.",
    "Small correction. Say 'I work with computers'.",
    "What do you do as a hobby?",
    "Small correction: not 'work as a full stack engineer'!",
    "Small correction. Say 'I work'. Do you work as a full team?",
])
def test_an_edit_flua_did_not_say_stays_out(client, auth_headers, mock_transport, reply):
    said, natural = "I work like full stack engineer.", "I work as a full stack engineer."
    turns = [{"speaker": "learner", "text": said}, {"speaker": "flua", "text": reply}, TURNS[2]]
    assert _naturals(client, auth_headers, mock_transport, _item(said, natural, "as a", source="spoken"), turns) == []


@pytest.mark.parametrize(("said", "natural", "target"), [
    ("He's very tall.", "She's very tall.", "she's"),
    ("I have 30 years old.", "I am 40 years old.", "am 40"),
    ("I like my job.", "I don't like my job.", "don't"),
    ("Alice go to work.", "Alice goes to work.", "goes"),
    ("My sister June live here.", "My sister June lives here.", "lives"),
    ("There is a big problem here.", "It is a big problem here.", "it"),
    ("It is good for me.", "There is good for me.", "there"),
    ("I need it for work.", "I need for work.", "need for"),
    ("I put it in the car.", "I put there in the car.", "there"),
    ("I was born in 12 05 85.", "I was born on 12 05 85.", "on"),
    ("I live in the street 45 apartment 12.", "I live on the street 45 apartment 12.", "on"),
])
def test_the_wider_review_still_keeps_people_numbers_and_meaning(client, auth_headers, mock_transport, said, natural, target):
    turns = [{"speaker": "learner", "text": said}, TURNS[2]]
    assert _naturals(client, auth_headers, mock_transport, _item(said, natural, target), turns) == []


@pytest.mark.parametrize(("said", "natural", "reply"), [
    ("I don't like black coffee.", "I like black coffee.", "Did you say I like black coffee?"),
    ("I don't like black coffee.", "I like black coffee.", "Interesting! Say I like black coffee."),
    ("He is a good friend.", "She is a good friend.", "Say she is a good friend."),
    ("I have 30 years of work.", "I have 40 years of work.", "Oh, say I have 40 years of work."),
    ("I live near the beach.", "I live near the school.", "Did you say I live near the school?"),
    ("I like my new job.", "My boss is nice.", "Say my boss is nice."),
    ("I work as a waiter.", "I work like a waiter.", "Almost! We don't say 'I work like a waiter'."),
    ("I agree with you.", "I am agree with you.", "Yes! Never say 'I am agree with you'."),
    ("I love my dog.", "I love my cat too.", "What did you say? I love my cat too!"),
    ("I go to school with my brother.", "I go to school with my friend.",
     "Small correction: say 'I went'. Did your sister go with my friend?"),
])
def test_a_phrase_flua_did_not_teach_is_not_a_correction(client, auth_headers, mock_transport, said, natural, reply):
    turns = [{"speaker": "learner", "text": said}, {"speaker": "flua", "text": reply}, TURNS[2]]
    target = "am agree" if "agree" in natural else natural.lower().rstrip(".")
    assert _naturals(client, auth_headers, mock_transport, _item(said, natural, target, source="spoken"), turns) == []


@pytest.mark.parametrize("tip", [
    "Diga went para falar do passado.", "Repita a frase com went: o verbo muda no passado.", "Muito " * 40,
])
def test_a_teaching_tip_never_costs_the_correction(client, auth_headers, mock_transport, tip):
    _install(mock_transport, card={**CARD, "nextStep": tip, "corrections": [{**CORRECTION, "tip": tip}]})
    card = _request(client, auth_headers).json()["assessment"]
    shown = card["corrections"][0]["tip"]
    assert len(shown) <= 180 and tip.startswith(shown.removesuffix("…"))
    assert len(card["nextStep"]) <= 180


@pytest.mark.parametrize("card", [
    {"highlight": {"phrase": "I flew.", "tip": "Boa!"}}, {"nextStep": "Fale com nome@example.com."},
])
def test_a_session_without_errors_survives_a_bad_highlight_or_next_step(client, auth_headers, mock_transport, card):
    _install(mock_transport, card={**CARD, "corrections": [], **card})
    result = _request(client, auth_headers, turns=[TURNS[2], TURNS[2]]).json()["assessment"]
    assert result["corrections"] == [] and result["nextStep"] and "@" not in result["nextStep"]
    assert "correção" not in result["nextStep"]  # Nothing was corrected.
    assert "I flew." not in json.dumps(result)


def test_a_discarded_assessment_logs_why_without_the_conversation(client, auth_headers, mock_transport, caplog):
    caplog.set_level("INFO")
    said, natural = "I like watching movies.", "I hate watching movies."
    _install(mock_transport, card={**CARD, "corrections": [_item(said, natural, "hate")]})
    turns = [{"speaker": "learner", "text": said}, TURNS[2]]
    assert _request(client, auth_headers, turns=turns).json() == SUMMARY
    line = next(r.getMessage() for r in caplog.records if "plantao assessment:" in r.getMessage())
    assert "shown=False" in line and "proposed=1" in line and "kept=0" in line and "unsupported_edit" in line
    assert SESSION in line and "movies" not in caplog.text


def test_a_malformed_assessment_is_logged(client, auth_headers, mock_transport, caplog):
    caplog.set_level("INFO")
    _install(mock_transport, card={"corrections": []})
    assert _request(client, auth_headers, turns=[TURNS[2], TURNS[2]]).json() == SUMMARY
    assert "refused=malformed" in caplog.text
