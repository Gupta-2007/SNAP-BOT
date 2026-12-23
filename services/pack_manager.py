import logging
import re
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InputSticker

from config import Config
from database.db import Database
from services.error_translator import BotUserError, translate_error

logger = logging.getLogger(__name__)


def sanitize_short_name(raw: str, bot_username: str) -> str:
    """Sanitize a sticker pack short name to Telegram's strict rules."""
    suffix = f"_by_{bot_username.lower()}"
    max_prefix = 64 - len(suffix)
    cleaned = re.sub(r"[^a-z0-9_]", "_", raw.lower())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"pack_{cleaned}" if cleaned else "pack"
    cleaned = cleaned[:max_prefix].rstrip("_")
    if not cleaned:
        cleaned = "pack"
    return f"{cleaned}{suffix}"


class PackManager:
    """Full Telegram Sticker Set API integration with PostgreSQL tracking."""

    def __init__(self, bot: Bot, config: Config, db: Database) -> None:
        self.bot = bot
        self.config = config
        self.db = db
        self._bot_username: str | None = None

    async def get_bot_username(self) -> str:
        if not self._bot_username:
            me = await self.bot.get_me()
            self._bot_username = me.username or "bot"
        return self._bot_username

    async def create_pack(
        self,
        title: str,
        raw_short_name: str,
        sticker_path: Path,
        emoji: str = "😎",
        is_video: bool = False,
    ) -> dict[str, Any]:
        bot_username = await self.get_bot_username()
        short_name = sanitize_short_name(raw_short_name, bot_username)
        fmt = "video" if is_video else "static"
        input_sticker = InputSticker(
            sticker=FSInputFile(sticker_path),
            format=fmt,
            emoji_list=[emoji],
        )
        try:
            await self.bot.create_new_sticker_set(
                user_id=self.config.owner_id,
                name=short_name,
                title=title[:64],
                stickers=[input_sticker],
            )
        except TelegramBadRequest as exc:
            raise BotUserError(translate_error(str(exc), context="Create Pack"))

        pack = await self.db.add_pack(
            short_name=short_name,
            title=title[:64],
            pack_type=fmt,
            set_active=True,
        )
        await self.db.update_pack_count(short_name, 1)
        pack["sticker_count"] = 1
        return pack

    async def add_sticker(
        self,
        sticker_path: Path,
        emoji: str = "😎",
        is_video: bool = False,
        short_name: str | None = None,
    ) -> dict[str, Any]:
        if short_name:
            pack = await self.db.get_pack(short_name)
        else:
            pack = await self.db.get_active_pack()

        if not pack:
            raise BotUserError(
                "📦 <b>No Active Sticker Pack</b>\n"
                "Create one first by replying to a sticker/media with:\n"
                "<code>/cp My Pack Name</code>"
            )

        target_name = pack["short_name"]
        fmt = "video" if is_video else "static"

        if pack["pack_type"] != fmt:
            raise BotUserError(
                f"⚠️ <b>Pack Type Mismatch</b>\n"
                f"Active pack <b>{pack['title']}</b> is a <code>{pack['pack_type']}</code> pack, "
                f"but this sticker is <code>{fmt}</code>.\n"
                f"💡 <i>Switch packs with <code>/sw</code> or create a new {fmt} pack with <code>/cp</code>.</i>"
            )

        input_sticker = InputSticker(
            sticker=FSInputFile(sticker_path),
            format=fmt,
            emoji_list=[emoji],
        )
        try:
            await self.bot.add_sticker_to_set(
                user_id=self.config.owner_id,
                name=target_name,
                sticker=input_sticker,
            )
            sset = await self.bot.get_sticker_set(name=target_name)
            await self.db.update_pack_count(target_name, len(sset.stickers))
            pack["sticker_count"] = len(sset.stickers)
            return pack
        except TelegramBadRequest as exc:
            raise BotUserError(translate_error(str(exc), context="Add Sticker"))

    async def delete_sticker(self, sticker_file_id: str) -> None:
        try:
            await self.bot.delete_sticker_from_set(sticker=sticker_file_id)
        except TelegramBadRequest as exc:
            raise BotUserError(translate_error(str(exc), context="Delete Sticker"))

    async def change_emoji(self, sticker_file_id: str, emoji: str) -> None:
        try:
            await self.bot.set_sticker_emoji_list(sticker=sticker_file_id, emoji_list=[emoji])
        except TelegramBadRequest as exc:
            raise BotUserError(translate_error(str(exc), context="Change Emoji"))

    async def get_pack_info(self, short_name: str | None = None) -> dict[str, Any]:
        if short_name:
            pack = await self.db.get_pack(short_name)
        else:
            pack = await self.db.get_active_pack()

        if not pack:
            raise BotUserError("📦 No active pack found. Use <code>/mp</code> to list packs or <code>/cp</code> to create one.")

        try:
            sset = await self.bot.get_sticker_set(name=pack["short_name"])
            count = len(sset.stickers)
            await self.db.update_pack_count(pack["short_name"], count)
            limit = 50 if sset.is_video or sset.is_animated else 120
            return {
                "short_name": sset.name,
                "title": sset.title,
                "count": count,
                "limit": limit,
                "type": "video" if sset.is_video else ("animated" if sset.is_animated else "static"),
                "is_active": pack["is_active"],
            }
        except TelegramBadRequest as exc:
            raise BotUserError(translate_error(str(exc), context="Pack Info"))
