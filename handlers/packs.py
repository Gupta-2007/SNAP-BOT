import logging
import uuid
from pathlib import Path

from aiogram import Bot, Router
from aiogram.filters import Command
from aiogram.types import Message

from config import Config
from database.db import Database
from handlers.studio import _download_tg_media, _extract_media_target
from services.error_translator import translate_error
from services.ffmpeg_studio import FFmpegStudio
from services.pack_manager import PackManager
from services.queue_manager import QueueManager
from utils.helpers import cleanup_dir, h

logger = logging.getLogger(__name__)
router = Router(name="packs")


async def _prepare_sticker_file(
    bot: Bot,
    studio: FFmpegStudio,
    file_id: str,
    kind: str,
    job_dir: Path,
) -> tuple[Path, bool]:
    """Download media and convert to Telegram sticker format if not already a sticker."""
    ext_map = {
        "video": ".mp4",
        "gif": ".mp4",
        "image": ".png",
        "video_sticker": ".webm",
        "static_sticker": ".webp",
    }
    src = await _download_tg_media(bot, file_id, job_dir / f"src{ext_map[kind]}")
    # Always run media through FFmpeg to guarantee Telegram dimension & size compliance
    if kind in ("image", "static_sticker"):
        out = await studio.image_to_static_sticker(src, job_dir / "sticker.webp")
        return out, False
    out = await studio.video_to_video_sticker(src, job_dir / "sticker.webm")
    return out, True


@router.message(Command("cp", "createpack"))
async def cmd_create_pack(
    message: Message,
    bot: Bot,
    config: Config,
    db: Database,
    queue_manager: QueueManager,
    studio: FFmpegStudio,
    pack_manager: PackManager,
) -> None:
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        await message.reply("ℹ️ Reply to a sticker, image, GIF, or video with:\n<code>/cp My Pack Title</code>")
        return

    title = args[1].strip()
    _, file_id, kind = _extract_media_target(message)
    if not file_id or not kind or kind == "tgs_sticker":
        await message.reply("⚠️ Please reply to a static sticker, video sticker, image, GIF, or video to seed the pack.")
        return

    emoji = (await db.get_setting("default_emoji", "😎")) or "😎"
    status_msg = await message.reply(f"⏳ <b>Creating pack:</b> {h(title)}...")

    async def _job() -> None:
        job_dir = config.temp_dir / f"pack_{uuid.uuid4().hex[:8]}"
        job_dir.mkdir(parents=True, exist_ok=True)
        try:
            sticker_path, is_video = await _prepare_sticker_file(bot, studio, file_id, kind, job_dir)
            raw_short = f"{title}_{uuid.uuid4().hex[:4]}"
            pack = await pack_manager.create_pack(
                title=title,
                raw_short_name=raw_short,
                sticker_path=sticker_path,
                emoji=emoji,
                is_video=is_video,
            )
            link = f"https://t.me/addstickers/{pack['short_name']}"
            await status_msg.edit_text(
                f"✅ <b>Sticker Pack Created &amp; Activated!</b>\n"
                f"🏷️ Title: <b>{h(pack['title'])}</b>\n"
                f"📦 Type: <code>{pack['pack_type']}</code>\n"
                f"🔗 <a href=\"{link}\">{pack['short_name']}</a>"
            )
        except Exception as exc:
            await status_msg.edit_text(translate_error(exc, context="Create Pack"))
        finally:
            cleanup_dir(job_dir)

    queue_manager.enqueue(label=f"CreatePack: {title[:25]}", coro_factory=_job)


@router.message(Command("add", "addtopack"))
async def cmd_add_to_pack(
    message: Message,
    bot: Bot,
    config: Config,
    db: Database,
    queue_manager: QueueManager,
    studio: FFmpegStudio,
    pack_manager: PackManager,
) -> None:
    _, file_id, kind = _extract_media_target(message)
    if not file_id or not kind or kind == "tgs_sticker":
        await message.reply("ℹ️ Reply to a sticker, image, GIF, or video with <code>/add [emoji]</code>.")
        return

    parts = (message.text or "").split(maxsplit=1)
    emoji = parts[1].strip() if len(parts) > 1 and parts[1].strip() else ((await db.get_setting("default_emoji", "😎")) or "😎")
    owner_name = message.from_user.first_name if message.from_user else "Personal"
    status_msg = await message.reply("⏳ <b>Adding sticker to pack...</b>")

    async def _job() -> None:
        job_dir = config.temp_dir / f"add_{uuid.uuid4().hex[:8]}"
        job_dir.mkdir(parents=True, exist_ok=True)
        try:
            sticker_path, is_video = await _prepare_sticker_file(bot, studio, file_id, kind, job_dir)
            pack = await pack_manager.add_sticker(
                sticker_path=sticker_path,
                emoji=emoji,
                is_video=is_video,
                owner_first_name=owner_name,
            )
            link = f"https://t.me/addstickers/{pack['short_name']}"
            header = "🆕 <b>Auto-Created Pack &amp; Added!</b>" if pack.get("auto_created") else "✅ <b>Added to Pack!</b>"
            await status_msg.edit_text(
                f"{header}\n"
                f"🏷️ <a href=\"{link}\">{h(pack['title'])}</a> (<code>{pack['sticker_count']}</code> stickers)"
            )
        except Exception as exc:
            await status_msg.edit_text(translate_error(exc, context="Add Sticker"))
        finally:
            cleanup_dir(job_dir)

    queue_manager.enqueue(label="AddToPack", coro_factory=_job)


