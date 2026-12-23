import asyncio
import logging
import uuid
from pathlib import Path

from aiogram import Bot, Router
from aiogram.filters import Command
from aiogram.types import FSInputFile, Message

from config import Config
from database.db import Database
from services.error_translator import BotUserError, translate_error
from services.ffmpeg_studio import FFmpegStudio
from services.queue_manager import QueueManager
from utils.helpers import cleanup_dir, parse_time_to_seconds

logger = logging.getLogger(__name__)
router = Router(name="studio")


def _extract_media_target(message: Message) -> tuple[Message | None, str | None, str | None]:
    """Return (source_message, file_id, media_kind) from message or its reply."""
    candidates = [message, message.reply_to_message]
    for msg in candidates:
        if msg is None:
            continue
        if msg.video:
            return msg, msg.video.file_id, "video"
        if msg.animation:
            return msg, msg.animation.file_id, "gif"
        if msg.photo:
            return msg, msg.photo[-1].file_id, "image"
        if msg.sticker:
            if msg.sticker.is_animated:
                return msg, msg.sticker.file_id, "tgs_sticker"
            if msg.sticker.is_video:
                return msg, msg.sticker.file_id, "video_sticker"
            return msg, msg.sticker.file_id, "static_sticker"
        if msg.document and msg.document.mime_type:
            mime = msg.document.mime_type.lower()
            if mime.startswith("video/"):
                return msg, msg.document.file_id, "video"
            if mime.startswith("image/"):
                return msg, msg.document.file_id, "image"
    return None, None, None


async def _download_tg_media(bot: Bot, file_id: str, dest: Path) -> Path:
    file_info = await bot.get_file(file_id)
    if not file_info.file_path:
        raise BotUserError("❌ Could not retrieve file path from Telegram.")
    await bot.download_file(file_info.file_path, destination=dest)
    return dest


async def _run_studio_job(
    message: Message,
    action: str,
    bot: Bot,
    config: Config,
    db: Database,
    queue_manager: QueueManager,
    studio: FFmpegStudio,
    start: float | None = None,
    end: float | None = None,
    crop: str | None = None,
    resize: str | None = None,
) -> None:
    _, file_id, kind = _extract_media_target(message)
    if not file_id or not kind:
        await message.reply(
            "🎬 <b>Studio Usage</b>\n"
            "Reply to a video, GIF, image, or sticker with:\n"
            "• <code>/s</code> — Make Sticker\n"
            "• <code>/g</code> — Make GIF\n"
            "• <code>/sg</code> — Make Both\n"
            "• <code>/t 0:02 0:05</code> — Trim\n"
            "• <code>/c 1:1</code> — Crop\n"
            "• <code>/r 512</code> — Resize"
        )
        return

    if kind == "tgs_sticker":
        await message.reply("⚠️ Animated <code>.tgs</code> Lottie stickers cannot be converted by FFmpeg.")
        return

    status_msg = await message.reply(f"⏳ <b>Queued Studio ({action.upper()})...</b>")

    async def _job() -> None:
        job_dir = config.temp_dir / f"studio_{uuid.uuid4().hex[:8]}"
        job_dir.mkdir(parents=True, exist_ok=True)
        try:
            await status_msg.edit_text("⚙️ <b>Processing media...</b>")
            ext_map = {
                "video": ".mp4",
                "gif": ".mp4",
                "image": ".png",
                "video_sticker": ".webm",
                "static_sticker": ".webp",
            }
            src_path = await _download_tg_media(bot, file_id, job_dir / f"input{ext_map[kind]}")

            if action == "sticker":
                if kind == "image" or kind == "static_sticker":
                    out = await studio.image_to_static_sticker(src_path, job_dir / "sticker.webp", crop=crop, resize=resize)
                else:
                    out = await studio.video_to_video_sticker(
                        src_path, job_dir / "sticker.webm", start=start, end=end, crop=crop, resize=resize
                    )
                await bot.send_sticker(chat_id=message.chat.id, sticker=FSInputFile(out))
                await db.increment_stat("stickers_created")
                await status_msg.delete()

            elif action == "gif":
                if kind in ("video_sticker", "static_sticker"):
                    out = await studio.sticker_to_gif(
                        src_path, job_dir / "anim.mp4", is_static=(kind == "static_sticker")
                    )
                elif kind == "image":
                    out = await studio.sticker_to_gif(src_path, job_dir / "anim.mp4", is_static=True)
                else:
                    out = await studio.video_to_gif(
                        src_path, job_dir / "anim.mp4", start=start, end=end, crop=crop, resize=resize
                    )
                await bot.send_animation(chat_id=message.chat.id, animation=FSInputFile(out))
                await db.increment_stat("gifs_created")
                await status_msg.delete()

            elif action == "both":
                if kind in ("image", "static_sticker"):
                    s_out = await studio.image_to_static_sticker(src_path, job_dir / "sticker.webp", crop=crop, resize=resize)
                    g_out = await studio.sticker_to_gif(src_path, job_dir / "anim.mp4", is_static=True)
                else:
                    s_out = await studio.video_to_video_sticker(
                        src_path, job_dir / "sticker.webm", start=start, end=end, crop=crop, resize=resize
                    )
                    g_out = await studio.video_to_gif(
                        src_path, job_dir / "anim.mp4", start=start, end=end, crop=crop, resize=resize
                    )
                await bot.send_sticker(chat_id=message.chat.id, sticker=FSInputFile(s_out))
                await bot.send_animation(chat_id=message.chat.id, animation=FSInputFile(g_out))
                await db.increment_stat("stickers_created")
                await db.increment_stat("gifs_created")
                await status_msg.delete()

            elif action == "transform":
                if kind in ("image", "static_sticker"):
                    out = await studio.image_to_static_sticker(src_path, job_dir / "edited.webp", crop=crop, resize=resize)
                    await bot.send_document(chat_id=message.chat.id, document=FSInputFile(out))
                else:
                    out = await studio.transform_video(
                        src_path, job_dir / "edited.mp4", start=start, end=end, crop=crop, resize=resize
                    )
                    await bot.send_video(
                        chat_id=message.chat.id, video=FSInputFile(out), supports_streaming=True
                    )
                await status_msg.delete()

        except asyncio.CancelledError:
            await status_msg.edit_text("🛑 <b>Studio Job Cancelled</b>")
            raise
        except Exception as exc:
            await status_msg.edit_text(translate_error(exc, context="Studio"))
        finally:
            cleanup_dir(job_dir)

    async def _on_cancel() -> None:
        try:
            await status_msg.edit_text("🛑 <b>Studio Job Cancelled</b>")
        except Exception:
            pass

    queue_manager.enqueue(label=f"Studio: {action}", coro_factory=_job, on_cancel=_on_cancel)


