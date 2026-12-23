from utils.helpers import format_bytes, h


class BotUserError(Exception):
    """Exception carrying a pre-translated, human-readable HTML message."""

    def __init__(self, user_message: str) -> None:
        super().__init__(user_message)
        self.user_message = user_message


def translate_error(exc: Exception | str, context: str = "") -> str:
    """Translate raw yt-dlp, FFmpeg, Telegram, or network errors into clear HTML messages."""
    if isinstance(exc, BotUserError):
        return exc.user_message

    raw = str(exc).strip()
    lower = raw.lower()

    # 1. File > 50 MB
    if "file_too_large" in lower or "request entity too large" in lower or "exceeds 50" in lower:
        return (
            "📦 <b>File Too Large for Telegram</b>\n"
            f"{h(raw)}\n\n"
            "💡 <i>Telegram Bot API limits uploads to 50 MB. Try a shorter clip or download in 480p.</i>"
        )

    # 2. Private / Login required (Instagram / X / etc.)
    if any(
        k in lower
        for k in (
            "login required",
            "sign in to confirm",
            "private",
            "cookies",
            "authentication",
            "requested content is not available",
            "nsfw",
            "restricted",
            "401",
            "403",
        )
    ):
        if "age" in lower or "geo" in lower or "country" in lower:
            return (
                "🌍 <b>Geo-Blocked or Age-Restricted</b>\n"
                "This media is restricted by region or age on the server's IP.\n"
                "💡 <i>Try providing fresh cookies via COOKIES_BASE64 or downloading from another source.</i>"
            )
        return (
            "🔒 <b>Login / Cookies Required</b>\n"
            "The platform blocked access (private account, login wall, or expired cookies).\n"
            "💡 <i>Set or refresh <code>COOKIES_BASE64</code> in your environment variables.</i>"
        )

    # 3. Geo-blocked / Age-restricted
    if any(k in lower for k in ("geo-restricted", "not available in your country", "age-restricted", "confirm your age")):
        return (
            "🌍 <b>Geo-Blocked or Age-Restricted</b>\n"
            "YouTube/platform restricted this video for the server's IP or requires age verification."
        )

    # 4. 429 Rate limit
    if "429" in lower or "too many requests" in lower or "rate limit" in lower:
        return (
            "⏳ <b>Rate Limited (HTTP 429)</b>\n"
            "The platform is temporarily throttling requests.\n"
            "💡 <i>Please wait 10–15 minutes before trying again.</i>"
        )

    # 5. Deleted / Invalid URL / Unsupported
    if any(
        k in lower
        for k in (
            "unsupported url",
            "unable to extract",
            "video unavailable",
            "has been removed",
            "does not exist",
            "404",
            "not found",
            "invalid url",
            "no video formats found",
        )
    ):
        return (
            "❌ <b>Media Unavailable or Invalid URL</b>\n"
            "The post may have been deleted, expired, or the URL is unsupported."
        )

    # 6. FFmpeg timeout / OOM
    if any(k in lower for k in ("timed out", "timeout", "killed", "sigkill", "cannot allocate memory", "oom", "137")):
        return (
            "⚡ <b>Processing Timeout / Memory Limit</b>\n"
            "FFmpeg exceeded the time or 512 MB RAM limit.\n"
            "💡 <i>Try a shorter clip (&lt;15s) or trim it first with <code>/t 0:00 0:10</code>.</i>"
        )

    # 7. Sticker pack errors
    if "stickerset_invalid" in lower or "sticker set is invalid" in lower:
        return (
            "🏷️ <b>Sticker Pack Not Found</b>\n"
            "Telegram reported <code>STICKERSET_INVALID</code>. The pack may have been deleted.\n"
            "💡 <i>Create a new pack with <code>/cp My Pack</code> or switch packs with <code>/sw</code>.</i>"
        )

    if "stickers_too_much" in lower or "too many stickers" in lower:
        return (
            "📦 <b>Sticker Pack Full!</b>\n"
            "This pack has reached Telegram's maximum sticker limit (120 static / 50 video).\n"
            "💡 <i>Create a new pack using <code>/cp New Pack Name</code>.</i>"
        )

    if "sticker_video_nowebm" in lower or "video_long" in lower or "file is too big" in lower or "sticker_video_dimensions" in lower:
        return (
            "🎞️ <b>Sticker Spec Error</b>\n"
            "Video stickers must be VP9 <code>.webm</code>, 512px on longest side, ≤3 seconds, and ≤256 KB.\n"
            "💡 <i>Try trimming to 2–3 seconds with <code>/t 0:00 0:03</code>.</i>"
        )

    if any(k in lower for k in ("peer_id_invalid", "bot was blocked by the user", "user_is_blocked", "user not found")):
        return (
            "💬 <b>PM Required First</b>\n"
            "Telegram requires you to start a private chat with this bot before creating or modifying sticker packs.\n"
            "💡 <i>Open the bot in DM and send <code>/start</code>, then try again.</i>"
        )

    # Fallback generic error
    prefix = f"<b>{h(context)} Failed</b>\n" if context else "<b>Error</b>\n"
    snippet = raw[:350] + ("..." if len(raw) > 350 else "")
    return f"{prefix}<code>{h(snippet)}</code>"


def build_oversize_message(file_size: int, max_bytes: int, direct_url: str | None = None) -> str:
    size_str = format_bytes(file_size)
    limit_str = format_bytes(max_bytes)
    msg = (
        f"📦 <b>File Exceeds Telegram Limit</b>\n"
        f"Downloaded size: <b>{size_str}</b> (Telegram Bot API limit: <b>{limit_str}</b>).\n\n"
        f"💡 <i>Try trimming the video, downloading audio only (<code>/mp3</code>), or grabbing a 480p stream.</i>"
    )
    if direct_url:
        msg += f'\n🔗 <a href="{h(direct_url)}">Direct Download URL</a>'
    return msg
