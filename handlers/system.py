import logging
import os
import time

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import Config
from database.db import Database
from services.queue_manager import QueueManager
from utils.helpers import h

logger = logging.getLogger(__name__)
router = Router(name="system")

START_TIME = time.monotonic()


def _get_ram_mb() -> str:
    status_path = "/proc/self/status"
    if os.path.exists(status_path):
        try:
            with open(status_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        return f"{kb / 1024:.1f} MB / 512 MB"
        except Exception:
            pass
    return "N/A (non-Linux)"


def _format_uptime() -> str:
    secs = int(time.monotonic() - START_TIME)
    days, rem = divmod(secs, 86400)
    hrs, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hrs}h {mins}m"
    if hrs:
        return f"{hrs}h {mins}m {secs}s"
    return f"{mins}m {secs}s"


def _settings_keyboard(settings: dict[str, str]) -> InlineKeyboardMarkup:
    hunter_on = settings.get("hunter_enabled", "true") == "true"
    upvotes = settings.get("hunter_min_upvotes", "500")
    interval = int(settings.get("hunter_interval", "1800")) // 60
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🎯 Hunter: {'ON' if hunter_on else 'OFF'}",
                    callback_data="set:toggle_hunter",
                ),
                InlineKeyboardButton(
                    text=f"⬆️ Min Upvotes: {upvotes}",
                    callback_data="set:cycle_upvotes",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"⏱️ Interval: {interval}m",
                    callback_data="set:cycle_interval",
                ),
            ],
        ]
    )


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.reply(
        "🤖 <b>Personal Media Assistant</b>\n"
        "• Paste any video/post URL to download to your private archive.\n"
        "• Reply to media with <code>/s</code>, <code>/g</code>, or <code>/sg</code> for Sticker &amp; GIF Studio.\n"
        "• Use <code>/help</code> to explore all commands."
    )


@router.message(Command("st", "status"))
async def cmd_status(
    message: Message,
    config: Config,
    db: Database,
    queue_manager: QueueManager,
) -> None:
    snap = queue_manager.get_snapshot()
    active_pack = await db.get_active_pack()
    hunter_on = (await db.get_setting("hunter_enabled", "true")) == "true"
    cookies_ok = bool(config.cookies_path and config.cookies_path.exists())

    pack_str = h(active_pack["title"]) if active_pack else "None"
    active_job = h(snap["active"]) if snap["active"] else "Idle"

    await message.reply(
        "🖥️ <b>System Status</b>\n"
        f"• Uptime: <code>{_format_uptime()}</code>\n"
        f"• RAM: <code>{_get_ram_mb()}</code>\n"
        f"• Worker: <code>{active_job}</code>\n"
        f"• Pending Queue: <code>{snap['queue_size']}</code>\n"
        f"• Active Pack: <b>{pack_str}</b>\n"
        f"• Auto Hunter: {'🟢 ON' if hunter_on else '⏸️ OFF'}\n"
        f"• Cookies: {'🍪 Loaded' if cookies_ok else '⚪ Not set'}"
    )


@router.message(Command("q", "queue"))
async def cmd_queue(message: Message, queue_manager: QueueManager) -> None:
    snap = queue_manager.get_snapshot()
    if not snap["active"] and not snap["pending"]:
        await message.reply("📭 <b>Queue is empty.</b> Worker is idle.")
        return

    lines = ["📋 <b>Job Queue (Concurrency = 1)</b>\n"]
    if snap["active"]:
        lines.append(f"▶️ <b>Running:</b> <code>{h(snap['active'])}</code> [<code>{snap['active_id']}</code>]")
    for i, item in enumerate(snap["pending"], 1):
        lines.append(f"⏳ <b>#{i}:</b> <code>{h(item['label'])}</code> [<code>{item['id']}</code>]")
    lines.append("\nUse <code>/x</code> or <code>/cancel</code> to abort all.")
    await message.reply("\n".join(lines))


@router.message(Command("x", "cancel"))
async def cmd_cancel(message: Message, queue_manager: QueueManager) -> None:
    had_active, drained = await queue_manager.cancel_all()
    if not had_active and drained == 0:
        await message.reply("ℹ️ Nothing is currently running or queued.")
        return
    await message.reply(
        f"🛑 <b>Cancelled</b>\n"
        f"• Active job killed: <code>{'Yes' if had_active else 'No'}</code>\n"
        f"• Pending jobs cleared: <code>{drained}</code>"
    )


@router.message(Command("set", "settings"))
async def cmd_settings(message: Message, db: Database) -> None:
    args = (message.text or "").split(maxsplit=2)
    if len(args) == 3:
        key, value = args[1].strip(), args[2].strip()
        await db.set_setting(key, value)
        await message.reply(f"✅ Updated <code>{h(key)}</code> = <code>{h(value)}</code>")
        return

    settings = await db.get_all_settings()
    text = (
        "⚙️ <b>Bot Settings</b>\n"
        f"• <code>hunter_enabled</code>: <b>{h(settings.get('hunter_enabled'))}</b>\n"
        f"• <code>hunter_category</code>: <b>{h(settings.get('hunter_category'))}</b>\n"
        f"• <code>hunter_min_upvotes</code>: <b>{h(settings.get('hunter_min_upvotes'))}</b>\n"
        f"• <code>hunter_interval</code>: <b>{h(settings.get('hunter_interval'))}s</b>\n"
        f"• <code>default_emoji</code>: {h(settings.get('default_emoji'))}\n\n"
        "Tap below or use <code>/set &lt;key&gt; &lt;value&gt;</code>:"
    )
    await message.reply(text, reply_markup=_settings_keyboard(settings))


@router.callback_query(F.data.startswith("set:"))
async def cb_settings(callback: CallbackQuery, db: Database) -> None:
    action = (callback.data or "").split(":", 1)[1]
    settings = await db.get_all_settings()

    if action == "toggle_hunter":
        cur = settings.get("hunter_enabled", "true") == "true"
        await db.set_setting("hunter_enabled", "false" if cur else "true")
    elif action == "cycle_upvotes":
        cycle = ["250", "500", "1000", "2500"]
        cur = settings.get("hunter_min_upvotes", "500")
        nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else "500"
        await db.set_setting("hunter_min_upvotes", nxt)
    elif action == "cycle_interval":
        cycle = ["900", "1800", "3600", "7200"]
        cur = settings.get("hunter_interval", "1800")
        nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else "1800"
        await db.set_setting("hunter_interval", nxt)

    updated = await db.get_all_settings()
    await callback.answer("✅ Setting updated")
    if isinstance(callback.message, Message):
        text = (
            "⚙️ <b>Bot Settings</b>\n"
            f"• <code>hunter_enabled</code>: <b>{h(updated.get('hunter_enabled'))}</b>\n"
            f"• <code>hunter_category</code>: <b>{h(updated.get('hunter_category'))}</b>\n"
            f"• <code>hunter_min_upvotes</code>: <b>{h(updated.get('hunter_min_upvotes'))}</b>\n"
            f"• <code>hunter_interval</code>: <b>{h(updated.get('hunter_interval'))}s</b>\n"
            f"• <code>default_emoji</code>: {h(updated.get('default_emoji'))}\n\n"
            "Tap below or use <code>/set &lt;key&gt; &lt;value&gt;</code>:"
        )
        try:
            await callback.message.edit_text(text, reply_markup=_settings_keyboard(updated))
        except Exception:
            pass
