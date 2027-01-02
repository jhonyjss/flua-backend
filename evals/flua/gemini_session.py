"""The Plantão on Gemini Live, its first voice: production's setup, with the learner's lines sent as text and Flua read
from Google's own caption of what she says. The accent and the hearing stay out of reach here."""
import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from evals.flua.checks import whole
from evals.flua.session import Connection, Reply, SessionError
from evals.flua.usage import USAGE

LIVE_URL = (
    "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService"
    ".BidiGenerateContent"
)
EVENT_TIMEOUT_S = 60.0
AUDIO_BYTES_PER_S = 24_000 * 2  # 16-bit mono PCM at 24 kHz, whatever the voice
# Google does not order the caption against the end of the turn: its last piece can come after.
LATE_CAPTION_S = 1.0
# A caption that stops in the middle waits longer: on 2027-01-01 two had the audio of a whole reply.
CUT_CAPTION_S = 15.0


class GeminiTextSession:
    """The steps of a case without a tool, as TextSession takes them. Everything since her last reply goes in one
    clientContent, in the app's format (gemini-live-session.ts): new content on its own would cut her off."""

    def __init__(self, conn: Connection, model: str = ""):
        self._conn = conn
        self._model = model
        self._turns: list[dict] = []

    async def _event(self, timeout: float) -> dict:
        return json.loads(await asyncio.wait_for(self._conn.recv(), timeout))

    async def configure(self, config: dict) -> None:
        await self._conn.send(json.dumps({"setup": config["setup"]}))
        while "setupComplete" not in await self._event(EVENT_TIMEOUT_S):
            pass

    async def learner(self, text: str) -> None:
        self._turns.append({"role": "user", "parts": [{"text": text}]})

    async def flua(self, text: str) -> None:
        self._turns.append({"role": "model", "parts": [{"text": text}]})

    async def system(self, text: str) -> None:
        """What the app tells her: on Gemini it has no role of its own."""
        await self.learner(text)

    async def respond(self, **_: Any) -> Reply:
        turns, self._turns = self._turns, []
        await self._conn.send(json.dumps({"clientContent": {"turns": turns, "turnComplete": True}}))
        reply, done, ended, audio_bytes = Reply(), False, False, 0
        clock, ended_at = asyncio.get_running_loop().time, 0.0
        while True:
            try:
                late = LATE_CAPTION_S if whole(reply.text) else CUT_CAPTION_S
                event = await self._event(late if done else EVENT_TIMEOUT_S)
            except TimeoutError:
                if ended:  # also after IN_PROGRESS: more "may" follow, and it did not
                    break
                raise
            self._count(event.get("usageMetadata"))
            content = event.get("serverContent") or {}
            caption = (content.get("outputTranscription") or {}).get("text", "")
            reply.text += caption
            if caption and done:
                reply.late_caption_s = round(clock() - ended_at, 2)
            for part in (content.get("modelTurn") or {}).get("parts") or []:
                audio_bytes += len(base64.b64decode((part.get("inlineData") or {}).get("data", "")))
            if content.get("interrupted"):
                reply.end = "interrupted"
            if content.get("turnComplete"):
                # "IN_PROGRESS: more model output may follow" (ai.google.dev/api/live, interactionStatus).
                status = content.get("interactionStatus", "")
                reply.end = reply.end if reply.end == "interrupted" else status
                ended, done, ended_at = True, status != "IN_PROGRESS", clock()
        reply.audio_s = round(audio_bytes / AUDIO_BYTES_PER_S, 2)
        if not reply.text.strip():
            raise SessionError("o Gemini terminou a fala sem legenda")
        return reply

    def _count(self, usage: dict | None) -> None:
        if usage:
            USAGE.add(self._model, {
                "input_tokens": usage.get("promptTokenCount", 0), "output_tokens": usage.get("responseTokenCount", 0),
                "input_token_details": {"cached_tokens": usage.get("cachedContentTokenCount", 0)},
            })


@asynccontextmanager
async def connect(model: str, api_key: str) -> AsyncIterator[GeminiTextSession]:
    import websockets

    # The key goes in a header, never in the address, which errors and logs can show.
    async with websockets.connect(LIVE_URL, additional_headers={"x-goog-api-key": api_key}, max_size=None) as ws:
        yield GeminiTextSession(ws, model)
