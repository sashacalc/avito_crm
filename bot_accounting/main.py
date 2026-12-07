import asyncio
import logging

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove

from bot_accounting.callbacks import NavCb
from bot_accounting.handlers import analytics, history, inventory, purchases, sell, settings, avito_orders
from bot_accounting.middlewares import OwnerAuthMiddleware
from bot_accounting.ui import render_main_menu, reset_flow, safe_delete
from core.config import load_settings
from core.db import Database
from core.fsm_storage import SQLiteFSMStorage
from core.repositories.avito_repo import AvitoRepository
from core.services.analytics_service import AnalyticsService
from core.services.export_service import ExportService
from core.services.inventory_service import InventoryService
from core.services.sales_service import SalesService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

common_router = Router()


@common_router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext, account: dict, an_svc: AnalyticsService):
    old_ui_id = await reset_flow(state)
    await safe_delete(message.bot, message.chat.id, old_ui_id)

    tmp = await message.bot.send_message(
        chat_id=message.chat.id, text=".", reply_markup=ReplyKeyboardRemove()
    )
    await safe_delete(message.bot, message.chat.id, tmp.message_id)

    await state.clear()
    await render_main_menu(
        message.bot,
        message.chat.id,
        state,
        account,
        an_svc,
        force_new=True,
    )


@common_router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, account: dict, an_svc: AnalyticsService):
    await reset_flow(state)
    await render_main_menu(
        message.bot,
        message.chat.id,
        state,
        account,
        an_svc,
    )


@common_router.callback_query(NavCb.filter(F.a == "home"))
async def on_nav_home(call: CallbackQuery, state: FSMContext, account: dict, an_svc: AnalyticsService):
    await call.answer()
    await reset_flow(state)
    await render_main_menu(
        call.bot,
        call.message.chat.id,
        state,
        account,
        an_svc,
        current_msg_id=call.message.message_id,
    )


@common_router.message()
async def swallow_stray_messages(message: Message):
    return


async def main() -> None:
    cfg = load_settings()
    if not cfg.accounting_bot_token:
        raise SystemExit("ACCOUNTING_BOT_TOKEN не задан в .env")

    db = Database(cfg.db_path)
    avito_repo = AvitoRepository(db)
    inv_svc = InventoryService(db)
    sales_svc = SalesService(db, default_tz=cfg.timezone)
    an_svc = AnalyticsService(db)
    export_svc = ExportService(db)

    session = AiohttpSession(proxy=cfg.proxy_url) if cfg.proxy_url else None
    bot = Bot(
        token=cfg.accounting_bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    storage = SQLiteFSMStorage(cfg.fsm_accounting_db_path)
    dp = Dispatcher(storage=storage)

    auth_mw = OwnerAuthMiddleware(avito_repo)
    dp.message.middleware(auth_mw)
    dp.callback_query.middleware(auth_mw)

    dp.include_router(sell.router)
    dp.include_router(avito_orders.router)
    dp.include_router(inventory.router)
    dp.include_router(analytics.router)
    dp.include_router(purchases.router)
    dp.include_router(history.router)
    dp.include_router(settings.router)
    dp.include_router(common_router)

    dp["avito_repo"] = avito_repo
    dp["inv_svc"] = inv_svc
    dp["sales_svc"] = sales_svc
    dp["an_svc"] = an_svc
    dp["export_svc"] = export_svc
    dp["cfg"] = cfg

    try:
        await dp.start_polling(bot)
    finally:
        await storage.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
