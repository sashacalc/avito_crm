import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode

from bot_avito.handlers import build_client_factory, router
from bot_avito.middlewares import AvitoAuthMiddleware
from bot_avito.pollers import chat_poller_loop, review_poller_loop
from core.config import load_settings
from core.crypto import SecretCipher
from core.db import Database
from core.fsm_storage import SQLiteFSMStorage
from core.repositories.avito_repo import AvitoRepository

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


async def main() -> None:
    settings = load_settings()
    if not settings.avito_bot_token:
        raise SystemExit("AVITO_BOT_TOKEN is missing in .env")

    db = Database(settings.db_path)
    repo = AvitoRepository(db)
    cipher = SecretCipher(settings.avito_fernet_key)
    get_client = build_client_factory(settings, cipher)

    session = AiohttpSession(proxy=settings.proxy_url) if settings.proxy_url else None
    bot = Bot(
        token=settings.avito_bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    storage = SQLiteFSMStorage(settings.fsm_avito_db_path)
    dp = Dispatcher(storage=storage)

    auth_mw = AvitoAuthMiddleware(repo)
    dp.message.middleware(auth_mw)
    dp.callback_query.middleware(auth_mw)
    dp.include_router(router)

    # Inject shared dependencies into all handlers
    dp["repo"] = repo
    dp["settings"] = settings
    dp["get_client"] = get_client

    chat_task = asyncio.create_task(chat_poller_loop(bot, repo, settings, get_client))
    review_task = asyncio.create_task(review_poller_loop(bot, repo, settings, get_client))

    try:
        await dp.start_polling(bot)
    finally:
        chat_task.cancel()
        review_task.cancel()
        await storage.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())