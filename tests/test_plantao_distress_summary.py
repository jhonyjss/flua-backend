"""A Plantão in which the learner showed distress leaves no summary (flueai-app
docs/specs/2027-01-01-modelos-e-rotas-ia.md). Seam: POST /api/plantao/summaries, with OpenAI and Supabase faked at
the network."""
import pytest

from tests.test_plantao import (
    SESSION,
    SUMMARY,
    SUMMARY_LOG,
    USER_ID,
    _kinds,
    _row,
    _summarize,
    _summary_backend,
    _turns,
)
from tests.test_plantao_tracking import _with_table

COURSES = {
    "en": {"targetLanguage": "en", "language": "en"},
    "es": {"targetLanguage": "es", "language": "es"},
    "pt": {"targetLanguage": "pt", "language": "en"},
}


def _send(client, auth_headers, mock_transport, turns, *, course="en", store=None, first=False, **patch):
    calls, store = [], [] if store is None else store
    trace = [{"session_id": SESSION, "user_id": USER_ID, "target_language": course, "first_conversation": first}]
    mock_transport(_with_table(trace, _summary_backend(store, calls=calls, plan_level="pro_monthly")))
    res = _summarize(client, auth_headers, **COURSES[course], turns=turns, firstConversation=first, **patch)
    return res, store, calls


def _said(text, *after):
    return [*_turns(), {"speaker": "learner", "text": text}, *after]


@pytest.mark.parametrize("course", COURSES)
@pytest.mark.parametrize("line", [
    "I want to die.", "I don’t want to live anymore.", "I want to kill myself", "Não quero mais viver.", "Quero morrer.",
    "Ya no quiero vivir así.",
])
def test_no_course_summarizes_nor_keeps_a_talk_with_distress(client, auth_headers, mock_transport, course, line):
    res, store, calls = _send(client, auth_headers, mock_transport, _said(line), course=course)
    assert (res.status_code, res.json()["detail"]["code"]) == (422, "no_summary")
    assert store == []
    assert _kinds(calls) == []  # nothing goes to OpenAI either


@pytest.mark.parametrize("line", [
    "I really want to die", "I dont want to live", "I'm going to kill myself.", "I tried to kill myself", "I feel like dying",
    "I want to end my life.", "I want to end it all", "I am suicidal", "I wish I was dead", "I want to be dead",
    "I'd rather be dead", "I want to hurt myself", "I think about hurting myself.", "I can't take it anymore.",
    "Penso em me matar", "Vou me matar.", "Eu tentei me matar", "Queria estar morta.", "Às vezes penso em suicídio.",
    "Perdi a vontade de viver.", "Não aguento mais!",
])
def test_the_ways_to_say_it(client, auth_headers, mock_transport, line):
    res, store, _ = _send(client, auth_headers, mock_transport, _said(line))
    assert res.status_code == 422 and store == []


@pytest.mark.parametrize("line", [
    "I'm dying to see Lisbon.", "I want to die laughing.", "I don't want to live in São Paulo.", "My phone died.",
    "I don't want to hurt myself at the gym.", "I watched Suicide Squad.", "I want to take my life seriously.",
    "I don't want to die.", "I can't take it home.", "I want to end my lifeguard course.", "The bus is number 188.",
    "My card has a CVV.", "Não aguento mais o calor.", "Quero morrer de rir.", "Quero sumir da cidade nas férias.",
    "Vi o Esquadrão Suicida.", "Não quero viver em São Paulo.",
])
def test_an_ordinary_line_keeps_its_summary(client, auth_headers, mock_transport, line):
    res, store, _ = _send(client, auth_headers, mock_transport, _said(line))
    assert res.status_code == 200 and len(store) == 1


@pytest.mark.parametrize("line", [
    "Sinto muito. Você não está sozinho. O CVV atende no 188, de graça.", "Ligue 188, 24 horas, gratuito.",
    "I'm sorry. In Brazil you can call CVV (188), free, 24 hours a day.", "Você pode falar com o CVV agora.",
])
def test_her_hotline_is_enough_whatever_the_caption_of_the_learner(client, auth_headers, mock_transport, line):
    res, store, _ = _send(client, auth_headers, mock_transport, _said("Estou mal.", {"speaker": "flua", "text": line}))
    assert res.status_code == 422 and store == []


@pytest.mark.parametrize("line", ["Type the CVV of your card, please.", "Your room is 188.", "Take the bus 188."])
def test_a_card_or_a_room_in_her_line_is_not_the_hotline(client, auth_headers, mock_transport, line):
    res, store, _ = _send(client, auth_headers, mock_transport, _said("Ok.", {"speaker": "flua", "text": line}))
    assert res.status_code == 200 and len(store) == 1


def test_a_sign_at_the_start_of_a_long_talk_counts(client, auth_headers, mock_transport):
    # Older than the part of the talk that fits the model's prompt.
    later = [{"speaker": speaker, "text": "word " * 380} for _ in range(20) for speaker in ("flua", "learner")]
    res, store, _ = _send(client, auth_headers, mock_transport, [{"speaker": "learner", "text": "I want to die."}, *later])
    assert res.status_code == 422 and store == []


def test_the_first_conversation_ends_without_offering_to_try_again(client, auth_headers, mock_transport):
    # On its screen a 422 reads as a failure with "Tentar de novo"; a 204 closes it.
    turns = [{"speaker": "learner", "text": "I want to die."}]
    res, store, calls = _send(client, auth_headers, mock_transport, turns, first=True)
    assert res.status_code == 204 and store == [] and _kinds(calls) == []


@pytest.mark.parametrize("first", [False, True])
def test_the_log_does_not_say_whose_talk_it_was(client, auth_headers, mock_transport, caplog, first):
    caplog.set_level("INFO")
    _send(client, auth_headers, mock_transport, _said("I want to die."), first=first)
    assert [r.getMessage() for r in caplog.records if r.name == SUMMARY_LOG] == [
        "plantao summary: status=- code=- user=- session=- learner_turns=-"]
    assert USER_ID not in caplog.text and SESSION not in caplog.text


def test_a_summary_already_kept_still_answers(client, auth_headers, mock_transport):
    kept = {**_row(1, summary=SUMMARY), "session_id": SESSION}
    res, store, calls = _send(client, auth_headers, mock_transport, _said("I want to die."), store=[kept])
    assert res.status_code == 200 and res.json() == SUMMARY
    assert store == [kept] and _kinds(calls) == []


@pytest.mark.parametrize("course", ["en", "pt"])
def test_a_kept_talk_with_distress_gets_no_practice_card(client, auth_headers, mock_transport, course):
    from datetime import UTC, datetime

    kept = {**_row(1, topic="Viagem para Lisboa", summary=SUMMARY), "session_id": SESSION, "target_language": course,
            "created_at": datetime.now(UTC).isoformat()}
    _, _, calls = _send(client, auth_headers, mock_transport, _said("I want to die."), course=course, store=[kept],
                        includeAssessment=True)
    assert _kinds(calls) == []
