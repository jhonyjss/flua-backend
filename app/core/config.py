"""Application settings (pydantic-settings, loaded from env / .env)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

CLAUDE_HAIKU_55 = "claude-haiku-5-5"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # App
    app_env: str = "development"
    # Set by Fly at runtime (registry.fly.io/<app>:deployment-<id>); its tag versions Flua's prompt.
    fly_image_ref: str = ""
    cors_origins: str = "http://localhost:5555"
    frontend_url: str = "http://localhost:5555"

    # Supabase
    supabase_url: str = ""
    supabase_jwt_secret: str = ""
    supabase_service_key: str = ""

    # AI providers
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-4-5"
    anthropic_model_haiku: str = "claude-3-5-haiku-20241022"
    anthropic_model_text_tutor: str = CLAUDE_HAIKU_55
    anthropic_model_sonnet: str = "claude-sonnet-4-20250514"
    openai_api_key: str = ""
    # gpt-4o-mini shuts down on 2027-01-14; OpenAI's deprecations page names gpt-6-luna as its replacement.
    openai_voice_model: str = "gpt-6-luna"
    # The Resumo do Plantão: one cheap text call per Plantão, answered in JSON (services/plantao.py).
    openai_plantao_summary_model: str = "gpt-6-luna"
    # gpt-6-luna reasons at "medium" by default: slower voice replies, reasoning tokens spent from
    # max_output_tokens, and a custom temperature refused. "none" keeps it a plain text model. Empty sends no
    # reasoning field (openai_client.reasoning_fields), as gpt-4* models need.
    openai_text_reasoning_effort: str = "none"
    # OpenAI Realtime (voice class). Env-overridable so models can be swapped
    # without a redeploy. Values must be valid IDs from GET /v1/models or the
    # session mint 404s (model_not_found) and voice breaks entirely.
    # mini = ~3x cheaper audio ($10/$20 per 1M vs $32/$64) than the full family.
    openai_realtime_model: str = "gpt-realtime-2.1-mini"
    # Intermediate and advanced learners talk longer and more freely: the full model hears accents and
    # nuance better. Beginners keep the mini (realtime.model_for_level).
    openai_realtime_model_advanced: str = "gpt-realtime-2.1"
    # gpt-4o-transcribe keeps the biasing `prompt` (accuracy for PT/EN + names);
    # gpt-realtime-whisper is cheaper but drops the prompt. STT cost is tiny next
    # to the realtime audio, so accuracy wins by default.
    openai_realtime_transcribe_model: str = "gpt-4o-transcribe"
    openai_realtime_noise_reduction: str = "far_field"  # near_field | far_field
    # semantic_vad eagerness for free practice (flueai docs/flua-tutor/04-professor-por-voz.md).
    # "low" gives a learner searching for a word the most time and can lengthen the wait; compare with "medium".
    openai_realtime_vad_eagerness: Literal["low", "medium", "high", "auto"] = "low"
    # The tool lessons' end of turn (guided_lesson and the site's lesson with goalTool). Measured with audio
    # (evals/flua/voice_timing.py, 2026-11-12): "low" waited 4-8.6 s on short complete answers ("I am Ana.",
    # "Hello!"), its 8 s timeout; "medium" closes most turns in ~0.9 s against server VAD's 1.7 s; "high" cut
    # mid-sentence pauses. The client asks for every reply here, so a long wait is dead air.
    openai_realtime_lesson_vad_eagerness: Literal["low", "medium", "high", "auto"] = "medium"
    # Flua's speaking speed in the app's guided lesson (audio.output.speed; the API takes 0.25-1.5, 1.0 is its
    # default). Above 1.0 to keep the class moving; the other modes keep the API default.
    openai_realtime_guided_voice_speed: float = Field(1.1, ge=0.8, le=1.3)
    # The Plantão's own speaking speed (same bounds). It used the guided lesson's; owner's decision of 2026-12-11:
    # a conversation at the API default. The speed only changes playback, never what Flua says.
    openai_realtime_plantao_voice_speed: float = Field(1.0, ge=0.8, le=1.3)
    # Gemini Live: alternative voice provider for the app's guided lesson and Plantão (flueai-app ADRs 0002 and
    # 0004). The accounts in GEMINI_LIVE_USER_IDS (comma-separated, empty = nobody) get it in both, and only with
    # a key. Without a build, on the next session: emptying the key sends every app back to OpenAI; emptying the
    # list does too while GEMINI_PLANTAO_ALL is off.
    gemini_api_key: str = ""
    gemini_live_user_ids: str = ""
    # The Plantão on Gemini for every account whose app can drive it, not only the list. Never the guided lesson.
    gemini_plantao_all: bool = False
    first_conversation_enabled: bool = False
    first_conversation_daily_cap: int = Field(100, ge=1, le=5000)
    gemini_live_model: str = "gemini-4-live"
    gemini_plantao_tts_model: str = "gemini-3.8-flash-lite-tts"
    # Provisional until the owner's listening test (rollout step 3): a female prebuilt voice and Brazilian
    # Portuguese, the language Flua explains in. An empty language code leaves it out of the token. The Plantão
    # never sets the language code (its English took a Portuguese accent), only the guided lesson does.
    gemini_live_voice: str = "Kore"
    gemini_live_language_code: str = "pt-BR"
    replicate_api_key: str = ""
    elevenlabs_api_key: str = ""
    google_tts_api_key: str = ""
    deepgram_api_key: str = ""

    classroom_v2_enabled: bool = False
    classroom_v2_users: str = ""
    classroom_voice_speed: float = Field(0.9, ge=0.75, le=1.1)
    classroom_teaching_pilot_enabled: bool = False
    classroom_roleplay_pilot_enabled: bool = False

    # Telegram error alerts (dormant unless both are set)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Stripe
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_starter_monthly: str = ""
    stripe_price_starter_yearly: str = ""
    stripe_price_pro_monthly: str = ""
    stripe_price_pro_yearly: str = ""

    # RevenueCat (in-app purchases on the App Store and Google Play)
    revenuecat_secret_key: str = ""
    # The exact Authorization header value set on the RevenueCat webhook (e.g. "Bearer <random>").
    revenuecat_webhook_auth: str = ""

    # The Spanish course: off, PATCH /profile refuses the change to it (services/user_data.py). The site also
    # writes target_language straight to Supabase, which this does not stop. Results already made are always saved.
    spanish_enabled: bool = False
    # The pilot: with SPANISH_ENABLED off, these accounts (comma-separated ids, empty = none) have the course anyway.
    spanish_user_ids: str = ""
    # One language per subscription (services/plan_language.py). On only after flueai's migration
    # 20261230000100_subscription_language.sql; the database's own lock is another migration, after this.
    subscription_language_lock_enabled: bool = False

    # Plantão wallet v1 and sales are separate rollouts. Keeping sales off must
    # not block already purchased minutes or the delivery of refunds.
    plantao_media_key: str = Field("", repr=False)
    plantao_wallet_enabled: bool = False
    plantao_wallet_launch_at: str = ""
    plantao_packs_enabled: bool = False
    plantao_packs_app_ids: str = ""
    # SANDBOX is only for a separate staging/test backend and database.
    plantao_packs_environment: Literal["PRODUCTION", "SANDBOX"] = "PRODUCTION"
    plantao_packs_120_enabled: bool = False

    # The free perks' person key: HMAC of the normalized e-mail (services/free_perks.py). Empty: the free Plantão
    # minutes and the trial lessons fail closed (logged).
    perk_identity_secret: str = ""
    # Accounts that are each their own person for the free perks (comma-separated ids, empty = none): the stores'
    # review accounts, "+" addresses of the owner's Gmail, which would otherwise share his free minutes and trials.
    # Their sandbox subscriptions also count in production (revenuecat.py): it is how the stores review a purchase.
    perk_exempt_user_ids: str = ""

    # Google Analytics 4: the account deletion also asks GA4 to delete that User-ID's events.
    # The property's numeric id and the JSON key of a service account with access to it.
    ga4_property_id: str = ""
    ga4_service_account_json: str = ""

    @field_validator("first_conversation_enabled", "gemini_plantao_all", "plantao_wallet_enabled", "plantao_packs_enabled",
                     "plantao_packs_120_enabled", "spanish_enabled", mode="before")
    @classmethod
    def _empty_is_off(cls, value: object) -> object:
        """A blank GEMINI_PLANTAO_ALL (empty secret or .env line) is off, not a startup error."""
        return False if isinstance(value, str) and not value.strip() else value

    @property
    def perk_exempt_users(self) -> set[str]:
        return {u.strip().lower() for u in self.perk_exempt_user_ids.split(",") if u.strip()}

    @property
    def gemini_live_users(self) -> set[str]:
        return {u.strip().lower() for u in self.gemini_live_user_ids.split(",") if u.strip()}

    def spanish_for(self, user_id: str) -> bool:
        pilot = {u.strip().lower() for u in self.spanish_user_ids.split(",") if u.strip()}
        return self.spanish_enabled or user_id.lower() in pilot

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def stripe_price_id(self, plan: str, billing: str) -> str:
        """Resolve the Stripe price ID for plan ('starter'|'pro') + billing ('monthly'|'yearly')."""
        return {
            ("starter", "monthly"): self.stripe_price_starter_monthly,
            ("starter", "yearly"): self.stripe_price_starter_yearly,
            ("pro", "monthly"): self.stripe_price_pro_monthly,
            ("pro", "yearly"): self.stripe_price_pro_yearly,
        }.get((plan, billing), "")


@lru_cache
def get_settings() -> Settings:
    return Settings()
