from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Telegram
    bot_token: str = Field(alias="BOT_TOKEN")
    # Owner/admin Telegram user (or group) id that receives user feedback and
    # bug reports. Leave unset to only store feedback in the database.
    admin_chat_id: int | None = Field(default=None, alias="ADMIN_CHAT_ID")

    # OpenAI
    openai_api_key: str = Field(alias="OPENAI_API_KEY")
    question_model: str = Field(default="gpt-6.1-terra", alias="QUESTION_MODEL")
    feedback_model: str = Field(default="gpt-6-luna", alias="FEEDBACK_MODEL")
    tts_model: str = Field(default="gpt-realtime-2.1-mini", alias="TTS_MODEL")
    tts_voice: str = Field(default="ash", alias="TTS_VOICE")
    stt_model: str = Field(default="gpt-transcribe", alias="STT_MODEL")

    # Database
    postgres_host: str = Field(default="localhost", alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5432, alias="POSTGRES_PORT")
    postgres_user: str = Field(default="interview", alias="POSTGRES_USER")
    postgres_password: str = Field(default="interview", alias="POSTGRES_PASSWORD")
    postgres_db: str = Field(default="interview_bot", alias="POSTGRES_DB")

    # Redis
    redis_host: str = Field(default="localhost", alias="REDIS_HOST")
    redis_port: int = Field(default=6379, alias="REDIS_PORT")

    # App behaviour
    # Number of questions generated per batch. Batches are topped up invisibly
    # so the user experiences one continuous flow of questions until the paywall.
    questions_per_session: int = Field(default=5, alias="QUESTIONS_PER_SESSION")
    max_answer_seconds: int = Field(default=180, alias="MAX_ANSWER_SECONDS")
    sessions_per_day: int = Field(default=3, alias="SESSIONS_PER_DAY")
    free_questions_limit: int = Field(default=10, alias="FREE_QUESTIONS_LIMIT")
    # Pro subscription — priced in Telegram Stars (XTR). One purchase grants
    # `pro_period_days` of Pro access; renewals stack onto any remaining time.
    pro_price_stars: int = Field(default=300, alias="PRO_PRICE_STARS")
    pro_period_days: int = Field(default=30, alias="PRO_PERIOD_DAYS")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # Dodo Payments (card-based checkout)
    dodo_mode: str = Field(default="test_mode", alias="DODO_MODE")
    dodo_api_key: str = Field(default="", alias="DODO_API_KEY")
    dodo_webhook_secret: str = Field(default="", alias="DODO_WEBHOOK_SECRET")
    dodo_product_id_monthly: str = Field(default="", alias="DODO_PRODUCT_ID_MONTHLY")
    dodo_product_id_yearly: str = Field(default="", alias="DODO_PRODUCT_ID_YEARLY")
    dodo_return_url: str = Field(default="", alias="DODO_RETURN_URL")

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        return f"redis://{self.redis_host}:{self.redis_port}/0"


@lru_cache
def get_settings() -> Settings:
    return Settings()
