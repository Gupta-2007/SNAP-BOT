import logging
from typing import Any
import asyncpg

logger = logging.getLogger(__name__)

DEFAULT_SETTINGS = {
    "hunter_enabled": "true",
    "hunter_category": "all",
    "hunter_min_upvotes": "500",
    "hunter_interval": "1800",
    "default_emoji": "😎",
    "auto_convert": "off",
}


class Database:
    """Async PostgreSQL wrapper using asyncpg with lightweight pooling for Render 512MB."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self.pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        if self.pool is not None:
            return
        self.pool = await asyncpg.create_pool(
            dsn=self._dsn,
            min_size=1,
            max_size=5,
            command_timeout=30,
        )
        await self._init_schema()
        logger.info("Connected to PostgreSQL and initialized schema.")

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None
            logger.info("Closed PostgreSQL connection pool.")

    async def _init_schema(self) -> None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS packs (
                    id SERIAL PRIMARY KEY,
                    short_name TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    pack_type TEXT NOT NULL DEFAULT 'static',
                    is_active BOOLEAN NOT NULL DEFAULT FALSE,
                    sticker_count INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS hunter_history (
                    id SERIAL PRIMARY KEY,
                    source TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    url_hash TEXT UNIQUE NOT NULL,
                    category TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'sent',
                    title TEXT,
                    media_url TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (source, source_id)
                );

                CREATE TABLE IF NOT EXISTS stats (
                    key TEXT PRIMARY KEY,
                    count BIGINT NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            for key, value in DEFAULT_SETTINGS.items():
                await conn.execute(
                    """
                    INSERT INTO settings (key, value)
                    VALUES ($1, $2)
                    ON CONFLICT (key) DO NOTHING
                    """,
                    key,
                    value,
                )

    # ── Settings ─────────────────────────────────────────────────────────────

    async def get_setting(self, key: str, default: str | None = None) -> str | None:
        assert self.pool is not None
        row = await self.pool.fetchrow("SELECT value FROM settings WHERE key = $1", key)
        if row is not None:
            return str(row["value"])
        return default if default is not None else DEFAULT_SETTINGS.get(key)

    async def set_setting(self, key: str, value: str) -> None:
        assert self.pool is not None
        await self.pool.execute(
            """
            INSERT INTO settings (key, value, updated_at)
            VALUES ($1, $2, NOW())
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
            """,
            key,
            str(value),
        )

    async def get_all_settings(self) -> dict[str, str]:
        assert self.pool is not None
        rows = await self.pool.fetch("SELECT key, value FROM settings ORDER BY key")
        result = dict(DEFAULT_SETTINGS)
        for row in rows:
            result[row["key"]] = row["value"]
        return result

    # ── Packs ────────────────────────────────────────────────────────────────

    async def add_pack(
        self,
        short_name: str,
        title: str,
        pack_type: str = "static",
        set_active: bool = True,
    ) -> dict[str, Any]:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                if set_active:
                    await conn.execute("UPDATE packs SET is_active = FALSE WHERE is_active = TRUE")
                row = await conn.fetchrow(
                    """
                    INSERT INTO packs (short_name, title, pack_type, is_active)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (short_name) DO UPDATE
                    SET title = EXCLUDED.title,
                        pack_type = EXCLUDED.pack_type,
                        is_active = CASE WHEN $4 THEN TRUE ELSE packs.is_active END
                    RETURNING *
                    """,
                    short_name,
                    title,
                    pack_type,
                    set_active,
                )
                return dict(row)

    async def get_active_pack(self) -> dict[str, Any] | None:
        assert self.pool is not None
        row = await self.pool.fetchrow("SELECT * FROM packs WHERE is_active = TRUE LIMIT 1")
        return dict(row) if row else None

    async def get_pack(self, short_name: str) -> dict[str, Any] | None:
        assert self.pool is not None
        row = await self.pool.fetchrow("SELECT * FROM packs WHERE short_name = $1", short_name)
        return dict(row) if row else None

    async def list_packs(self) -> list[dict[str, Any]]:
        assert self.pool is not None
        rows = await self.pool.fetch("SELECT * FROM packs ORDER BY is_active DESC, created_at DESC")
        return [dict(r) for r in rows]

    async def set_active_pack(self, short_name: str) -> dict[str, Any] | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                target = await conn.fetchrow("SELECT * FROM packs WHERE short_name = $1", short_name)
                if not target:
                    return None
                await conn.execute("UPDATE packs SET is_active = FALSE WHERE is_active = TRUE")
                row = await conn.fetchrow(
                    "UPDATE packs SET is_active = TRUE WHERE short_name = $1 RETURNING *",
                    short_name,
                )
                return dict(row) if row else None

    async def update_pack_count(self, short_name: str, count: int) -> None:
        assert self.pool is not None
        await self.pool.execute(
            "UPDATE packs SET sticker_count = $2 WHERE short_name = $1",
            short_name,
            count,
        )

    async def update_pack_type(self, short_name: str, pack_type: str) -> None:
        assert self.pool is not None
        await self.pool.execute(
            "UPDATE packs SET pack_type = $2 WHERE short_name = $1",
            short_name,
            pack_type,
        )

    async def remove_pack(self, short_name: str) -> None:
        assert self.pool is not None
        await self.pool.execute("DELETE FROM packs WHERE short_name = $1", short_name)

    # ── Hunter History ───────────────────────────────────────────────────────

    async def is_hunter_duplicate(self, source: str, source_id: str, url_hash: str) -> bool:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            """
            SELECT 1 FROM hunter_history
            WHERE (source = $1 AND source_id = $2) OR url_hash = $3
            LIMIT 1
            """,
            source,
            source_id,
            url_hash,
        )
        return row is not None

    async def record_hunter_item(
        self,
        source: str,
        source_id: str,
        url_hash: str,
        category: str,
        status: str = "sent",
        title: str | None = None,
        media_url: str | None = None,
    ) -> int | None:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            """
            INSERT INTO hunter_history (source, source_id, url_hash, category, status, title, media_url)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT (url_hash) DO NOTHING
            RETURNING id
            """,
            source,
            source_id,
            url_hash,
            category,
            status,
            title,
            media_url,
        )
        return int(row["id"]) if row else None

    async def get_hunter_item(self, item_id: int) -> dict[str, Any] | None:
        assert self.pool is not None
        row = await self.pool.fetchrow("SELECT * FROM hunter_history WHERE id = $1", item_id)
        return dict(row) if row else None

    async def update_hunter_status(self, item_id: int, status: str) -> None:
        assert self.pool is not None
        await self.pool.execute(
            "UPDATE hunter_history SET status = $2 WHERE id = $1",
            item_id,
            status,
        )

    async def get_hunter_summary(self) -> dict[str, int]:
        assert self.pool is not None
        rows = await self.pool.fetch(
            "SELECT status, COUNT(*) AS cnt FROM hunter_history GROUP BY status"
        )
        summary = {"sent": 0, "added": 0, "discarded": 0, "total": 0}
        for row in rows:
            cnt = int(row["cnt"])
            summary[row["status"]] = cnt
            summary["total"] += cnt
        return summary

    # ── Stats ────────────────────────────────────────────────────────────────

    async def increment_stat(self, key: str, amount: int = 1) -> None:
        assert self.pool is not None
        await self.pool.execute(
            """
            INSERT INTO stats (key, count, updated_at)
            VALUES ($1, $2, NOW())
            ON CONFLICT (key) DO UPDATE
            SET count = stats.count + $2, updated_at = NOW()
            """,
            key,
            amount,
        )

    async def get_all_stats(self) -> dict[str, int]:
        assert self.pool is not None
        rows = await self.pool.fetch("SELECT key, count FROM stats ORDER BY key")
        return {row["key"]: int(row["count"]) for row in rows}