@router.message(Command("s", "makesticker"))
async def cmd_sticker(
    message: Message, bot: Bot, config: Config, db: Database, queue_manager: QueueManager, studio: FFmpegStudio
) -> None:
    await _run_studio_job(message, "sticker", bot, config, db, queue_manager, studio)


@router.message(Command("g", "makegif"))
async def cmd_gif(
    message: Message, bot: Bot, config: Config, db: Database, queue_manager: QueueManager, studio: FFmpegStudio
) -> None:
    await _run_studio_job(message, "gif", bot, config, db, queue_manager, studio)


@router.message(Command("sg", "both"))
async def cmd_both(
    message: Message, bot: Bot, config: Config, db: Database, queue_manager: QueueManager, studio: FFmpegStudio
) -> None:
    await _run_studio_job(message, "both", bot, config, db, queue_manager, studio)


@router.message(Command("t", "trim"))
async def cmd_trim(
    message: Message, bot: Bot, config: Config, db: Database, queue_manager: QueueManager, studio: FFmpegStudio
) -> None:
    parts = (message.text or message.caption or "").split()
    if len(parts) < 3:
        await message.reply("ℹ️ Usage: Reply to media with <code>/t 0:02 0:05</code>")
        return
    start = parse_time_to_seconds(parts[1])
    end = parse_time_to_seconds(parts[2])
    if start is None or end is None or end <= start:
        await message.reply("⚠️ Invalid timestamps. Example: <code>/t 0:02 0:05</code>")
        return
    await _run_studio_job(message, "transform", bot, config, db, queue_manager, studio, start=start, end=end)


@router.message(Command("c", "crop"))
async def cmd_crop(
    message: Message, bot: Bot, config: Config, db: Database, queue_manager: QueueManager, studio: FFmpegStudio
) -> None:
    parts = (message.text or message.caption or "").split(maxsplit=1)
    crop_spec = parts[1].strip() if len(parts) > 1 else "1:1"
    await _run_studio_job(message, "transform", bot, config, db, queue_manager, studio, crop=crop_spec)


@router.message(Command("r", "resize"))
async def cmd_resize(
    message: Message, bot: Bot, config: Config, db: Database, queue_manager: QueueManager, studio: FFmpegStudio
) -> None:
    parts = (message.text or message.caption or "").split(maxsplit=1)
    resize_spec = parts[1].strip() if len(parts) > 1 else "512"
    await _run_studio_job(message, "transform", bot, config, db, queue_manager, studio, resize=resize_spec)
