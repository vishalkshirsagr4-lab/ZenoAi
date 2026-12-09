import os
from dataclasses import dataclass

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass


@dataclass(frozen=True)
class Config:
    bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    apinex_api_key: str = os.getenv("APINEX_API_KEY", "").strip()
    apinex_base_url: str = os.getenv("APINEX_BASE_URL", "https://api.apinex.bond/v1").strip().rstrip("/")
    apinex_model: str = os.getenv("APINEX_MODEL", "claude-sonnet-5.5").strip()
    xai_api_key: str = os.getenv("XAI_API_KEY", "").strip()
    xai_base_url: str = os.getenv("XAI_BASE_URL", "https://api.x.ai/v1").strip().rstrip("/")
    xai_model: str = os.getenv("XAI_MODEL", "grok-4.6").strip()
    groq_api_key: str = os.getenv("GROQ_API_KEY", "").strip()
    groq_base_url: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").strip().rstrip("/")
    groq_model: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b").strip()
    default_ai_provider: str = os.getenv("DEFAULT_AI_PROVIDER", "apinex").strip().lower()
    bot_name: str = os.getenv("BOT_NAME", "ZenoAI").strip() or "ZenoAI"
    database_path: str = os.getenv("DATABASE_PATH", "data/zenoai.db")
    system_prompt: str = os.getenv("AI_SYSTEM_PROMPT", "").strip()
    owner_id: int = int(os.getenv("OWNER_ID", "0") or "0")
    max_upload_mb: int = int(os.getenv("MAX_UPLOAD_MB", "15"))
    max_archive_unpacked_mb: int = int(os.getenv("MAX_ARCHIVE_UNPACKED_MB", "30"))
    max_archive_files: int = int(os.getenv("MAX_ARCHIVE_FILES", "300"))
    max_file_text_kb: int = int(os.getenv("MAX_FILE_TEXT_KB", "256"))
    max_context_messages: int = int(os.getenv("MAX_CONTEXT_MESSAGES", "12"))
    ai_max_tokens: int = int(os.getenv("AI_MAX_TOKENS", "16000"))


config = Config()


def validate_config():
    missing = []
    if not config.bot_token:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not config.apinex_api_key and not config.xai_api_key and not config.groq_api_key:
        missing.append("APINEX_API_KEY, XAI_API_KEY or GROQ_API_KEY (configure at least one AI provider)")
    if config.default_ai_provider not in {"apinex", "xai", "groq"}:
        raise RuntimeError("DEFAULT_AI_PROVIDER must be apinex, xai or groq.")
    if not config.owner_id:
        missing.append("OWNER_ID")
    if missing:
        raise RuntimeError("Missing required environment variables: " + ", ".join(missing))
    if config.max_upload_mb < 1 or config.max_upload_mb > 20:
        raise RuntimeError("MAX_UPLOAD_MB must be between 1 and 20.")
