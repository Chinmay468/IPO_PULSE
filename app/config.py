from typing import List, Optional
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="allow"
    )

    APP_NAME: str = "IPO Enquiry & Suggester Service"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"
    
    # Database URL: defaults to asyncpg postgresql, or fallback sqlite for dev/testing
    DATABASE_URL: str = "sqlite+aiosqlite:///./ipo.db"
    DATABASE_URL_UNPOOLED: Optional[str] = None

    @field_validator("DATABASE_URL", "DATABASE_URL_UNPOOLED", mode="before")
    @classmethod
    def normalize_database_url(cls, v: str) -> str:
        if isinstance(v, str):
            v = v.strip().strip('"').strip("'")
            if v.startswith("postgres://"):
                v = "postgresql+asyncpg://" + v[len("postgres://"):]
            elif v.startswith("postgresql://"):
                v = "postgresql+asyncpg://" + v[len("postgresql://"):]
            if v.startswith("postgresql+asyncpg://") and "?" in v:
                import urllib.parse
                parsed = urllib.parse.urlsplit(v)
                params = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
                cleaned = []
                for k, val in params:
                    if k == "sslmode":
                        cleaned.append(("ssl", val))
                    elif k == "channel_binding":
                        continue
                    else:
                        cleaned.append((k, val))
                new_query = urllib.parse.urlencode(cleaned)
                v = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))
        return v
    
    # Background Scraper Settings
    SCRAPER_ENABLED: bool = True
    SCRAPER_INTERVAL_MINUTES: int = 15
    
    # Registrar Settings
    LINK_INTIME_BASE_URL: str = "https://in.mpms.mufg.com/Initial_Offer/public-issues.html"
    LINK_INTIME_API_URL: str = "https://in.mpms.mufg.com/Initial_Offer/IPO.aspx"
    REQUEST_TIMEOUT_SECONDS: float = 10.0
    
    # CORS
    CORS_ORIGINS: List[str] = [
        "https://ipo-pulse-9e04.onrender.com",
        "https://ipopulse-app.duckdns.org",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://localhost:5173"
    ]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v):
        if isinstance(v, str):
            if v.startswith("[") and v.endswith("]"):
                import json
                try:
                    return json.loads(v)
                except Exception:
                    pass
            return [x.strip() for x in v.split(",") if x.strip()]
        return v

    # Authentication Settings (Single-User Admin)
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: Optional[str] = None  # Plain text password override (auto-hashed)
    ADMIN_PASSWORD_HASH: Optional[str] = "240be518fabd2724ddb6f04eeb1da5967448d7e831c08c8fa822809f74c720a9"  # Default: admin123
    JWT_SECRET_KEY: str = "ipo-pulse-secret-jwt-key-change-in-production"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 1440  # 24 hours

    # ── Telegram Bot Notifications ──────────────────────────────────────────
    TELEGRAM_BOT_TOKEN: Optional[str] = None
    TELEGRAM_CHAT_ID: Optional[str] = None
    TELEGRAM_NOTIFICATIONS_ENABLED: bool = True
    TELEGRAM_MIN_SCORE: float = 65.0
    TELEGRAM_MIN_GMP_PCT: float = 20.0
    TELEGRAM_MAINBOARD_ONLY: bool = True
    TELEGRAM_WEBHOOK_URL: Optional[str] = "https://ipo-pulse-9e04.onrender.com/api/v1/telegram/webhook"
    TELEGRAM_WEBHOOK_SECRET: Optional[str] = None  # X-Telegram-Bot-Api-Secret-Token validation

    # ── Groq LLM Settings ───────────────────────────────────────────────────
    GROQ_API_KEY: Optional[str] = None
    GROQ_API_KEY2: Optional[str] = None
    GROQ_API_KEY3: Optional[str] = None
    GROQ_API_KEY4: Optional[str] = None
    GROQ_API_KEY5: Optional[str] = None
    GROQ_API_KEYS: Optional[str] = None
    GROQ_MODEL: str = "openai/gpt-oss-120b"

    # ── Gemini LLM Settings ─────────────────────────────────────────────────
    GEMINI_API_KEY: Optional[str] = None
    GOOGLE_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-3.1-flash-lite"
    PRIMARY_LLM_PROVIDER: str = "gemini"  # "gemini" or "groq"


settings = Settings()

