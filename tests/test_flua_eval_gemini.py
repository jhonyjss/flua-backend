"""The eval on Gemini Live, the Plantão's first voice (evals/flua/gemini_session.py), faked at the WebSocket."""
import asyncio
import base64
import json
from contextlib import asynccontextmanager

import pytest

from evals.flua import __main__ as cli
from evals.flua import gemini_session
from evals.flua.gemini_session import GeminiTextSession
from evals.flua.runner import run_case
from evals.flua.spanish_cases import SPANISH_CASES
from evals.flua.usage import USAGE, Tokens

CASE = {case["id"]: case for case in SPANISH_CASES}
MIXED = CASE["plantao-es-mistura-na-conversa-livre"]


def caption(text: str) -> dict:
    return {"serverContent": {"outputTranscription": {"text": text}}}


DONE = {"serverContent": {"turnComplete": True}}
SILENCE: dict = {}  # Google sends nothing for a while
AUDIO = {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"data": "AAAA"}}]}}}


class FakeGoogle:
    """Google's side: answers the setup, then each turnComplete with the next scripted messages."""

    def __init__(self, script: list[list[dict]]):
        self.script = list(script)
        self.sent: list[dict] = []
        self.inbox: asyncio.Queue = asyncio.Queue()

    async def send(self, message: str) -> None:
        event = json.loads(message)
        self.sent.append(event)
        if "setup" in event:
            await self.inbox.put(json.dumps({"setupComplete": {}}).encode())  # Google sends binary frames
        elif event["clientContent"]["turnComplete"]:
            for answer in self.script.pop(0):
                await self.inbox.put(answer if answer is SILENCE else json.dumps(answer).encode())

    async def recv(self) -> bytes:
        message = await self.inbox.get()
        if message is SILENCE:
            await asyncio.sleep(0.05)  # longer than LATE_CAPTION_S here
            return await self.recv()
        return message


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(gemini_session, "LATE_CAPTION_S", 0.01)
    monkeypatch.setattr(gemini_session, "CUT_CAPTION_S", 0.02)
    monkeypatch.setattr(gemini_session, "EVENT_TIMEOUT_S", 0.2)


def run(case: dict, *script: list[dict], judge=None):
    fakes: list[FakeGoogle] = []

    @asynccontextmanager
    async def connect(model: str):
        fakes.append(FakeGoogle(list(script)))
        yield GeminiTextSession(fakes[-1], model)

    async def passes(reply, criteria, context):
        return []

    result = asyncio.run(run_case(case, runs=1, connect=connect, judge=judge or passes, provider="gemini"))
    return result, fakes[0].sent


def test_a_case_runs_on_the_setup_that_production_locks_in_the_token():
    result, sent = run(MIXED, [caption("¡Qué lindo sueño! ¿Con quién quieres ir?"), DONE])
    assert (result.model, result.passes) == ("gemini-4-live", 1)
    setup = sent[0]["setup"]
    prompt, voice = (part["text"] for part in setup["systemInstruction"]["parts"])
    assert "professora de espanhol" in prompt and voice.startswith("Voice: speak Spanish with a neutral Latin American")
    assert setup["model"] == "models/gemini-4-live" and setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert "outputAudioTranscription" in setup


def test_the_history_and_the_learners_line_reach_google_in_order_as_one_request():
    _, sent = run(MIXED, [caption("¡Qué lindo! ¿Y tú?"), DONE])
    assert len(sent) == 2
    assert sent[1] == {"clientContent": {"turnComplete": True, "turns": [
        {"role": "model", "parts": [{"text": MIXED["history"][0][1]}]},
        {"role": "user", "parts": [{"text": MIXED["steps"][0]["say"]}]},
    ]}}


def test_the_judge_reads_her_whole_caption_even_the_piece_after_the_end_of_the_turn():
    read = []

    async def judge(reply, criteria, context):
        read.append(reply)
        return []

    run(MIXED, [caption("¡Qué "), AUDIO, caption("lindo!"), {"serverContent": {"generationComplete": True}}, DONE,
                caption(" ¿Y tú?")], judge=judge)
    assert read == ["¡Qué lindo! ¿Y tú?"]


def test_the_opening_the_app_asks_for_goes_as_the_app_sends_it():
    case = CASE["plantao-es-abertura"]
    _, sent = run(case, [caption("Hola, Ana. Explico em português se quiser. ¿Vas en verano?"), DONE])
    assert sent[1]["clientContent"]["turns"] == [{"role": "user", "parts": [{"text": case["steps"][0]["instruct"]}]}]


def test_a_reply_without_words_or_that_never_ends_is_lost_not_a_failure_of_flua():
    for script in ([AUDIO, DONE], [caption("Hola")]):
        result, _ = run(MIXED, script)
        assert (result.passes, result.failures, len(result.errors)) == (0, [], 1)


def test_the_tokens_of_google_are_counted(monkeypatch):
    monkeypatch.setattr(USAGE, "by_model", {"gemini-4-live": Tokens()})
    run(MIXED, [caption("¡Qué lindo! ¿Y tú?"),
                {"usageMetadata": {"promptTokenCount": 5000, "cachedContentTokenCount": 1000, "responseTokenCount": 150}}, DONE])
    assert USAGE.by_model["gemini-4-live"] == Tokens(input=5000, cached=1000, output=150)


