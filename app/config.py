from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://maxmirror:maxmirror@db:5432/maxmirror"

    max_bot_token: str
    max_api_base_url: str = "https://platform-api.max.ru"
    max_webhook_secret: str = ""

    # Telegram MTProto (Telethon) + SOCKS5 proxy
    tg_api_id: int = 0
    tg_api_hash: str = ""
    tg_phone: str = ""
    tg_proxy_host: str = ""
    tg_proxy_port: int = 0
    tg_proxy_user: str = ""
    tg_proxy_pass: str = ""
    tg_session_path: str = "data/telethon"


@lru_cache
def get_settings() -> Settings:
    return Settings()
