import logging
import uuid

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, Message

from config import Config
from database.db import Database
from handlers.studio import _download_tg_media
from services.error_translator import translate_error
from services.ffmpeg_studio import FFmpegStudio
from services.hunter import HUNTER_CATEGORIES, StickerHunter
from services.pack_manager import PackManager
from services.queue_manager import QueueManager
from utils.helpers import cleanup_dir, h

logger = logging.getLogger(__name__)
router = Router(name="hunter")


@router.message(Command("h", "hunt"))
async def cmd_hunt_status(message: Message, db: Database) -> None:
    enabled = (await db.get_setting("hunter_enabled", "true")) == "true"
    cat = await db.get_setting("hunter_category", "all")
    upvotes = await db.get_setting("hunter_min_upvotes", "500")
    cat_label = HUNTER_CATEGORIES[cat]["label"] if cat in HUNTER_CATEGORIES else "All (Rotating)"
    await message.reply(
        f"🎯 <b>Auto Sticker Hunter</b>\n"
        f"• State: {'🟢 Running' if enabled else '⏸️ Paused'}\n"
        f"• Category: <b>{h(cat_label)}</b>\n"
        f"• Min Reddit Upvotes: <code>{h(upvotes)}</code>\n\n"
        f"Commands: <code>/hn</code> (hunt now), <code>/ph</code> (pause), <code>/rh</code> (resume), <code>/cat</code> (category)"
    )


@router.message(Command("ph", "pausehunt"))
async def cmd_pause_hunt(message: Message, db: Database) -> None:
    await db.set_setting("hunter_enabled", "false")
    await message.reply("⏸️ <b>Auto Sticker Hunter paused.</b>")


@router.message(Command("rh", "resumehunt"))
async def cmd_resume_hunt(message: Message, db: Database, hunter: StickerHunter) -> None:
    await db.set_setting("hunter_enabled", "true")
    hunter.trigger_now()
    await message.reply("▶️ <b>Auto Sticker Hunter resumed.</b>")


@router.message(Command("cat", "category"))
async def cmd_category(message: Message, db: Database) -> None:
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        cur = await db.get_setting("hunter_category", "all")
        lines = [f"🗂️ <b>Hunter Categories</b> (current: <code>{h(cur)}</code>)\n"]
        lines.append("• <code>all</code> — Rotate all categories")
        for key, info in HUNTER_CATEGORIES.items():
            lines.append(f"• <code>{key}</code> — {h(info['label'])}")
        lines.append("\nUsage: <code>/cat desi</code> or <code>/cat all</code>")
        await message.reply("\n".join(lines))
        return

    choice = args[1].strip().lower()
    if choice != "all" and choice not in HUNTER_CATEGORIES:
        await message.reply("❌ Unknown category. Use <code>/cat</code> to see valid keys.")
        return

    await db.set_setting("hunter_category", choice)
    label = "All (Rotating)" if choice == "all" else HUNTER_CATEGORIES[choice]["label"]
    await message.reply(f"✅ Hunter category set to <b>{h(label)}</b>.")


@router.message(Command("hn", "huntnow", "find"))
async def cmd_hunt_now(message: Message, hunter: StickerHunter) -> None:
    parts = (message.text or "").split(maxsplit=1)
    cmd_name = parts[0].lstrip("/").split("@")[0].lower()
    keyword = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None

    if cmd_name == "find" and not keyword:
        await message.reply("ℹ️ Usage: <code>/find &lt;keyword&gt;</code> (e.g. <code>/find hera pheri</code>)")
        return

    max_send = 3 if keyword else 2
    label = f"<b>{h(keyword)}</b>" if keyword else "fresh memes &amp; reactions"
    status = await message.reply(f"🔍 <b>Hunting for {label}...</b>")
    try:
        count = await hunter.run_once(
            max_send=max_send,
            target_chat_id=message.chat.id,
            keyword=keyword,
        )
        if count > 0:
            await status.edit_text(f"✅ Sent <b>{count}</b> hunted item(s) right here!")
        else:
            await status.edit_text("🤷 No new qualifying items found (filters/duplicates skipped). Try another keyword!")
    except Exception as exc:
        await status.edit_text(translate_error(exc, context="Hunter"))


