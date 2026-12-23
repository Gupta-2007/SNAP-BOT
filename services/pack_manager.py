import logging
import re
import uuid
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
    """Full Telegram Sticker Set API integration with mixed-format & auto-create support."""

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
        pack["auto_created"] = False
        return pack

    async def add_sticker(
        self,
        sticker_path: Path,
        emoji: str = "😎",
        is_video: bool = False,
        short_name: str | None = None,
        owner_first_name: str = "Personal",
    ) -> dict[str, Any]:
        if short_name:
            pack = await self.db.get_pack(short_name)
        else:
            pack = await self.db.get_active_pack()

        # Auto-create pack if user has no active pack yet
        if not pack:
            safe_name = (owner_first_name or "Personal").strip()[:30]
            title = f"{safe_name}'s Pack"
            raw_short = f"{safe_name}_pack_{uuid.uuid4().hex[:4]}"
            pack = await self.create_pack(
                title=title,
                raw_short_name=raw_short,
                sticker_path=sticker_path,
                emoji=emoji,
                is_video=is_video,
            )
            pack["auto_created"] = True
            return pack

        target_name = pack["short_name"]
        fmt = "video" if is_video else "static"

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
            if pack["pack_type"] != fmt and pack["pack_type"] != "mixed":
                await self.db.update_pack_type(target_name, "mixed")
                pack["pack_type"] = "mixed"
            pack["sticker_count"] = len(sset.stickers)
            pack["auto_created"] = False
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
            raise BotUserError(
                "📦 No active pack found. Save any sticker with <code>[➕ Save to Pack]</code> "
                "or <code>/add</code> to auto-create one!"
            )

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
                "type": pack.get("pack_type", "mixed"),
                "is_active": pack["is_active"],
            }
        except TelegramBadRequest as exc:
            raise BotUserError(translate_error(str(exc), context="Pack Info"))
