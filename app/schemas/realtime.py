"""Schemas for the OpenAI Realtime ephemeral session endpoint."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.schemas.plantao import CorrectionMode, PlantaoGuidance, PlantaoTarget, WalletVersion, require_guidance

RealtimeVoice = Literal[
    "alloy", "ash", "ballad", "cedar", "coral", "echo", "marin", "sage", "shimmer", "verse",
]


VoiceProvider = Literal["openai", "gemini"]

Phrase = Annotated[str, Field(max_length=160)]


class GuidedItem(BaseModel):
    """One concept of the lesson, taught then practised: repeat it, then say it alone."""
    id: str = Field(min_length=1, max_length=64)
    english: Phrase = Field(min_length=1)
    portuguese: Phrase = ""
    note: str = Field("", max_length=200)
    # The "sua vez" request in Portuguese; empty lets Flua write it from the phrase and note.
    cue: str = Field("", max_length=200)
    accepts: list[Phrase] = Field(default_factory=list, max_length=4)


class GrammarForm(BaseModel):
    label: str = Field(min_length=1, max_length=30)
    english: Phrase = Field(min_length=1)
    portuguese: Phrase = ""


class GrammarMistake(BaseModel):
    wrong: Phrase = Field(min_length=1)
    right: Phrase = Field(min_length=1)
    why: str = Field("", max_length=180)


class GuidedGrammar(BaseModel):
    """The lesson's grammar point (the app's Lesson.grammar): Flua teaches it before the first item."""
    name: str = Field(min_length=1, max_length=80)
    rule: str = Field(min_length=1, max_length=320)
    forms: list[GrammarForm] = Field(default_factory=list, max_length=4)
    contrast: str = Field("", max_length=240)
    mistake: GrammarMistake | None = None
    recap: str = Field("", max_length=160)


class GuidedPlan(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    # Completes "hoje ele vai aprender a …" (the app's Lesson.skill).
    skill: str = Field(min_length=1, max_length=120)
    items: list[GuidedItem] = Field(min_length=1, max_length=8)
    # Optional so plans from older app builds stay valid.
    grammar: GuidedGrammar | None = None


class ReviewPhrase(BaseModel):
    """A phrase due for review (the app's spaced reviews), for Flua's warm-up recall."""

    english: str = Field(..., min_length=1, max_length=120)
    portuguese: str = Field(..., min_length=1, max_length=120)


class PlantaoSession(BaseModel):
    """The Plantão form (flueai-app docs/specs/2026-12-08-plantao-com-a-flua.md). `language` is the
    language guiding the conversation. targetLanguage is the language being learned."""
    # Made by the app when the learner taps "Começar conversa"; keys the time and the summary.
    sessionId: UUID
    topic: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    language: PlantaoGuidance
    targetLanguage: PlantaoTarget = "en"
    level: Literal["starting", "basic", "intermediate", "advanced"]
    # The app's own reserve (ADR 0004): its Gemini session did not connect, so it asks again for the same Plantão on
    # OpenAI only. The backend then never asks Google, and records the reserve as "client" (ADR 0005).
    openaiOnly: bool = False
    walletVersion: WalletVersion | None = None
    resume: bool = Field(False, strict=True)
    correctionMode: CorrectionMode = "teacher"

    @model_validator(mode="after")
    def _guidance(self) -> "PlantaoSession":
        require_guidance(self.targetLanguage, self.language)
        return self


class RealtimeSessionRequest(BaseModel):
    level: Literal["beginner", "intermediate", "advanced"] = "beginner"
    scenario: str = "english-tutor"
    voice: RealtimeVoice = "coral"
    lessonContext: str = ""
    studentName: str = ""
    language: Literal["en", "es", "pt"] = "en"
    # Profile preferences that configure how Flua teaches.
    explanationLanguage: Literal["pt", "en"] = "pt"
    learningGoals: list[str] = []
    # "lesson" follows the structured lesson path; "free_practice" is open,
    # student-led conversation (asks the goal first, no rigid syllabus).
    # "guided_lesson" is the app's voice lesson: the app owns the script and Flua
    # reports each evaluation through the registrar_resultado tool.
    # "plantao" is the app's Plantão com a Flua: a conversation on the learner's topic, with `plantao`.
    mode: Literal["lesson", "free_practice", "guided_lesson", "plantao"] = "lesson"
    plantao: PlantaoSession | None = None
    # Free practice only: a theme the client already chose (the app sends the
    # learner's unit, e.g. "Primeiros contatos — Cumprimentar e se apresentar").
    # Flua opens on it instead of the goal menu. Empty keeps the menu (the site).
    topic: str = ""
    # Guided lesson: keys the trial and the per-lesson time budget. Site lesson (mode "lesson"): the lesson's
    # LessonMeta id, which an account without a subscription needs (one of site_lessons.FREE_LESSON_IDS).
    lessonId: str = Field("", max_length=64, pattern=r"^[a-z0-9-]*$")
    plan: GuidedPlan | None = None
    # Free practice only: up to 3 phrases due for review. Flua opens with a quick
    # warm-up asking the learner to say each one from memory (retrieval practice).
    reviewPhrases: list[ReviewPhrase] = Field(default_factory=list, max_length=3)
    resumeFromItem: int = Field(0, ge=0)
    # Turn-taking: "educational" (default) tolerates long learner pauses and lets
    # the CLIENT decide when Flua responds (no barge-in); "responsive" keeps the
    # snappy auto-reply VAD (opt-in / future premium).
    turnMode: Literal["educational", "responsive", "conversational"] = "educational"
    # Lesson only: the client owns goal progress and asks Flua for a registrar_meta call after each
    # learner turn, like the guided lesson. False keeps the spoken "Correct!" marker (older clients).
    goalTool: bool = False
    pipelineMode: bool = False
    # The voice providers this client can drive. The app sends "gemini" in the guided lesson and the Plantão, on
    # iOS 14+ / Android 12+; the backend still decides (realtime.choose_provider). Older clients and the
    # site send nothing and stay on OpenAI.
    voiceProviders: list[VoiceProvider] = Field(default_factory=lambda: ["openai"], max_length=2)

    @model_validator(mode="after")
    def _guided_lesson_needs_a_plan(self) -> "RealtimeSessionRequest":
        if self.mode == "plantao" and self.plantao is None:
            raise ValueError("plantao needs the form: sessionId, topic, language and level")
        if self.mode == "plantao":
            if "language" in self.model_fields_set and self.language != self.plantao.targetLanguage:
                raise ValueError("language must match plantao.targetLanguage")
            self.language = self.plantao.targetLanguage
        elif self.language == "pt":
            raise ValueError("Portuguese voice practice requires Plantão")
        if self.mode != "guided_lesson":
            return self
        if not self.lessonId or self.plan is None:
            raise ValueError("guided_lesson needs lessonId and plan")
        if self.resumeFromItem >= len(self.plan.items):
            raise ValueError("resumeFromItem must point at an item of the plan")
        return self


class GuidedLessonAccess(BaseModel):
    """What the app shows on a lesson; the session mint is the one that decides."""
    canStart: bool
    # month_spent: a subscriber whose Flua minutes for the month are used (voice_minutes); the app
    # goes straight to the exercises instead of opening a lesson the session mint would refuse.
    reason: Literal["subscriber", "trial_available", "trial_in_progress", "trial_used", "month_spent", "unavailable"]
    # This lesson when it is one of the trials, otherwise the latest trial taken.
    trialLessonId: str | None = None
    # Trial lessons the account has taken; None for subscribers and when they could not be read.
    trialsUsed: int | None = None
    trialLimit: int


class LearnerTranscriptResponse(BaseModel):
    """POST /api/realtime/learner-transcript: the Transcrição de conferência (flueai-app ADR 0003)."""
    text: str


class RealtimeSessionResponse(BaseModel):
    success: bool
    # Which provider the session is on, for the whole session and its resumptions.
    provider: VoiceProvider = "openai"
    # When true clientSecret is an opaque API ticket, never a provider secret.
    mediaRelay: bool = False
    # Otherwise OpenAI: the ephemeral client secret (ek_...). Gemini: the ephemeral auth token's name, used once
    # as the WebSocket's access_token. Never the provider's API key.
    clientSecret: str | None = None
    model: str | None = None
    instructions: str | None = None
    # True when the session carries registrar_meta: the client may drive the lesson's goals with it.
    goalTool: bool = False
    # The backend deploy that built the instructions; the client echoes it in /session-metrics.
    promptVersion: str | None = None
    error: str | None = None


SkipReason = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}$")]


class SessionOutcomes(BaseModel):
    """Tool evaluations (registrar_resultado / registrar_meta) by result."""
    correto: int = Field(0, ge=0, le=2000)
    parcial: int = Field(0, ge=0, le=2000)
    incorreto: int = Field(0, ge=0, le=2000)
    fora_do_roteiro: int = Field(0, ge=0, le=2000)


class SessionMetricsRequest(BaseModel):
    """One voice session's counters, sent once by the client (flueai docs/flua-tutor/02-medir-e-enxugar.md,
    2b). A reconnect stays on the same row. No transcript text."""
    # Made by the client when the session starts: a resend of the same session never adds a second row.
    sessionId: UUID
    client: Literal["web", "app"]
    # plantao: needs flueai migration 20261208_plantao (the table's CHECK on mode).
    mode: Literal["lesson", "free_practice", "guided_lesson", "plantao"]
    language: Literal["en", "es", "pt"]
    level: Literal["beginner", "intermediate", "advanced"]
    model: str = Field(max_length=64)
    promptVersion: str = Field(max_length=128)
    lessonId: str = Field("", max_length=64)
    durationSeconds: int = Field(ge=0, le=7200)
    learnerTurns: int = Field(ge=0, le=2000)
    fluaTurns: int = Field(ge=0, le=2000)
    fluaWords: int = Field(ge=0, le=200_000)
    fluaWordsMax: int = Field(ge=0, le=5000)
    openingWords: int = Field(ge=0, le=5000)
    # Connection to the learner's first accepted turn; null when they never spoke.
    openingSeconds: Annotated[float, Field(ge=0, le=7200)] | None
    outcomes: SessionOutcomes
    goalsReached: int = Field(ge=0, le=100)
    goalsAfterMisses: int = Field(ge=0, le=100)
    skippedTurns: dict[SkipReason, Annotated[int, Field(ge=0, le=2000)]] = Field(max_length=10)
    silenceNudges: int = Field(ge=0, le=1000)
    unreadableEvaluations: int = Field(ge=0, le=1000)
    reconnects: int = Field(ge=0, le=1000)
    endedBy: Literal["learner", "time", "left", "error"]
    # Gemini's Transcrição de conferência (flueai-app ADR 0003). Optional: the web and older app builds send none.
    transcriptChecks: int = Field(0, ge=0, le=2000)
    transcriptFallbacks: int = Field(0, ge=0, le=2000)
    transcriptDisagreements: int = Field(0, ge=0, le=2000)
    transcriptMsMax: int = Field(0, ge=0, le=60_000)

    @model_validator(mode="after")
    def _portuguese_metrics(self) -> "SessionMetricsRequest":
        if self.language == "pt" and self.mode != "plantao":
            raise ValueError("Portuguese voice metrics require Plantão")
        return self
