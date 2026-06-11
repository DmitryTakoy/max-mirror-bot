"""Telethon client factory: MTProto goes through the SOCKS5 proxy."""

from telethon import TelegramClient

from app.config import get_settings


def build_telegram_client() -> TelegramClient:
    settings = get_settings()
    proxy = None
    if settings.tg_proxy_host:
        import python_socks

        # The proxy rejects SOCKS5 connections to IP-literal destinations
        # (MTProto DCs are bare IPs), but HTTP CONNECT tunnels work.
        proxy = {
            "proxy_type": python_socks.ProxyType.HTTP,
            "addr": settings.tg_proxy_host,
            "port": settings.tg_proxy_port,
            "username": settings.tg_proxy_user,
            "password": settings.tg_proxy_pass,
            "rdns": True,
        }

    return TelegramClient(
        settings.tg_session_path,
        settings.tg_api_id,
        settings.tg_api_hash,
        proxy=proxy,
    )
