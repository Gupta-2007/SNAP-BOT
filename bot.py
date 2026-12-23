import asyncio
import logging

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from config import load_config
from database import Database
from handlers import downloader as dl_handler
from handlers import help_handler, hunter as hunter_handler, packs as packs_handler, studio as studio_handler, system as system_handler
from services import FFmpegStudio, MediaDownloader, PackManager, QueueManager, StickerHunter
from utils import OwnerMiddleware

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


async def _health_handler(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"}, status=200)


async def _start_health_server(port: int) -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/health", _health_handler)
    app.router.add_get("/", _health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=port)
    await site.start()
    logger.info("Health server listening on 0.0.0.0:%d", port)
    return runner


async def main() -> None:
    config = load_config()
    db = Database(config.database_url)
    await db.connect()

    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()

    owner_mw = OwnerMiddleware(config.owner_id)
    dp.message.middleware(owner_mw)
    dp.callback_query.middleware(owner_mw)

    queue_manager = QueueManager()
    downloader = MediaDownloader(config=config, queue_manager=queue_manager)
    studio = FFmpegStudio(queue_manager=queue_manager)
    pack_manager = PackManager(bot=bot, config=config, db=db)
    hunter = StickerHunter(bot=bot, config=config, db=db)

    dp["config"] = config
    dp["db"] = db
    dp["queue_manager"] = queue_manager
    dp["downloader"] = downloader
    dp["studio"] = studio
    dp["pack_manager"] = pack_manager
    dp["hunter"] = hunter

    dp.include_router(system_handler.router)
    dp.include_router(help_handler.router)
    dp.include_router(studio_handler.router)
    dp.include_router(packs_handler.router)
    dp.include_router(hunter_handler.router)
    dp.include_router(dl_handler.router)

    health_runner = await _start_health_server(config.port)
    queue_manager.start()
    hunter.start()

    try:
        logger.info("Starting Telegram bot polling...")
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        logger.info("Shutting down services...")
        await hunter.stop()
        await queue_manager.stop()
        await health_runner.cleanup()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