@router.message(Command("hs", "stats"))
async def cmd_stats(message: Message, db: Database) -> None:
    stats = await db.get_all_stats()
    h_sum = await db.get_hunter_summary()
    await message.reply(
        "📊 <b>Bot &amp; Hunter Statistics</b>\n\n"
        f"⬇️ Downloads: <code>{stats.get('downloads_total', 0)}</code> "
        f"(Failed: <code>{stats.get('downloads_failed', 0)}</code>)\n"
        f"🎵 Audio (MP3): <code>{stats.get('audio_total', 0)}</code>\n"
        f"🏷️ Stickers Created: <code>{stats.get('stickers_created', 0)}</code>\n"
        f"🎞️ GIFs Created: <code>{stats.get('gifs_created', 0)}</code>\n\n"
        f"🎯 <b>Hunter</b>\n"
        f"• Sent: <code>{h_sum.get('sent', 0) + h_sum.get('added', 0) + h_sum.get('discarded', 0)}</code>\n"
        f"• Added to Pack: <code>{h_sum.get('added', 0)}</code>\n"
        f"• Discarded: <code>{h_sum.get('discarded', 0)}</code>"
    )


@router.callback_query(F.data.startswith("hunt:"))
async def cb_hunter_action(
    callback: CallbackQuery,
    bot: Bot,
    config: Config,
    db: Database,
    queue_manager: QueueManager,
    studio: FFmpegStudio,
    pack_manager: PackManager,
) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer("Invalid action.", show_alert=True)
        return

    _, action, item_id_str = parts
    if not item_id_str.isdigit():
        await callback.answer("Invalid item ID.", show_alert=True)
        return

    item_id = int(item_id_str)
    msg = callback.message
    if not isinstance(msg, Message):
        await callback.answer()
        return

    if action == "discard":
        await db.update_hunter_status(item_id, "discarded")
        await db.increment_stat("hunter_discarded")
        await callback.answer("🗑️ Discarded (won't reappear)")
        try:
            await msg.edit_reply_markup(reply_markup=None)
            await msg.reply("🗑️ <i>Marked as discarded.</i>")
        except Exception:
            pass
        return

    file_id = msg.animation.file_id if msg.animation else (msg.video.file_id if msg.video else None)
    if not file_id:
        await callback.answer("No media found on this message.", show_alert=True)
        return

    if action == "add":
        await callback.answer("⏳ Converting & adding to active pack...")

        async def _job_add() -> None:
            job_dir = config.temp_dir / f"hunt_add_{uuid.uuid4().hex[:8]}"
            job_dir.mkdir(parents=True, exist_ok=True)
            try:
                src = await _download_tg_media(bot, file_id, job_dir / "src.mp4")
                sticker_path = await studio.video_to_video_sticker(src, job_dir / "sticker.webm")
                emoji = (await db.get_setting("default_emoji", "😎")) or "😎"
                owner_name = callback.from_user.first_name if callback.from_user else "Personal"
                pack = await pack_manager.add_sticker(
                    sticker_path,
                    emoji=emoji,
                    is_video=True,
                    owner_first_name=owner_name,
                )
                await db.update_hunter_status(item_id, "added")
                await db.increment_stat("hunter_added")
                await db.increment_stat("stickers_created")
                await msg.edit_reply_markup(reply_markup=None)
                await msg.reply(f"✅ Added to <b>{h(pack['title'])}</b> (<code>{pack['sticker_count']}</code>)")
            except Exception as exc:
                await msg.reply(translate_error(exc, context="Hunter Add"))
            finally:
                cleanup_dir(job_dir)

        queue_manager.enqueue(label=f"HunterAdd #{item_id}", coro_factory=_job_add)

    elif action == "both":
        await callback.answer("⏳ Converting to Sticker + GIF...")

        async def _job_both() -> None:
            job_dir = config.temp_dir / f"hunt_both_{uuid.uuid4().hex[:8]}"
            job_dir.mkdir(parents=True, exist_ok=True)
            try:
                src = await _download_tg_media(bot, file_id, job_dir / "src.mp4")
                sticker_path = await studio.video_to_video_sticker(src, job_dir / "sticker.webm")
                gif_path = await studio.video_to_gif(src, job_dir / "anim.mp4")
                await bot.send_sticker(chat_id=config.private_gc_id, sticker=FSInputFile(sticker_path))
                await bot.send_animation(chat_id=config.private_gc_id, animation=FSInputFile(gif_path))
                await db.increment_stat("stickers_created")
                await db.increment_stat("gifs_created")
            except Exception as exc:
                await msg.reply(translate_error(exc, context="Hunter Both"))
            finally:
                cleanup_dir(job_dir)

        queue_manager.enqueue(label=f"HunterBoth #{item_id}", coro_factory=_job_both)