@router.message(Command("del", "delfrompack"))
async def cmd_del_from_pack(message: Message, pack_manager: PackManager) -> None:
    if not message.reply_to_message or not message.reply_to_message.sticker:
        await message.reply("ℹ️ Reply to a sticker from one of your packs with <code>/del</code>.")
        return
    try:
        await pack_manager.delete_sticker(message.reply_to_message.sticker.file_id)
        await message.reply("🗑️ <b>Sticker deleted from pack.</b>")
    except Exception as exc:
        await message.reply(translate_error(exc, context="Delete Sticker"))


@router.message(Command("sw", "changepack"))
async def cmd_switch_pack(message: Message, db: Database) -> None:
    args = (message.text or "").split(maxsplit=1)
    packs = await db.list_packs()
    if not packs:
        await message.reply("📦 You have no packs yet. Create one with <code>/cp My Pack</code>.")
        return

    if len(args) < 2:
        lines = ["🔄 <b>Switch Pack</b> — use <code>/sw &lt;number or short_name&gt;</code>:\n"]
        for i, p in enumerate(packs, 1):
            mark = "✅" if p["is_active"] else "▫️"
            lines.append(f"{mark} <b>{i}.</b> {h(p['title'])} (<code>{p['short_name']}</code>)")
        await message.reply("\n".join(lines))
        return

    query = args[1].strip()
    target_short: str | None = None
    if query.isdigit():
        idx = int(query) - 1
        if 0 <= idx < len(packs):
            target_short = packs[idx]["short_name"]
    else:
        for p in packs:
            if p["short_name"].lower() == query.lower() or p["title"].lower() == query.lower():
                target_short = p["short_name"]
                break

    if not target_short:
        await message.reply("❌ Pack not found. Use <code>/mp</code> to view your packs.")
        return

    pack = await db.set_active_pack(target_short)
    if pack:
        await message.reply(
            f"✅ <b>Active Pack Switched:</b> {h(pack['title'])} (<code>{pack['pack_type']}</code>)"
        )


@router.message(Command("mp", "mypacks"))
async def cmd_my_packs(message: Message, db: Database) -> None:
    packs = await db.list_packs()
    if not packs:
        await message.reply("📦 No sticker packs saved yet. Reply to a sticker/media with <code>/cp Pack Name</code>.")
        return

    lines = ["📦 <b>Your Sticker Packs</b>\n"]
    for i, p in enumerate(packs, 1):
        badge = "✅ <b>[ACTIVE]</b> " if p["is_active"] else ""
        link = f"https://t.me/addstickers/{p['short_name']}"
        lines.append(
            f"{i}. {badge}<a href=\"{link}\">{h(p['title'])}</a> "
            f"(<code>{p['pack_type']}</code>, {p['sticker_count']} stickers)"
        )
    await message.reply("\n".join(lines), disable_web_page_preview=True)


@router.message(Command("em", "emoji"))
async def cmd_emoji(message: Message, db: Database, pack_manager: PackManager) -> None:
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        cur = await db.get_setting("default_emoji", "😎")
        await message.reply(f"😎 Current default emoji: {cur}\nUsage: <code>/em 🔥</code> (or reply to a sticker to update it).")
        return

    emoji = args[1].strip().split()[0]
    if message.reply_to_message and message.reply_to_message.sticker:
        try:
            await pack_manager.change_emoji(message.reply_to_message.sticker.file_id, emoji)
            await message.reply(f"✅ Updated sticker emoji to {emoji}")
        except Exception as exc:
            await message.reply(translate_error(exc, context="Change Emoji"))
    else:
        await db.set_setting("default_emoji", emoji)
        await message.reply(f"✅ Default pack emoji set to {emoji}")


@router.message(Command("pi", "packinfo"))
async def cmd_pack_info(message: Message, pack_manager: PackManager) -> None:
    args = (message.text or "").split(maxsplit=1)
    short_name = args[1].strip() if len(args) > 1 else None
    try:
        info = await pack_manager.get_pack_info(short_name)
        link = f"https://t.me/addstickers/{info['short_name']}"
        await message.reply(
            f"🏷️ <b>{h(info['title'])}</b>\n"
            f"• Status: {'✅ Active' if info['is_active'] else 'Inactive'}\n"
            f"• Type: <code>{info['type']}</code>\n"
            f"• Stickers: <code>{info['count']} / {info['limit']}</code>\n"
            f"• Link: <a href=\"{link}\">{info['short_name']}</a>",
            disable_web_page_preview=True,
        )
    except Exception as exc:
        await message.reply(translate_error(exc, context="Pack Info"))
