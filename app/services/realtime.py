"""OpenAI Realtime — ephemeral client secret (parity with server/api/realtime/session.post.ts)."""
import asyncio
import logging

from fastapi import HTTPException

from app.core.auth import AuthUser
from app.core.config import get_settings
from app.core.http import http_client
from app.schemas.realtime import RealtimeSessionRequest
from app.services import learner_memory, plantao, plantao_wallet
from app.services.ai.prompt_safety import prompt_first_name
from app.services.tutor_instructions import (
    build_plantao_instructions,
    build_tutor_instructions,
    cap_lesson_context,
)

# GA realtime model (https://developers.openai.com/api/docs/models/gpt-realtime).
# NOT "gpt-4o-realtime-preview" (the deprecated beta — 404s with model_not_found).
# The model is bound to the ephemeral token here; the browser SDP handshake must
# NOT also pass ?model= (it would mismatch the token's resolved snapshot).
# The actual model/transcription/noise-reduction are read from settings
# (env-overridable) — see app/core/config.py. This constant is only a fallback.
logger = logging.getLogger(__name__)

REALTIME_MODEL = "gpt-realtime-2"


def _semantic_vad(*, server_replies: bool) -> dict:
    """semantic_vad ends the turn when the sentence is complete, not after a fixed silence, so a learner's
    mid-sentence pause ("I am… from… Brazil") is not cut. The eagerness is a setting, one for free practice and
    one for the tool lessons, so each can be tuned without a deploy."""
    settings = get_settings()
    return {
        "type": "semantic_vad",
        "eagerness": settings.openai_realtime_vad_eagerness if server_replies
        else settings.openai_realtime_lesson_vad_eagerness,
        "create_response": server_replies,
        "interrupt_response": server_replies,
    }


def _turn_detection(turn_mode: str) -> dict:
    """Turn detection by turn-taking mode (flueai docs/flua-tutor/04-professor-por-voz.md, D3).

    "lesson" (the lessons that force a tool call, see turn_mode_for): semantic end of turn, but the SERVER
    does NOT auto-respond and Flua is NOT interruptible — the client asks for the evaluation after each
    validated turn, so goal progress never depends on a reply the client did not ask for.

    "conversational": free practice, GPT-voice style. The server replies by itself and the learner can
    interrupt Flua (WebRTC truncates her audio server-side).

    "educational" (default, e.g. the interview): server VAD, client-triggered and not interruptible. A long
    silence window (1400ms) tolerates learners who pause between words instead of cutting their turn early.

    "responsive": snappy auto-reply (server creates the response on ~520ms of silence and can be
    interrupted) — opt-in.
    """
    if turn_mode == "conversational":
        return _semantic_vad(server_replies=True)
    if turn_mode == "lesson":
        return _semantic_vad(server_replies=False)
    if turn_mode == "responsive":
        return {
            "type": "server_vad",
            "threshold": 0.45,
            "prefix_padding_ms": 300,
            "silence_duration_ms": 520,
            "create_response": True,
            "interrupt_response": True,
        }
    return {
        "type": "server_vad",
        "threshold": 0.5,
        "prefix_padding_ms": 300,
        # 1400ms (not the playground's 500ms default) is deliberate: educational
        # mode is client-triggered and must tolerate learners who pause between
        # words. A short window would finalize the transcript mid-sentence and
        # cut them off. See tests/test_realtime.py (silence >= 1200).
        "silence_duration_ms": 1400,
        "create_response": False,
        "interrupt_response": False,
    }
SESSION_TIMEOUT_S = 18.0
MAX_RETRIES = 1
# What the app shows when the voice provider fails; the same for OpenAI and Gemini (flueai-app spec
# 2026-12-08-gemini-live, "Erros"): 504 for a timeout or network error, 502 for an error answer.
UNAVAILABLE = "O serviço de voz está temporariamente indisponível. Tente novamente."
UPSTREAM_ERROR = "O serviço de voz retornou um erro. Tente novamente em instantes."


def _resolve_student_name(req: RealtimeSessionRequest, user: AuthUser | None) -> str:
    """The tutor's name source. Prefer the authenticated session identity (the
    JWT claim) over the client-supplied value so the name can't be spoofed or
    leaked from another context; fall back to the client value (also derived
    from the authenticated profile) and finally to empty (tutor asks the name).
    Either way only a clean first name (prompt_first_name)."""
    return prompt_first_name(user.name if user else None) or prompt_first_name(req.studentName)


