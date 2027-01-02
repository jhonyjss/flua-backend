"""Voice chat — OpenAI Responses API with server-owned tutor prompt."""
from app.schemas.voice import VoiceChatRequest
from app.services.openai_client import chat_responses
from app.services.tutor_instructions import build_tutor_instructions, cap_lesson_context
from app.utils.voice_chat import sanitize_conversation_turns

MAX_REPLY_TOKENS = 512


async def voice_chat(body: VoiceChatRequest) -> str:
    turns = sanitize_conversation_turns([m.model_dump() for m in body.messages])
    if not turns:
        raise ValueError("No valid messages provided")
    system = build_tutor_instructions(
        body.level,
        body.scenario,
        cap_lesson_context(body.lessonContext),
        body.studentName,
        body.language,
    )
    messages = [{"role": "system", "content": system}, *turns]
    # The model is the server's (OPENAI_VOICE_MODEL), never the client's: the site sent "gpt-4o-mini", which
    # OpenAI shuts down on 2027-01-14, and an old tab would keep sending it.
    return await chat_responses(messages, max_tokens=MAX_REPLY_TOKENS)
