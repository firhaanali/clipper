from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    anthropic_api_key: str = ""
    claude_model: str = "claude-haiku-5-5"
    openrouter_api_key: str = ""
    openrouter_model: str = "openai/gpt-6-luna-pro"
    openrouter_fallback_model: str = "deepseek/deepseek-v4.1-flash-1017"
    openrouter_reasoning_effort: str = "low"
    llm_provider: str = "anthropic"
    llm_max_tokens: int = 16000
    llm_timeout_s: float = 120.0
    llm_input_usd_per_mtok: float = 0.0
    llm_output_usd_per_mtok: float = 0.0

    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    youtube_privacy: str = "private"
    youtube_api_upload: bool = False

    instagram_graph_version: str = "v26.0"
    instagram_app_id: str = ""
    instagram_access_token: str = ""
    instagram_api_upload: bool = False
    instagram_app_secret: str = ""

    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    telegram_approver_chat_ids: str = ""

    approval_mode: str = "auto"
    auto_queue_days: int = 3
    clip_expire_days: int = 3
    pack_drive_folder: str = ""

    drive_service_account_file: str = ""
    drive_final_folder_id: str = ""
    drive_done_folder_id: str = ""
    drive_music_folder_id: str = ""
    drive_failed_folder_id: str = ""

    token_encryption_key: str = ""
    status_token: str = ""

    database_url: str = "postgresql+psycopg2://sebar:sebar@localhost:5432/sebar"
    redis_url: str = "redis://localhost:6379/0"

    timezone: str = "Asia/Jakarta"
    temp_dir: str = "/tmp/sebar"
    media_dir: str = "media"
    dry_run: bool = True
    log_level: str = "INFO"

    products_csv_path: str = "data/products.csv"

    whisper_model: str = "small"
    whisper_compute_type: str = "int8"
    transcribe_provider: str = "local"
    groq_api_key: str = ""
    groq_whisper_model: str = "whisper-large-v3-turbo"

    @property
    def assets_dir(self) -> Path:
        return BASE_DIR / "assets"

    @property
    def font_path(self) -> Path:
        return self.assets_dir / "fonts" / "Roboto-Bold.ttf"


settings = Settings()
