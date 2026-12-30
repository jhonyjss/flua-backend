"""The eval on Gemini Live, the Plantão's first voice (evals/flua/gemini_session.py), faked at the WebSocket."""
import asyncio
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
                await self.inbox.put(json.dumps(answer).encode())

    async def recv(self) -> bytes:
        return await self.inbox.get()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(gemini_session, "LATE_CAPTION_S", 0.01)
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
