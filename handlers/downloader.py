import asyncio
import logging
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import FSInputFile, InputMediaPhoto, InputMediaVideo, Message

from config import Config
from database.db import Database
from services.downloader import MediaDownloader
from services.error_translator import translate_error
from services.queue_manager import QueueManager
from utils.helpers import cleanup_dir, extract_urls, h

logger = logging.getLogger(__name__)
router = Router(name="downloader")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
AUDIO_EXTS = {".mp3", ".m4a", ".ogg", ".opus", ".wav"}


async def _send_downloaded_files(
    bot: Bot,
    config: Config,
    files: list[Path],
    title: str,
    url: str,
    mode: str,
) -> None:
    caption = f"📥 <b>{h(title[:150])}</b>\n🔗 <a href=\"{h(url)}\">Source</a>"

    if mode == "audio":
        for idx, fpath in enumerate(files):
            await bot.send_audio(
                chat_id=config.private_gc_id,
                audio=FSInputFile(fpath),
                caption=caption if idx == 0 else None,
            )
        return

    # Single file
    if len(files) == 1:
        fpath = files[0]
        ext = fpath.suffix.lower()
        if ext in IMAGE_EXTS:
            await bot.send_photo(chat_id=config.private_gc_id, photo=FSInputFile(fpath), caption=caption)
        elif ext in AUDIO_EXTS:
            await bot.send_audio(chat_id=config.private_gc_id, audio=FSInputFile(fpath), caption=caption)
        else:
            await bot.send_video(
                chat_id=config.private_gc_id,
                video=FSInputFile(fpath),
                caption=caption,
                supports_streaming=True,
            )
        return

    # Multiple files (carousel / gallery): send in batches of up to 10
    media_group: list[InputMediaPhoto | InputMediaVideo] = []
    for idx, fpath in enumerate(files):
        ext = fpath.suffix.lower()
        item_caption = caption if idx == 0 else None
        if ext in IMAGE_EXTS:
            media_group.append(InputMediaPhoto(media=FSInputFile(fpath), caption=item_caption))
        else:
            media_group.append(
                InputMediaVideo(media=FSInputFile(fpath), caption=item_caption, supports_streaming=True)
            )
        if len(media_group) == 10:
            await bot.send_media_group(chat_id=config.private_gc_id, media=media_group)
            media_group.clear()

    if media_group:
        if len(media_group) == 1:
            single = media_group[0]
            if isinstance(single, InputMediaPhoto):
                await bot.send_photo(chat_id=config.private_gc_id, photo=single.media, caption=single.caption)
            else:
                await bot.send_video(
                    chat_id=config.private_gc_id,
                    video=single.media,
                    caption=single.caption,
                    supports_streaming=True,
                )
        else:
            await bot.send_media_group(chat_id=config.private_gc_id, media=media_group)


async def _enqueue_download(
    message: Message,
    url: str,
    mode: str,
    bot: Bot,
    config: Config,
    db: Database,
    queue_manager: QueueManager,
    downloader: MediaDownloader,
) -> None:
    status_msg = await message.reply(f"⏳ <b>Queued ({mode.upper()}):</b> <code>{h(url[:80])}</code>")

    async def _job() -> None:
        job_dir: Path | None = None
        try:
            await status_msg.edit_text(f"⬇️ <b>Downloading ({mode.upper()})...</b>")
            result = await downloader.download(url=url, job_id=status_msg.message_id.__str__(), mode=mode)  # type: ignore[arg-type]
            job_dir = result.job_dir
            await status_msg.edit_text("📤 <b>Uploading to Private Archive...</b>")
            await _send_downloaded_files(bot, config, result.files, result.title, url, mode)
            stat_key = "audio_total" if mode == "audio" else "downloads_total"
            await db.increment_stat(stat_key)
            await status_msg.edit_text(
                f"✅ <b>Sent to Archive</b>\n"
                f"📌 {h(result.title[:100])}\n"
                f"📁 Files: <code>{len(result.files)}</code>"
            )
        except asyncio.CancelledError:
            await status_msg.edit_text("🛑 <b>Download Cancelled</b>")
            raise
        except Exception as exc:
            await db.increment_stat("downloads_failed")
            await status_msg.edit_text(translate_error(exc, context="Download"), disable_web_page_preview=True)
        finally:
            if job_dir is not None:
                cleanup_dir(job_dir)

    async def _on_cancel() -> None:
        try:
            await status_msg.edit_text("🛑 <b>Download Cancelled</b>")
        except Exception:
            pass

    _, pos = queue_manager.enqueue(
        label=f"{mode.upper()}: {url[:40]}",
        coro_factory=_job,
        on_cancel=_on_cancel,
    )
    if pos > 1:
        await status_msg.edit_text(f"⏳ <b>Queued #{pos} ({mode.upper()}):</b> <code>{h(url[:80])}</code>")


@router.message(Command("dl", "download"))
async def cmd_download(
    message: Message,
    bot: Bot,
    config: Config,
    db: Database,
    queue_manager: QueueManager,
    downloader: MediaDownloader,
) -> None:
    urls = extract_urls(message.text)
    if not urls:
        await message.reply("ℹ️ Usage: <code>/dl &lt;url&gt;</code> or just paste any link directly.")
        return
    await _enqueue_download(message, urls[0], "video", bot, config, db, queue_manager, downloader)


@router.message(Command("mp3", "audio"))
async def cmd_audio(
    message: Message,
    bot: Bot,
    config: Config,
    db: Database,
    queue_manager: QueueManager,
    downloader: MediaDownloader,
) -> None:
    urls = extract_urls(message.text)
    if not urls:
        await message.reply("ℹ️ Usage: <code>/mp3 &lt;url&gt;</code>")
        return
    await _enqueue_download(message, urls[0], "audio", bot, config, db, queue_manager, downloader)


@router.message(F.text & ~F.text.startswith("/"))
async def auto_plain_url_download(
    message: Message,
    bot: Bot,
    config: Config,
    db: Database,
    queue_manager: QueueManager,
    downloader: MediaDownloader,
) -> None:
    urls = extract_urls(message.text)
    if not urls:
        return
    await _enqueue_download(message, urls[0], "video", bot, config, db, queue_manager, downloader)
