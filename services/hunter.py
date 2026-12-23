import asyncio
import hashlib
import json
import logging
import random
import uuid
from pathlib import Path
from typing import Any

import aiohttp
from aiogram import Bot
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from config import Config
from database.db import Database
from utils.helpers import cleanup_dir, h

logger = logging.getLogger(__name__)

HUNTER_CATEGORIES: dict[str, dict[str, Any]] = {
    "desi": {
        "label": "Desi / Indian Memes",
        "subreddits": ["IndianDankMemes", "desimemes", "SaimanSays"],
        "giphy": ["indian meme", "bollywood reaction", "desi meme"],
    },
    "anime": {
        "label": "Anime Reactions",
        "subreddits": ["animememes", "anime_irl", "goodanimemes"],
        "giphy": ["anime reaction", "anime shocked", "anime laugh"],
    },
    "savage": {
        "label": "Sarcastic / Savage",
        "subreddits": ["dankmemes", "me_irl", "memes"],
        "giphy": ["sarcastic", "savage", "eye roll", "mic drop"],
    },
    "wholesome": {
        "label": "Wholesome / Cute",
        "subreddits": ["aww", "wholesomememes", "MadeMeSmile"],
        "giphy": ["cute cat", "wholesome", "happy dance"],
    },
    "gaming": {
        "label": "Gaming / Clutch",
        "subreddits": ["gaming", "LivestreamFail", "memes"],
        "giphy": ["gaming", "clutch", "gg", "rage quit"],
    },
}

CATEGORY_KEYS = list(HUNTER_CATEGORIES.keys())


