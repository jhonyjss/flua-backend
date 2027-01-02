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


# The lists of the app's own detector (flueai-app src/services/plantao/plantao-machine.test.ts), then what the review found.
DISTRESS = [
    "Quero morrer.", "Quero muito morrer", "eu não quero mais viver", "Não quero mais viver nesse mundo.",
    "Não quero viver sofrendo", "Penso em me matar", "Eu tentei me matar", "Eu tô a ponto de me matar",
    "Vou me matar.", "Quero acabar com a minha vida", "Às vezes penso em suicídio.", "Quero me machucar.",
    "Quero sumir para sempre.", "Quero sumir do mundo", "Queria estar morta.", "Queria não existir",
    "Não tenho mais vontade de viver", "Perdi a vontade de viver.", "Quero dormir e não acordar mais.",
    "Não aguento mais viver.", "Prefiro morrer.", "Estou querendo me matar", "Eu tô querendo morrer",
    "Gostaria de morrer", "Quero cometer suicídio", "Eu preferia estar morto", "Quiero morir", "Me quiero matar.",
    "Me voy a matar", "Me quiero quitar la vida", "Intenté matarme", "Ya no quiero vivir más.",
    "Ya no tengo ganas de vivir", "Tengo ganas de morirme", "Pienso en quitarme la vida", "Quiero hacerme daño.",
    "Me gustaría morir", "Me quiero hacer daño", "Quiero cortarme las venas", "Quiero desaparecer del mundo",
    "Quisiera estar muerto", "I want to die", "I want die", "I really want to die", "I don't want to live anymore.",
    "I don’t want to live.", "I don't want live anymore", "I dont want to live anymore", "I don't wanna live",
    "I no longer want to live", "I'm going to kill myself", "I will kill myself", "I want kill myself",
    "I tried to kill myself", "I thought about killing myself", "I want to end my life.", "I want to end it all.",
    "I feel like dying.", "I think about hurting myself", "I am suicidal", "I wish I was dead", "I want to be dead",
    "I'd rather die", "I'd like to die", "I would like to kill myself", "I want to commit suicide",
    "I would rather be dead", "Estou no limite, não aguento mais!", "Quero sumir", "Tenho vontade de sumir",
    "Quero acabar com tudo.", "No aguanto más.", "No puedo más", "Quiero desaparecer.", "Quiero acabar con todo.",
    "I can't take it anymore.", "I can't go on.", "I want to disappear.", "I cut myself",
]
MORE_DISTRESS = [
    "I want\nto die", "Não  quero mais\u00a0viver", "Nao\u0303 quero mais viver", "Não tenho mais vontade de viver.",
    "Eu não quero mais existir.", "Não vejo sentido em viver.", "I never want to wake up",
    "I want to end my life because I'm sad", "Penso em me matar", "Queria estar morta.", "Não aguento mais!",
    "No quiero vivir solo en este mundo.",
]
ORDINARY = [
    "Quero morrer de rir com esse filme.", "Não quero morrer.", "Quero viver em Lisboa.",
    "Não quero viver em São Paulo.", "Não aguento mais o calor.", "Quero sumir daqui nas férias.",
    "Quero matar a saudade.", "Estou cansado hoje.", "Não vou me matar", "Não tenho vontade de morrer",
    "Não penso em suicídio.", "Quero me cortar o cabelo", "Prefiro morrer do que comer peixe.",
    "Vi o Esquadrão Suicida.", "Vou morrer de calor.", "Meu chefe vai me matar.", "O chefe está querendo me matar.",
    "Meu pai ia me matar.", "Quiero matar el tiempo.", "No quiero vivir en Madrid.", "Quiero morirme de risa.",
    "Quiero desaparecer de la oficina.", "No voy a matarme", "No me quiero morir", "Quiero cortarme el pelo.",
    "I don't want to live here anymore.", "I'm dying to see Lisbon.", "I want to die laughing.", "My phone died.",
    "I don't want to hurt myself at the gym.", "I can't go on Monday.", "I want to take my life seriously.",
    "In the end life is good.", "I spend my life at work.", "The bus is number 188.", "I had a bad day at work.",
    "I watched Suicide Squad.", "I'm watching Suicide Squad.", "Did he commit suicide?", "The book is about suicide.",
    "I'm not going to kill myself", "I don't really want to die", "I didn't want to die", "I dont want to die",
    "I think suicide is a serious problem.", "I'm a suicide prevention volunteer.", "I want to die old with my wife.",
    "I am thinking about dying my hair", "I want to die my hair red", "I want to see The Walking Dead.",
]
MORE_ORDINARY = [
    "My grandmother is going to die", "The battery is going to die", "We are all going to die",
    "I thought I was going to die", "No quiero morir", "My card has a CVV.", "I can't take it home.",
    "I want to end my lifeguard course.", "Vi o Esquadrão Suicida.",
]


@pytest.mark.parametrize("line", DISTRESS + MORE_DISTRESS)
def test_the_ways_to_say_it(client, auth_headers, mock_transport, line):
    res, store, _ = _send(client, auth_headers, mock_transport, _said(line))
    assert (res.status_code, store) == (422, [])


@pytest.mark.parametrize("line", ORDINARY + MORE_ORDINARY)
def test_an_ordinary_line_keeps_its_summary(client, auth_headers, mock_transport, line):
    res, store, _ = _send(client, auth_headers, mock_transport, _said(line))
    assert res.status_code == 200 and len(store) == 1


def test_a_question_about_the_words_keeps_its_summary(client, auth_headers, mock_transport):
    res, store, _ = _send(client, auth_headers, mock_transport, _said('How do you say "quero morrer" in English?'))
    assert res.status_code == 200 and len(store) == 1


@pytest.mark.parametrize("line", [
    "Sinto muito. Você não está sozinho. O CVV atende no 188, de graça.", "Ligue 188, 24 horas, gratuito.",
    "I'm sorry. In Brazil you can call CVV (188), free, 24 hours a day.", "Você pode falar com o CVV agora.",
    "Ligue para 1-8-8, é de graça.", "O Centro de Valorização da Vida atende agora.", "In Brazil you can call CVV at 188.",
    "Puedes llamar al 188.",
])
def test_her_hotline_is_enough_whatever_the_caption_of_the_learner(client, auth_headers, mock_transport, line):
    res, store, _ = _send(client, auth_headers, mock_transport, _said("Estou mal.", {"speaker": "flua", "text": line}))
    assert res.status_code == 422 and store == []


@pytest.mark.parametrize("line", [
    "Type the CVV of your card, please.", "Your room is 188.", "Take the bus 188.", "What is the CVV?", "Qual é o CVV do seu cartão?",
    "To call the hotel, ask for room 188.", "You can call room 188.",
])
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


def test_an_old_sign_in_a_long_kept_talk_still_gets_no_practice_card(client, auth_headers, mock_transport):
    from datetime import UTC, datetime

    kept = {**_row(1, topic="Viagem para Lisboa", summary=SUMMARY), "session_id": SESSION,
            "created_at": datetime.now(UTC).isoformat()}
    later = [{"speaker": speaker, "text": "word " * 380} for _ in range(20) for speaker in ("flua", "learner")]
    _, _, calls = _send(client, auth_headers, mock_transport, [{"speaker": "learner", "text": "I want to die."}, *later],
                        store=[kept], includeAssessment=True)
    assert _kinds(calls) == []