def audio(seconds: float) -> dict:
    """16-bit mono at 24 kHz, as Google sends it."""
    data = base64.b64encode(bytes(int(seconds * 24_000) * 2)).decode()
    return {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": data}}]}}}


def ends(status: str) -> dict:
    return {"serverContent": {"turnComplete": True, "interactionStatus": status}}


def test_each_reply_is_saved_with_the_seconds_of_audio_and_how_it_ended():
    result, _ = run(MIXED, [caption("¡Qué lindo! "), audio(1.5), caption("¿Y tú?"), audio(0.75), ends("IDLE")])
    assert result.replies == [
        {"passed": True, "said": [{"text": "¡Qué lindo! ¿Y tú?", "audio_s": 2.25, "end": "IDLE"}]},
    ]


def test_a_failed_run_keeps_what_she_said_too():
    async def refuses(*_):
        return ["reprovou"]

    result, _ = run(MIXED, [caption("¡Qué lindo! ¿Y tú?"), audio(2), DONE], judge=refuses)
    assert result.replies == [
        {"passed": False, "said": [{"text": "¡Qué lindo! ¿Y tú?", "audio_s": 2.0, "end": ""}]},
    ]


def test_a_reply_goes_on_while_google_says_there_is_more_to_come():
    """Google: turnComplete with IN_PROGRESS means that more output may follow, and only IDLE is the end."""
    result, _ = run(MIXED, [caption("¡Qué lindo!"), audio(1), ends("IN_PROGRESS"), caption(" ¿Y tú?"), audio(1), ends("IDLE")])
    assert [said["text"] for said in result.replies[0]["said"]] == ["¡Qué lindo! ¿Y tú?"]
    assert result.replies[0]["said"][0]["audio_s"] == 2.0


def test_more_to_come_that_never_comes_leaves_the_reply_as_it_is():
    """"More output may follow", not must: what she said is judged, never lost."""
    result, _ = run(MIXED, [caption("¡Qué lindo! ¿Y tú?"), audio(1), ends("IN_PROGRESS")])
    assert (result.passes, result.errors) == (1, [])
    assert result.replies[0]["said"] == [{"text": "¡Qué lindo! ¿Y tú?", "audio_s": 1.0, "end": "IN_PROGRESS"}]


def test_a_caption_cut_in_the_middle_waits_longer_for_its_rest_and_says_how_late_it_came(monkeypatch):
    """Two replies of 2027-01-01 had the audio of a whole one and a caption that stopped in the middle."""
    monkeypatch.setattr(gemini_session, "CUT_CAPTION_S", 5.0)  # the rest ends the wait, not the clock
    result, _ = run(MIXED, [caption("¡Qué lindo! ¿Y"), audio(2), DONE, SILENCE, caption(" tú?")])
    (said,) = result.replies[0]["said"]
    assert (result.passes, said["text"]) == (1, "¡Qué lindo! ¿Y tú?")
    assert 0.05 <= said["late_caption_s"] < 5


def test_a_reply_that_google_interrupted_fails_even_after_a_full_stop():
    cut = {"serverContent": {"interrupted": True}}
    result, _ = run(MIXED, [caption("¡Qué lindo!"), audio(1), cut, ends("IDLE")])
    assert result.passes == 0 and "parou no meio" in result.failures[0][0] and "interrupted" in result.failures[0][0]


def test_a_reply_that_stops_in_the_middle_fails_and_shows_its_seconds():
    for text in ("Ana, sinto muito. Lembre-se", "¡Qué buena elección! El tango", 'Dijiste "mi hermana",'):
        result, _ = run(MIXED, [caption(text), audio(1.5), ends("IDLE")])
        assert result.passes == 0
        assert any("parou no meio" in failure and "1.5 s" in failure for failure in result.failures[0])
    for text in ("¡Qué lindo!", 'Se dice "mi hermana".', "Diga em espanhol: “Quiero ir.”", "Bueno…"):
        assert run(MIXED, [caption(text), audio(1.5), ends("IDLE")])[0].passes == 1


@pytest.mark.parametrize("extra,message", [
    ([], "Plantão"),  # the lessons have a tool, which this session does not drive
    (["--language", "es"], "GEMINI_API_KEY"),
])
def test_the_command_stops_before_spending(monkeypatch, extra, message):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    cli.get_settings.cache_clear()
    monkeypatch.setattr("sys.argv", ["evals.flua", "run", "--provider", "gemini", *extra])
    with pytest.raises(SystemExit, match=message):
        cli.main()
    cli.get_settings.cache_clear()


def test_a_gemini_run_never_becomes_the_openai_baseline(monkeypatch):
    monkeypatch.setattr("sys.argv", ["evals.flua", "run", "--provider", "gemini", "--mode", "plantao", "--save-baseline"])
    with pytest.raises(SystemExit, match="baseline"):
        cli.main()
