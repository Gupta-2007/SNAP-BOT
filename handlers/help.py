from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

router = Router(name="help")

HELP_TABS: dict[str, str] = {
    "dl": (
        "📥 <b>Downloader Commands</b>\n\n"
        "• <i>Plain URL</i> — Auto-queue &amp; download (IG, YT, X, Reddit, FB, Pinterest)\n"
        "• <code>/dl</code> | <code>/download &lt;url&gt;</code> — Download video (≤720p, &lt;50 MB)\n"
        "• <code>/mp3</code> | <code>/audio &lt;url&gt;</code> — Extract MP3 audio\n\n"
        "<blockquote><b>Examples:</b>\n"
        "• Paste <code>https://instagram.com/reel/...</code>\n"
        "• <code>/mp3 https://youtu.be/...</code></blockquote>"
    ),
    "studio": (
        "🎬 <b>Sticker &amp; GIF Studio</b>\n\n"
        "Reply to any video, GIF, image, or sticker:\n"
        "• <code>/s</code> | <code>/makesticker</code> — Convert to Sticker (.webp / .webm)\n"
        "• <code>/g</code> | <code>/makegif</code> — Convert to looping GIF (.mp4)\n"
        "• <code>/sg</code> | <code>/both</code> — Create both Sticker &amp; GIF\n"
        "• <code>/ts &lt;text&gt;</code> — Render Text to Sticker\n"
        "• <code>/tg &lt;text&gt;</code> — Render Text to GIF\n"
        "• <code>/t 0:02 0:05</code> — Trim | <code>/c 1:1</code> — Crop | <code>/r 512</code> — Resize\n\n"
        "<blockquote><b>Examples:</b>\n"
        "• Reply to a clip with <code>/s</code> or <code>/g</code>\n"
        "• <code>/ts Bhai kya kar raha hai</code>\n"
        "• <code>/tg LMAO DEAD</code></blockquote>"
    ),
    "packs": (
        "📦 <b>Sticker Pack Manager (Mixed Static + Video!)</b>\n\n"
        "• <code>/add [emoji]</code> — Add sticker/media to active pack (auto-creates pack if none!)\n"
        "• <code>/cp &lt;title&gt;</code> — Create &amp; activate a new pack\n"
        "• <code>/del</code> — Delete sticker (reply to sticker)\n"
        "• <code>/sw [num|name]</code> — Switch active pack\n"
        "• <code>/mp</code> — List all packs with links\n"
        "• <code>/em &lt;emoji&gt;</code> — Change sticker or default emoji\n"
        "• <code>/pi [name]</code> — View pack details &amp; limits\n\n"
        "<blockquote><b>Examples:</b>\n"
        "• Reply to a photo/video with <code>/add 😂</code>\n"
        "• Reply to a sticker with <code>/cp Desi Memes</code></blockquote>"
    ),
    "hunter": (
        "🎯 <b>Auto Sticker &amp; GIF Hunter</b>\n\n"
        "• <code>/find &lt;keyword&gt;</code> — Hunt top 3 Giphy GIFs/Stickers here\n"
        "• <code>/hn [keyword]</code> — Hunt immediately in this chat\n"
        "• <code>/h</code> | <code>/hunt</code> — Hunter status\n"
        "• <code>/ph</code> | <code>/rh</code> — Pause / Resume background hunter\n"
        "• <code>/cat [key]</code> — List or set category\n"
        "• <code>/hs</code> | <code>/stats</code> — View bot &amp; hunter statistics\n\n"
        "<blockquote><b>Examples:</b>\n"
        "• <code>/find hera pheri</code>\n"
        "• <code>/hn gojo</code></blockquote>"
    ),
    "system": (
        "🖥️ <b>System &amp; Queue</b>\n\n"
        "• <code>/st</code> | <code>/status</code> — Uptime, RAM, worker &amp; pack status\n"
        "• <code>/q</code> | <code>/queue</code> — View active &amp; pending jobs\n"
        "• <code>/x</code> | <code>/cancel</code> — Kill active job &amp; clear queue\n"
        "• <code>/set</code> | <code>/settings</code> — View &amp; toggle settings\n"
        "• <code>/help</code> — Show this menu\n\n"
        "<blockquote><b>Examples:</b>\n"
        "• <code>/st</code> — Check 512 MB RAM usage\n"
        "• <code>/x</code> — Stop a stuck download</blockquote>"
    ),
}


def _help_keyboard(active: str) -> InlineKeyboardMarkup:
    tabs = [
        ("📥 DL", "dl"),
        ("🎬 Studio", "studio"),
        ("📦 Packs", "packs"),
        ("🎯 Hunter", "hunter"),
        ("🖥️ System", "system"),
    ]
    row1 = [
        InlineKeyboardButton(
            text=f"• {label} •" if key == active else label,
            callback_data=f"help:{key}",
        )
        for label, key in tabs[:3]
    ]
    row2 = [
        InlineKeyboardButton(
            text=f"• {label} •" if key == active else label,
            callback_data=f"help:{key}",
        )
        for label, key in tabs[3:]
    ]
    return InlineKeyboardMarkup(inline_keyboard=[row1, row2])


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.reply(HELP_TABS["dl"], reply_markup=_help_keyboard("dl"))


@router.callback_query(F.data.startswith("help:"))
async def cb_help_tab(callback: CallbackQuery) -> None:
    tab = (callback.data or "").split(":", 1)[1]
    if tab not in HELP_TABS:
        await callback.answer()
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(HELP_TABS[tab], reply_markup=_help_keyboard(tab))
        except Exception:
            pass