def build_tutor_instructions_from_request(
    req: RealtimeSessionRequest, user: AuthUser | None = None, recent_mistakes: list[dict] | None = None,
    plantao_summaries: list[dict] | None = None,
) -> str:
    if req.mode == "plantao":
        return build_plantao_instructions(
            topic=req.plantao.topic, language=req.plantao.language, level=req.plantao.level,
            student_name=_resolve_student_name(req, user), summaries=plantao_summaries,
            correction_mode=req.plantao.correctionMode, target=req.plantao.targetLanguage,
        )
    return build_tutor_instructions(
        level=req.level,
        scenario=req.scenario,
        lesson_context=cap_lesson_context(req.lessonContext),
        student_name=_resolve_student_name(req, user),
        language=req.language,
        explanation_language=req.explanationLanguage,
        learning_goals=req.learningGoals,
        mode=req.mode,
        topic=req.topic,
        guided=req.plan.model_dump() if req.plan else None,
        resume_from_item=req.resumeFromItem,
        review_phrases=[phrase.model_dump() for phrase in req.reviewPhrases],
        recent_mistakes=recent_mistakes,
        goal_tool=uses_goal_tool(req),
    )


def uses_goal_tool(req: RealtimeSessionRequest) -> bool:
    """The site's lesson with client-owned goals. Any other mode ignores the flag, and so does a lesson
    without context: with no goals the prompt is a plain conversation, which has nothing to judge."""
    return req.mode == "lesson" and req.goalTool and bool(req.lessonContext.strip())


_HEARD = "As palavras que você ouviu o aluno dizer, na ordem (o sotaque vira a grafia normal)."

# Guided lesson: Flua reports every evaluation here instead of the app reading her
# captions. The app forces it per response (tool_choice on response.create) after
# each learner attempt and answers with the next step (flueai-app docs/aula-guiada-spec.md).
GUIDED_LESSON_TOOL = {
    "type": "function",
    "name": "registrar_resultado",
    "description": "Registra a avaliação da última fala do aluno na etapa atual da aula guiada.",
    "parameters": {
        "type": "object",
        "properties": {
            "item_id": {"type": "string", "description": "O id do item atual, como no plano da aula."},
            "etapa": {"type": "string", "enum": ["repetir", "sozinho", "cena", "memoria"]},
            "resultado": {"type": "string", "enum": ["correto", "parcial", "incorreto", "fora_do_roteiro"]},
            "o_que_ouviu": {"type": "string", "description": _HEARD},
            "forma_correta": {"type": "string", "description": "A frase certa, quando o resultado não for correto."},
        },
        "required": ["item_id", "etapa", "resultado", "o_que_ouviu"],
    },
}

# The site's lesson (goalTool): same contract against the lesson's goals. The site forces it after each
# learner turn and answers with the next step, so goal progress never depends on Flua saying "Correct!".
LESSON_GOAL_TOOL = {
    "type": "function",
    "name": "registrar_meta",
    "description": "Registra a avaliação da última fala do aluno contra a meta atual da aula.",
    "parameters": {
        "type": "object",
        "properties": {
            "meta": {"type": "string", "description": "O número da meta atual, como o app informou."},
            "resultado": {"type": "string", "enum": ["correto", "parcial", "incorreto", "fora_do_roteiro"]},
            "o_que_ouviu": {"type": "string", "description": _HEARD},
            "forma_correta": {"type": "string", "description": "A frase certa, quando o resultado não for correto."},
        },
        "required": ["meta", "resultado", "o_que_ouviu"],
    },
}


def _transcription_prompt(req: RealtimeSessionRequest, user: AuthUser | None) -> str:
    """Bias the speech-to-text toward the student's real words.

    gpt-4o-transcribe accepts a free-text prompt that nudges spelling/vocabulary
    (https://developers.openai.com/api/docs/guides/realtime-transcription). We
    do NOT set `language` (that would force one language and mistranscribe the
    other) — the learner mixes Portuguese and the target language, so we only
    hint the bilingual context + the student's name so it stops inventing words
    like "Budern" for "Podemos"."""
    if req.language == "pt":
        return ("An English speaker is practicing Brazilian Portuguese with Flua. Transcribe actual words "
                "faithfully in Portuguese or English. Never translate, complete or correct their speech.")
    target = "espanhol" if req.language == "es" else "inglês"
    name = _resolve_student_name(req, user)
    first = name.split()[0] if name else ""
    who = f", de um estudante brasileiro chamado {first}" if first else ", de um estudante brasileiro"
    # The tutor's name is what learners say most and what STT mishears most ("are you floor").
    return (
        f"Áudio de prática de {target}{who}, conversando com a professora Flua, do app Flue.AI. "
        f"O estudante pode falar português do Brasil ou {target}, e costuma chamá-la de Flua. "
        "Transcreva fielmente as palavras realmente ditas; não invente, não complete "
        "e não traduza palavras. Se o áudio estiver incerto, prefira transcrever menos a chutar."
    )


