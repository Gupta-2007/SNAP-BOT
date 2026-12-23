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
        "<i>Completed media is sent to your private archive group.</i>"
    ),
    "studio": (
        "🎬 <b>Sticker &amp; GIF Studio</b>\n\n"
        "Reply to any video, GIF, image, or sticker:\n"
        "• <code>/s</code> | <code>/makesticker</code> — Convert to Sticker (.webp / .webm)\n"
        "• <code>/g</code> | <code>/makegif</code> — Convert to looping GIF (.mp4)\n"
        "• <code>/sg</code> | <code>/both</code> — Create both Sticker &amp; GIF\n"
        "• <code>/t</code> | <code>/trim 0:02 0:05</code> — Trim clip\n"
        "• <code>/c</code> | <code>/crop [1:1|16:9]</code> — Crop media\n"
        "• <code>/r</code> | <code>/resize [512|480x480]</code> — Resize media"
    ),
    "packs": (
        "📦 <b>Sticker Pack Manager</b>\n\n"
        "• <code>/cp</code> | <code>/createpack &lt;title&gt;</code> — Create &amp; activate pack (reply to media/sticker)\n"
        "• <code>/add</code> | <code>/addtopack [emoji]</code> — Add sticker/media to active pack\n"
        "• <code>/del</code> | <code>/delfrompack</code> — Delete sticker (reply to sticker)\n"
        "• <code>/sw</code> | <code>/changepack [num|name]</code> — Switch active pack\n"
        "• <code>/mp</code> | <code>/mypacks</code> — List all packs with links\n"
        "• <code>/em</code> | <code>/emoji &lt;emoji&gt;</code> — Change sticker or default emoji\n"
        "• <code>/pi</code> | <code>/packinfo [name]</code> — View pack details &amp; limits"
    ),
    "hunter": (
        "🎯 <b>Auto Sticker Hunter</b>\n\n"
        "• <code>/h</code> | <code>/hunt</code> — Hunter status\n"
        "• <code>/hn</code> | <code>/huntnow</code> — Run hunt cycle immediately\n"
        "• <code>/ph</code> | <code>/pausehunt</code> — Pause background hunting\n"
        "• <code>/rh</code> | <code>/resumehunt</code> — Resume background hunting\n"
        "• <code>/cat</code> | <code>/category [key]</code> — List/set category\n"
        "• <code>/hs</code> | <code>/stats</code> — View bot &amp; hunter statistics"
    ),
    "system": (
        "🖥️ <b>System &amp; Queue</b>\n\n"
        "• <code>/st</code> | <code>/status</code> — Uptime, RAM, worker &amp; pack status\n"
        "• <code>/q</code> | <code>/queue</code> — View active &amp; pending jobs\n"
        "• <code>/x</code> | <code>/cancel</code> — Kill active job &amp; clear queue\n"
        "• <code>/set</code> | <code>/settings</code> — View &amp; toggle settings\n"
        "• <code>/help</code> — Show this menu"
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
