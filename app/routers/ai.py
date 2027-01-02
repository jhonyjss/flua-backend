"""AI endpoints — full parity with server/api/ai/*."""
import json
import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError

from app.core.auth import AuthUser
from app.core.rate_limit import rate_limited
from app.schemas.ai import (
    AssistRequest,
    AssistResult,
    ConversationResponseRequest,
    ConversationResponseResult,
    DynamicExamplesRequest,
    DynamicExamplesResult,
    GenerateClassRequest,
    GenerateClassResult,
    GenerateImageRequest,
    GenerateImageResult,
    GenerateRoomRequest,
    GenerateRoomResult,
    GenerateSuggestionsRequest,
    GenerateSuggestionsResult,
    GrammarAnalysisRequest,
    GrammarAnalysisResult,
    HelpAnswerRequest,
    HelpAnswerResult,
    LearningRecommendationsRequest,
    LearningRecommendationsResult,
    ScoreRepeatResult,
    TranscribeJsonRequest,
    TranscribeResult,
    ValidateObjectiveRequest,
    ValidateObjectiveResult,
)
from app.schemas.bounds import LANGUAGE_PATTERN
from app.schemas.evaluation import EvaluateLessonRequest, LessonEvaluationResult
from app.schemas.learning_intel import (
    RagDocumentIn,
    RagIngestResult,
    TutorRespondRequest,
    TutorRespondResult,
)
from app.schemas.speech import SpeechCorrectionRequest, SpeechCorrectionResponse
from app.services.ai.assist import assist
from app.services.ai.conversation import run_conversation
from app.services.ai.dynamic_examples import dynamic_examples
from app.services import supabase_admin as db
from app.services.ai import rag
from app.services.ai.evaluate_lesson import evaluate_lesson
from app.services.ai.tutor_respond import respond as tutor_respond
from app.services.ai.generate_class import generate_class
from app.services.ai.generate_image import generate_image
from app.services.ai.generate_room import generate_room
from app.services.ai.grammar import analyze_grammar
from app.services.ai.help_answer import help_answer
from app.services.ai.recommendations import learning_recommendations
from app.services.ai.suggestions import generate_suggestions
from app.services.ai.validate_objective import validate_objective
from app.services import repeat_scoring, stt
from app.services.conversation_credits import is_admin
from app.services.speech_correction import correct_speech

