import base64
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def _get_temp_base() -> Path:
    if os.name == "posix":
        base = Path("/tmp/media_bot")
    else:
        base = Path(tempfile.gettempdir()) / "media_bot"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _get_cookies_path() -> Path | None:
    cookies_b64 = os.getenv("COOKIES_BASE64", "").strip()
    if not cookies_b64:
        return None
    try:
        decoded = base64.b64decode(cookies_b64)
        cookies_path = Path("/tmp/cookies.txt") if os.name == "posix" else Path(tempfile.gettempdir()) / "cookies.txt"
        cookies_path.write_bytes(decoded)
        logger.info("Decoded COOKIES_BASE64 to %s", cookies_path)
        return cookies_path
    except Exception as exc:
        logger.warning("Failed to decode COOKIES_BASE64; continuing without cookies: %s", exc)
        return None


@dataclass(frozen=True)
class Config:
    bot_token: str
    owner_id: int
    private_gc_id: int
    database_url: str
    giphy_api_key: str
    port: int
    temp_dir: Path
    cookies_path: Path | None
    max_telegram_bytes: int = 50 * 1024 * 1024  # 50 MB Telegram Bot API limit
    ytdlp_target_mb: int = 48
    hunter_interval_seconds: int = 1800  # 30 minutes default


def load_config() -> Config:
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if not bot_token:
        raise ValueError("BOT_TOKEN environment variable is required")

    owner_id_raw = os.getenv("OWNER_ID", "").strip()
    if not owner_id_raw:
        raise ValueError("OWNER_ID environment variable is required")

    private_gc_raw = os.getenv("PRIVATE_GC_ID", "").strip()
    if not private_gc_raw:
        raise ValueError("PRIVATE_GC_ID environment variable is required")

    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise ValueError("DATABASE_URL environment variable is required")

    giphy_api_key = os.getenv("GIPHY_API_KEY", "").strip()
    port = int(os.getenv("PORT", "10000"))

    return Config(
        bot_token=bot_token,
        owner_id=int(owner_id_raw),
        private_gc_id=int(private_gc_raw),
        database_url=database_url,
        giphy_api_key=giphy_api_key,
        port=port,
        temp_dir=_get_temp_base(),
        cookies_path=_get_cookies_path(),
    )