# Transcription models that accept a biasing `prompt`. gpt-realtime-whisper does
# NOT — passing `prompt` to it 400s ("prompt parameter is not supported"), which
# would break the whole session. Anything else falls back to a prompt-less config.
_PROMPT_CAPABLE_TRANSCRIBE = {"gpt-4o-transcribe", "gpt-4o-mini-transcribe", "whisper-1"}


def _transcription_config(req: RealtimeSessionRequest, user: AuthUser | None, model: str) -> dict:
    cfg: dict = {"model": model}
    if model in _PROMPT_CAPABLE_TRANSCRIBE:
        cfg["prompt"] = _transcription_prompt(req, user)
    return cfg


def turn_mode_for(req: RealtimeSessionRequest) -> str:
    """Lessons that force a tool call after each attempt always stay client-driven, whatever the client asked
    for: semantic end of turn ("lesson") in English, the server VAD they had ("educational") in Spanish, which
    04-professor-por-voz.md leaves as it was and the eval does not cover."""
    if req.mode == "guided_lesson" or uses_goal_tool(req):
        return "lesson" if req.language == "en" else "educational"
    if req.mode == "plantao":  # the app answers each learner turn, as in the guided lesson
        return "lesson"
    return req.turnMode


def choose_provider(req: RealtimeSessionRequest, user: AuthUser) -> str:
    """The session's voice provider (flueai-app ADRs 0002 and 0004). Gemini only for the app's guided lesson or
    Plantão, with a client that says it can drive Gemini and a configured key, and then for an account on
    GEMINI_LIVE_USER_IDS, or for any account in the Plantão when GEMINI_PLANTAO_ALL is on; OpenAI otherwise.
    pipelineMode mints nothing, so it stays on the OpenAI path, which returns the instructions only."""
    settings = get_settings()
    if (
        req.mode not in ("guided_lesson", "plantao")
        or req.pipelineMode
        or "gemini" not in req.voiceProviders
        or not settings.gemini_api_key
    ):
        return "openai"
    for_everyone = req.mode == "plantao" and settings.gemini_plantao_all
    return "gemini" if for_everyone or user.id.lower() in settings.gemini_live_users else "openai"


def prompt_version() -> str:
    """The deploy that built Flua's prompt: the tag of FLY_IMAGE_REF (Fly sets it at runtime, e.g.
    registry.fly.io/flua-backend-gru:deployment-01ABC → deployment-01ABC), "sha256-<12 hex>" for an image
    pinned by digest, or "dev" outside Fly or without a tag."""
    image = get_settings().fly_image_ref.strip().rsplit("/", 1)[-1]  # name[:tag][@sha256:digest]
    if "@" in image:
        return "sha256-" + image.rsplit(":", 1)[-1][:12]
    return image.split(":", 1)[1] if ":" in image else "dev"


def model_for_level(level: str) -> str:
    """Básico (beginner) uses the mini model; intermediate and advanced use the full one."""
    settings = get_settings()
    if level in ("intermediate", "advanced"):
        return settings.openai_realtime_model_advanced or settings.openai_realtime_model or REALTIME_MODEL
    return settings.openai_realtime_model or REALTIME_MODEL


def model_for(req: RealtimeSessionRequest, *, mini: bool = False) -> str:
    """The app's modes (guided lesson, Plantão) always use the mini model, whatever level the request names, so
    a tampered app cannot ask for the dearer one (spec 2026-12-11-seguranca-voz-e-contas); so does a session the
    route marks `mini` (a free account's site lesson). Otherwise the site follows the level."""
    if mini or req.mode in ("guided_lesson", "plantao"):
        return model_for_level("beginner")
    return model_for_level(req.level)