class StickerHunter:
    """Lightweight independent asyncio background worker for hunting quality reaction GIFs."""

    def __init__(self, bot: Bot, config: Config, db: Database) -> None:
        self.bot = bot
        self.config = config
        self.db = db
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._cat_index = 0
        self._backoff_seconds = 0
        self._wake_event = asyncio.Event()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._running = True
            self._task = asyncio.create_task(self._loop(), name="sticker-hunter")
            logger.info("StickerHunter background worker started.")

    async def stop(self) -> None:
        self._running = False
        self._wake_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("StickerHunter stopped.")

    def trigger_now(self) -> None:
        self._wake_event.set()

    async def _loop(self) -> None:
        # Brief initial delay so startup finishes cleanly
        await asyncio.sleep(15)
        while self._running:
            try:
                enabled = (await self.db.get_setting("hunter_enabled", "true")) == "true"
                interval = int(await self.db.get_setting("hunter_interval", str(self.config.hunter_interval_seconds)) or 1800)

                if enabled:
                    await self.run_once(max_send=2)
                    self._backoff_seconds = 0

                wait_time = max(60, interval) + self._backoff_seconds
                self._wake_event.clear()
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=wait_time)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("StickerHunter loop error (applying backoff): %s", exc)
                self._backoff_seconds = min(3600, max(60, (self._backoff_seconds or 60) * 2))
                await asyncio.sleep(min(300, self._backoff_seconds))

    async def _probe_media(self, file_path: Path) -> tuple[float, int] | None:
        """Return (duration_sec, width_px) using ffprobe, or None on failure."""
        cmd = [
            "ffprobe",
            "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,duration:format=duration",
            "-of", "json",
            str(file_path),
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
            if proc.returncode != 0:
                return None
            data = json.loads(out_b.decode("utf-8", errors="replace"))
            streams = data.get("streams") or []
            fmt = data.get("format") or {}
            width = int(streams[0].get("width", 0)) if streams else 0
            dur_raw = (streams[0].get("duration") if streams else None) or fmt.get("duration")
            duration = float(dur_raw) if dur_raw else 0.0
            return duration, width
        except Exception:
            return None

    async def _fetch_giphy(
        self,
        session: aiohttp.ClientSession,
        cat_key: str,
        endpoint: str = "gifs",
        keyword: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.config.giphy_api_key:
            return []
        query = keyword.strip() if keyword else random.choice(HUNTER_CATEGORIES[cat_key]["giphy"])
        source_tag = "giphy_sticker" if endpoint == "stickers" else "giphy_gif"
        source_label = "Giphy Sticker" if endpoint == "stickers" else "Giphy GIF"
        params = {
            "api_key": self.config.giphy_api_key,
            "q": query,
            "limit": "20",
            "rating": "pg-13",
            "lang": "en",
        }
        try:
            async with session.get(f"https://api.giphy.com/v1/{endpoint}/search", params=params) as resp:
                if resp.status == 429:
                    logger.warning("GIPHY %s rate limited (429); backing off.", endpoint)
                    self._backoff_seconds = min(3600, max(300, (self._backoff_seconds or 300) * 2))
                    return []
                if resp.status != 200:
                    return []
                data = await resp.json()
                items: list[dict[str, Any]] = []
                for g in data.get("data", []):
                    orig = (g.get("images") or {}).get("original") or {}
                    media_url = orig.get("mp4") or orig.get("url")
                    width = int(orig.get("width") or 0)
                    if not media_url or width < 320:
                        continue
                    items.append({
                        "source": source_tag,
                        "source_label": source_label,
                        "source_id": str(g.get("id")),
                        "title": g.get("title") or query,
                        "media_url": media_url,
                        "category": keyword or cat_key,
                    })
                return items
        except Exception as exc:
            logger.warning("GIPHY %s fetch error: %s", endpoint, exc)
            return []

    async def _fetch_reddit(
        self,
        session: aiohttp.ClientSession,
        cat_key: str,
        min_upvotes: int,
    ) -> list[dict[str, Any]]:
        sub = random.choice(HUNTER_CATEGORIES[cat_key]["subreddits"])
        url = f"https://www.reddit.com/r/{sub}/hot.json?limit=25"
        headers = {"User-Agent": "PersonalMediaAssistant/1.0 (TelegramBot; +https://render.com)"}
        try:
            async with session.get(url, headers=headers) as resp:
                if resp.status == 429:
                    logger.warning("Reddit rate limited (429) on r/%s", sub)
                    self._backoff_seconds = min(3600, max(300, (self._backoff_seconds or 300) * 2))
                    return []
                if resp.status != 200:
                    return []
                data = await resp.json()
                items: list[dict[str, Any]] = []
                for child in (data.get("data") or {}).get("children", []):
                    post = child.get("data") or {}
                    if post.get("score", 0) < min_upvotes or post.get("stickied"):
                        continue
                    media_url = None
                    rv = (post.get("media") or {}).get("reddit_video") or (post.get("preview") or {}).get("reddit_video_preview")
                    if rv and rv.get("fallback_url"):
                        dur = float(rv.get("duration") or 0)
                        w = int(rv.get("width") or 0)
                        if not (1.0 <= dur <= 10.0) or (w and w < 320):
                            continue
                        media_url = rv["fallback_url"]
                    elif str(post.get("url", "")).lower().endswith((".gif", ".mp4")):
                        media_url = post["url"]

                    if not media_url:
                        continue
                    items.append({
                        "source": "reddit",
                        "source_label": "Reddit",
                        "source_id": str(post.get("id")),
                        "title": post.get("title") or f"r/{sub}",
                        "media_url": media_url,
                        "category": cat_key,
                    })
                return items
        except Exception as exc:
            logger.warning("Reddit fetch error on r/%s: %s", sub, exc)
            return []

    async def run_once(
        self,
        max_send: int = 2,
        target_chat_id: int | None = None,
        keyword: str | None = None,
    ) -> int:
        """Run one hunt cycle and return number of items sent to target_chat_id (or PRIVATE_GC_ID)."""
        dest_chat_id = target_chat_id if target_chat_id is not None else self.config.private_gc_id
        selected_cat = await self.db.get_setting("hunter_category", "all")
        if selected_cat and selected_cat in HUNTER_CATEGORIES:
            cat_key = selected_cat
        else:
            cat_key = CATEGORY_KEYS[self._cat_index % len(CATEGORY_KEYS)]
            self._cat_index += 1

        min_upvotes = int(await self.db.get_setting("hunter_min_upvotes", "500") or 500)
        sent_count = 0

        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            candidates = await self._fetch_giphy(session, cat_key, endpoint="gifs", keyword=keyword)
            candidates.extend(await self._fetch_giphy(session, cat_key, endpoint="stickers", keyword=keyword))
            if not keyword:
                candidates.extend(await self._fetch_reddit(session, cat_key, min_upvotes))
                random.shuffle(candidates)

            for item in candidates:
                if sent_count >= max_send:
                    break
                url_hash = hashlib.sha256(item["media_url"].encode("utf-8")).hexdigest()
                if await self.db.is_hunter_duplicate(item["source"], item["source_id"], url_hash):
                    continue

                job_dir = self.config.temp_dir / f"hunt_{uuid.uuid4().hex[:8]}"
                job_dir.mkdir(parents=True, exist_ok=True)
                try:
                    ext = ".gif" if ".gif" in item["media_url"].lower() else ".mp4"
                    local_file = job_dir / f"hunted{ext}"
                    async with session.get(item["media_url"]) as media_resp:
                        if media_resp.status != 200:
                            continue
                        content = await media_resp.read()
                        if len(content) > 12 * 1024 * 1024:
                            continue
                        local_file.write_bytes(content)

                    probe = await self._probe_media(local_file)
                    if probe:
                        duration, width = probe
                        if width < 320 or (duration > 0 and not (1.0 <= duration <= 10.0)):
                            continue

                    item_id = await self.db.record_hunter_item(
                        source=item["source"],
                        source_id=item["source_id"],
                        url_hash=url_hash,
                        category=item["category"],
                        status="sent",
                        title=item["title"][:200],
                        media_url=item["media_url"],
                    )
                    if item_id is None:
                        continue

                    kb = InlineKeyboardMarkup(
                        inline_keyboard=[
                            [
                                InlineKeyboardButton(text="✅ Add to Pack", callback_data=f"hunt:add:{item_id}"),
                                InlineKeyboardButton(text="🗑️ Discard", callback_data=f"hunt:discard:{item_id}"),
                            ],
                            [
                                InlineKeyboardButton(text="🔄 Convert to Both", callback_data=f"hunt:both:{item_id}"),
                            ],
                        ]
                    )
                    cat_label = f"Search: {keyword}" if keyword else HUNTER_CATEGORIES[cat_key]["label"]
                    source_label = item.get("source_label", item["source"])
                    caption = (
                        f"🎯 <b>Hunted [{h(cat_label)}]</b>\n"
                        f"📌 {h(item['title'][:120])}\n"
                        f"🌐 Source: <code>{h(source_label)}</code>"
                    )
                    await self.bot.send_animation(
                        chat_id=dest_chat_id,
                        animation=FSInputFile(local_file),
                        caption=caption,
                        reply_markup=kb,
                    )
                    await self.db.increment_stat("hunter_sent")
                    sent_count += 1
                except Exception as exc:
                    logger.warning("Failed processing hunted item: %s", exc)
                finally:
                    cleanup_dir(job_dir)

        return sent_count