logger = logging.getLogger("flueai.ai")
router = APIRouter(prefix="/api/ai", tags=["ai"])
ai_guard = rate_limited("ai", max_requests=60, window_seconds=60)
# The learner's text routes, all from one daily allowance; the admin ones keep only the limit per minute.
text_guard = rate_limited("ai", max_requests=60, window_seconds=60, per_day=300)
# /api/ai/assist stays open to every signed-in account (the rooms' guide uses it), with its own lower limit
# (owner's decision D2, 11/12/2026: 10 a minute per account) and a bounded body. The limiter counts in each
# machine's memory and Fly runs up to ASSIST_MACHINES machines (fly.toml), so each one allows its share.
ASSIST_PER_MINUTE = 10
ASSIST_MACHINES = 2
assist_guard = rate_limited("ai_assist", max_requests=ASSIST_PER_MINUTE // ASSIST_MACHINES, window_seconds=60)
ADMIN_ONLY = {"code": "admin_only", "message": "Só administradores usam esta rota."}


async def admin_guard(user: AuthUser = Depends(ai_guard)) -> AuthUser:
    """The site's AI authoring routes (generate-class, generate-room, generate-image): admins only
    (flueai-app spec 2026-12-11-seguranca-voz-e-contas), so another account spends no LLM or Replicate.
    An unreadable profile is not an admin (is_admin fails closed)."""
    if not await is_admin(user.id):
        raise HTTPException(403, ADMIN_ONLY)
    return user


@router.post("/grammar-analysis", response_model=GrammarAnalysisResult)
async def grammar_analysis(body: GrammarAnalysisRequest, user: AuthUser = Depends(text_guard)) -> GrammarAnalysisResult:
    return await analyze_grammar(body)


@router.post("/evaluate-lesson", response_model=LessonEvaluationResult)
async def evaluate_lesson_route(
    body: EvaluateLessonRequest, user: AuthUser = Depends(text_guard),
) -> LessonEvaluationResult:
    return await evaluate_lesson(user.id, body)


@router.post("/tutor/respond", response_model=TutorRespondResult)
async def tutor_respond_route(
    body: TutorRespondRequest, user: AuthUser = Depends(text_guard),
) -> TutorRespondResult:
    """Text tutor reply grounded in the student's profile + the pedagogical RAG,
    with anti-hallucination guardrails. Isolated by the authenticated user."""
    result = await tutor_respond(user.id, body.message, language=body.language, level=body.level)
    return TutorRespondResult(**result)


@router.post("/rag/ingest", response_model=RagIngestResult)
async def rag_ingest_route(body: RagDocumentIn, user: AuthUser = Depends(ai_guard)) -> RagIngestResult:
    """Ingest one verified pedagogical document into the RAG (admin only)."""
    profile = await db.select_one("profiles", {"id": user.id})
    if not profile or profile.get("role") != "admin":
        raise HTTPException(403, "Apenas administradores podem ingerir conteúdo do RAG.")
    count = await rag.ingest_document(body.model_dump())
    return RagIngestResult(document_title=body.title, chunks=count)


@router.post("/conversation-response", response_model=ConversationResponseResult)
async def conversation_response(
    body: ConversationResponseRequest, user: AuthUser = Depends(text_guard),
) -> ConversationResponseResult:
    ok, response, err = await run_conversation(body)
    if not ok:
        return ConversationResponseResult(success=False, error=err or "Failed to generate response")
    return ConversationResponseResult(success=True, response=response)


@router.post("/help-answer", response_model=HelpAnswerResult)
async def help_answer_route(body: HelpAnswerRequest, user: AuthUser = Depends(text_guard)) -> HelpAnswerResult:
    return await help_answer(body)


@router.post("/learning-recommendations", response_model=LearningRecommendationsResult)
async def learning_recommendations_route(
    body: LearningRecommendationsRequest, user: AuthUser = Depends(text_guard),
) -> LearningRecommendationsResult:
    return await learning_recommendations(body)


@router.post("/validate-objective", response_model=ValidateObjectiveResult)
async def validate_objective_route(
    body: ValidateObjectiveRequest, user: AuthUser = Depends(text_guard),
) -> ValidateObjectiveResult:
    return await validate_objective(body)


@router.post("/generate-suggestions", response_model=GenerateSuggestionsResult)
async def generate_suggestions_route(
    body: GenerateSuggestionsRequest, user: AuthUser = Depends(text_guard),
) -> GenerateSuggestionsResult:
    return await generate_suggestions(body)


@router.post("/dynamic-examples", response_model=DynamicExamplesResult)
async def dynamic_examples_route(
    body: DynamicExamplesRequest, user: AuthUser = Depends(text_guard),
) -> DynamicExamplesResult:
    return await dynamic_examples(body)


# A learner's input (owner's decision D2): a guide prompt is about 1,000 to 2,500 characters. Admins write longer
# texts in the authoring screens, so the cap is not theirs (review, 11/12/2026); AssistRequest still bounds them.
ASSIST_TEXT_MAX = 4000
ASSIST_CONTEXT_MAX = 2000
ASSIST_TOO_LONG = {"code": "assist_input_too_long", "message": "Texto grande demais para o assistente."}


@router.post("/assist", response_model=AssistResult)
async def assist_route(body: AssistRequest, user: AuthUser = Depends(assist_guard)) -> AssistResult:
    too_long = len(body.text) > ASSIST_TEXT_MAX or len(body.context or "") > ASSIST_CONTEXT_MAX
    if too_long and not await is_admin(user.id):
        raise HTTPException(422, ASSIST_TOO_LONG)
    return await assist(body)


@router.post("/generate-class", response_model=GenerateClassResult)
async def generate_class_route(body: GenerateClassRequest, user: AuthUser = Depends(admin_guard)) -> GenerateClassResult:
    return await generate_class(body)


@router.post("/generate-room", response_model=GenerateRoomResult)
async def generate_room_route(body: GenerateRoomRequest, user: AuthUser = Depends(admin_guard)) -> GenerateRoomResult:
    return await generate_room(body)


@router.post("/generate-image", response_model=GenerateImageResult)
async def generate_image_route(body: GenerateImageRequest, user: AuthUser = Depends(admin_guard)) -> GenerateImageResult:
    return await generate_image(body)


MAX_FILE_BYTES = 500_000  # a 6 s take of the app is about 100 KB
MAX_PCM_BYTES = 2_000_000  # about one minute at 16 kHz
AUDIO_TOO_LARGE = "Áudio grande demais"
# The whole body: the audio, in base64 when it is JSON, plus the short text fields and the part headers.
MAX_FORM_BYTES = MAX_FILE_BYTES + 64_000
MAX_JSON_BYTES = MAX_PCM_BYTES * 4 // 3 + 64_000


async def _read_audio_body(request: Request, max_bytes: int) -> None:
    """Read the body up to the cap before parsing it (declared or chunked), so an oversized upload never fills
    memory or disk. Starlette then parses the form or the JSON from the body already read."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise HTTPException(413, AUDIO_TOO_LARGE)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise HTTPException(413, AUDIO_TOO_LARGE)
    request._body = bytes(body)


@router.post("/transcribe", response_model=TranscribeResult)
async def transcribe_route(
    request: Request,
    user: AuthUser = Depends(rate_limited("stt", max_requests=120, window_seconds=60, per_day=400)),
) -> TranscribeResult:
    if "multipart/form-data" in request.headers.get("content-type", ""):
        await _read_audio_body(request, MAX_FORM_BYTES)
        form = await request.form(max_files=1, max_fields=8)
        language = _form_text(form, "language", max_length=10) or "en"
        if not re.fullmatch(LANGUAGE_PATTERN, language):
            raise HTTPException(422, "language is invalid")
        audio = form.get("audio")
        if audio is None or isinstance(audio, str):
            return TranscribeResult(success=False, error="Áudio vazio")
        data = await audio.read(MAX_FILE_BYTES + 1)
        if not data:
            return TranscribeResult(success=False, error="Áudio vazio")
        if len(data) > MAX_FILE_BYTES:
            raise HTTPException(413, AUDIO_TOO_LARGE)
        return await stt.transcribe_file(user.id, data, audio.content_type or "audio/webm", language)
    await _read_audio_body(request, MAX_JSON_BYTES)
    try:
        body = TranscribeJsonRequest.model_validate_json(await request.body())
    except ValidationError as err:
        raise HTTPException(422, "Invalid transcription request") from err
    if len(body.audio) * 3 // 4 - body.audio[-2:].count("=") > MAX_PCM_BYTES:
        raise HTTPException(413, AUDIO_TOO_LARGE)
    return await stt.transcribe_json(user.id, body)


def _form_text(form, name: str, *, max_length: int, required: bool = False) -> str | None:
    value = form.get(name)
    if value is None or value == "":
        if required:
            raise HTTPException(422, f"{name} is required")
        return None
    if not isinstance(value, str) or len(value) > max_length:
        raise HTTPException(422, f"{name} is invalid")
    return value


@router.post("/score-repeat", response_model=ScoreRepeatResult)
async def score_repeat_route(
    request: Request,
    user: AuthUser = Depends(rate_limited("score_repeat", max_requests=120, window_seconds=60, per_day=500)),
) -> ScoreRepeatResult:
    """A sentence said in a route event, scored against the phrase and its accepted variations.

    Multipart: audio, phrase, accepts (JSON list), eventId, itemId."""
    if "multipart/form-data" not in request.headers.get("content-type", ""):
        raise HTTPException(422, "Expected multipart/form-data")
    await _read_audio_body(request, MAX_FORM_BYTES)
    form = await request.form(max_files=1, max_fields=8)
    phrase = _form_text(form, "phrase", max_length=200, required=True)
    accepts = _form_text(form, "accepts", max_length=4000) or "[]"
    event_id = _form_text(form, "eventId", max_length=64)
    item_id = _form_text(form, "itemId", max_length=64)
    try:
        variations = json.loads(accepts)
    except json.JSONDecodeError as err:
        raise HTTPException(422, "accepts must be a JSON list of sentences") from err
    if not isinstance(variations, list) or len(variations) > 12 or not all(
        isinstance(v, str) and 0 < len(v) <= 200 for v in variations
    ):
        raise HTTPException(422, "accepts must be a JSON list of sentences")
    audio = form.get("audio")
    if audio is None or isinstance(audio, str):
        raise HTTPException(422, "Áudio vazio")
    data = await audio.read(MAX_FILE_BYTES + 1)
    if not data:
        raise HTTPException(422, "Áudio vazio")
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(413, AUDIO_TOO_LARGE)
    scored = await repeat_scoring.score_repeat(
        user.id, data, audio.content_type or "audio/m4a", phrase, variations, event_id, item_id,
    )
    return ScoreRepeatResult(**scored)


@router.post("/speech-correct", response_model=SpeechCorrectionResponse)
async def speech_correct(
    body: SpeechCorrectionRequest,
    user: AuthUser = Depends(admin_guard),
) -> SpeechCorrectionResponse:
    """Admins only: no client calls it, and it computes here, on the processor that carries the Plantões."""
    return await correct_speech(body)