def session_config(
    req: RealtimeSessionRequest, user: AuthUser | None, instructions: str, *, mini: bool = False,
) -> dict:
    """The realtime session as minted for the client. The eval (evals/flua) builds its sessions from this
    same function, so what it measures is what learners get. `mini`: the mini model whatever the level."""
    settings = get_settings()
    model = model_for(req, mini=mini)
    turn_detection = _turn_detection(turn_mode_for(req))
    config = {
        "type": "realtime",
        "model": model,
        "instructions": instructions,
        "audio": {
            "input": {
                "noise_reduction": {"type": settings.openai_realtime_noise_reduction},
                "transcription": _transcription_config(
                    req, user, settings.openai_realtime_transcribe_model,
                ),
                # Turn-taking config depends on turnMode (see _turn_detection):
                # educational tolerates learner pauses and is client-triggered;
                # responsive is the snappy auto-reply VAD. near_field noise
                # reduction runs before VAD so background noise won't false-trigger.
                "turn_detection": turn_detection,
            },
            "output": {"voice": req.voice},
        },
    }
    if req.mode == "plantao":  # its own speed, apart from the guided lesson's
        config["audio"]["output"]["speed"] = settings.openai_realtime_plantao_voice_speed
    elif req.mode == "guided_lesson":
        if req.language == "en":  # measured in English only (evals/flua/voice_timing.py)
            config["audio"]["output"]["speed"] = settings.openai_realtime_guided_voice_speed
        config["tools"] = [GUIDED_LESSON_TOOL]
        config["tool_choice"] = "auto"
    elif uses_goal_tool(req):
        config["tools"] = [LESSON_GOAL_TOOL]
        config["tool_choice"] = "auto"
    return config


async def create_session(
    req: RealtimeSessionRequest, user: AuthUser | None = None, *, mini: bool = False, balance_seconds: int | None = None,
    connect_within: int | None = None,
) -> dict:
    """Create the ephemeral client secret; returns {clientSecret, model, instructions, goalTool, promptVersion}.
    `mini`: the mini model whatever the level (model_for). `connect_within`: the seconds the secret opens sessions
    for, outside the wallet (None: OpenAI's own 600)."""
    settings = get_settings()
    # Flua's memory of recent mistakes; the guided lesson follows the app's script and skips it, and the Plantão
    # reads its own summaries instead.
    with_memory = user and req.mode not in ("guided_lesson", "plantao")
    mistakes = await learner_memory.recent(user.id) if with_memory else []
    summaries = await plantao.memory(user.id, req.plantao.targetLanguage) if user and req.mode == "plantao" else []
    instructions = build_tutor_instructions_from_request(req, user, mistakes, summaries)

    goal_tool = uses_goal_tool(req)
    version = prompt_version()
    if req.pipelineMode:
        return {
            "clientSecret": None, "model": None, "instructions": instructions, "goalTool": goal_tool,
            "promptVersion": version,
        }

    if not settings.openai_api_key:
        raise HTTPException(500, "OPENAI_API_KEY not configured")

    config = session_config(req, user, instructions, mini=mini)
    payload = {"session": config}
    window = plantao_wallet.connection_window(req, balance_seconds)
    if window is None:
        window = connect_within
    if window is not None:
        # OpenAI's minimum is 10 s. Expiry blocks new calls only. Active WebRTC needs a separate hangup.
        payload["expires_after"] = {"anchor": "created_at", "seconds": max(10, window)}
    model = config["model"]
    logger.info(
        "[Realtime] session provider=openai model=%s language=%s mode=%s goalTool=%s turnMode=%s vad=%s",
        model, req.language, req.mode, req.goalTool, turn_mode_for(req), config["audio"]["input"]["turn_detection"],
    )

    last_error = "unknown"
    for attempt in range(MAX_RETRIES + 1):
        try:
            async with http_client(timeout=SESSION_TIMEOUT_S) as client:
                res = await client.post(
                    "https://api.openai.com/v1/realtime/client_secrets",
                    json=payload,
                    headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                )
        except Exception as err:  # timeout / network
            last_error = type(err).__name__
            if attempt < MAX_RETRIES:
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            logger.warning("realtime session timeout after retries: %s", last_error)
            raise HTTPException(504, UNAVAILABLE) from err

        if res.status_code >= 500 and attempt < MAX_RETRIES:
            last_error = f"HTTP {res.status_code}"
            await asyncio.sleep(0.5 * (attempt + 1))
            continue
        if res.status_code != 200:
            logger.warning("realtime upstream error %s", res.status_code)
            raise HTTPException(502, UPSTREAM_ERROR)

        data = res.json()
        secret = data.get("value") or (data.get("client_secret") or {}).get("value")
        if not secret:
            raise HTTPException(502, "OpenAI did not return a client secret")
        return {
            "clientSecret": secret, "model": model, "instructions": instructions, "goalTool": goal_tool,
            "promptVersion": version,
        }

    logger.warning("realtime session failed after retries: %s", last_error)
    raise HTTPException(502, "O serviço de voz falhou após várias tentativas. Tente novamente.")
