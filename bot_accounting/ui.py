import html
from typing import Any, Dict, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_accounting.callbacks import AoCb, AnCb, ExpCb, HistCb, InvCb, NavCb, PoCb, SellCb, SetCb
from core.services.analytics_service import AnalyticsService


def rub(kop: int, decimals: int = 0) -> str:
    fmt = f"{{:,.{decimals}f}}"
    return fmt.format(kop / 100.0).replace(",", " ")


async def safe_delete(bot: Bot, chat_id: int, message_id: Optional[int]) -> None:
    if not message_id:
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except TelegramBadRequest:
        pass


async def reset_flow(state: FSMContext) -> Optional[int]:
    data = await state.get_data()
    ui_msg_id = data.get("ui_msg_id")
    await state.set_state(None)
    await state.set_data({"ui_msg_id": ui_msg_id} if ui_msg_id else {})
    return ui_msg_id


def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💸 Продажа", callback_data=SellCb(a="start").pack()),
                InlineKeyboardButton(text="📦 Склад", callback_data=InvCb(a="home").pack()),
            ],
            [
                InlineKeyboardButton(text="🛒 Закупки", callback_data=PoCb(a="menu").pack()),
                InlineKeyboardButton(text="📜 История продаж", callback_data=HistCb(a="list", p=0).pack()),
            ],
            [
                InlineKeyboardButton(text="📊 Аналитика и CAC", callback_data=AnCb(a="pnl", days=30).pack()),
                InlineKeyboardButton(text="📥 Экспорт XLSX", callback_data=ExpCb(a="xlsx").pack()),
            ],
            [
                InlineKeyboardButton(text="📦 Заказы Авито", callback_data=AoCb(a="list").pack()),
                InlineKeyboardButton(text="⚙️ Настройки", callback_data=SetCb(a="menu").pack()),
            ],
        ]
    )


def back_home_row() -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text="🏠 Главное меню", callback_data=NavCb(a="home").pack())]


def format_dashboard_text(account: Dict[str, Any], dash: Dict[str, Any], notice: str = "") -> str:
    shop = html.escape(account.get("shop_name") or f"Магазин #{account['id']}")
    td = dash["today"]
    p30 = dash["period_30d"]
    inv = dash["inventory"]
    po = dash["open_po"]
    meta = dash["meta"]

    if int(td["orders_count"]) > 0:
        today_line = (
            f"Заказов: <b>{td['orders_count']}</b> ({td['units_sold']} шт.) | "
            f"Выручка: <b>{rub(td['revenue_kop'])} ₽</b> | "
            f"Опер. прибыль: <b>{rub(td['op_profit_kop'])} ₽</b>"
        )
    else:
        today_line = "Продаж сегодня пока нет"

    cac_str = f"{rub(p30['cac_kop'])} ₽" if p30["cac_kop"] is not None else "н/д"

    if int(po["open_lines"]) > 0:
        po_line = (
            f"Закупки в пути: <b>{po['open_lines']} поз.</b> "
            f"({po['open_units']} шт.) на <b>{rub(po['open_value_kop'])} ₽</b>"
        )
    else:
        po_line = "Закупки в пути: нет открытых заказов"

    sync_parts = []
    if int(meta["sync_pending"]) > 0:
        sync_parts.append(f"в очереди {meta['sync_pending']}")
    if int(meta["sync_failed"]) > 0:
        sync_parts.append(f"ошибок {meta['sync_failed']}")
    sync_str = ", ".join(sync_parts) if sync_parts else "ОК"

    prefix = f"{notice}\n\n" if notice else ""
    return (
        f"{prefix}"
        f"<b>Управленческий учет | {shop}</b>\n\n"
        f"<b>Сегодня ({dash['today_date']}):</b>\n"
        f"{today_line}\n\n"
        f"<b>Последние 30 дней:</b>\n"
        f"Заказов: <b>{p30['orders_count']}</b> ({p30['units_sold']} шт.) | "
        f"Выручка: <b>{rub(p30['revenue_kop'])} ₽</b>\n"
        f"Опер. прибыль: <b>{rub(p30['op_profit_kop'])} ₽</b> | "
        f"Реклама: {rub(p30['total_mkt_kop'])} ₽\n"
        f"Чистая прибыль: <b>{rub(p30['net_profit_kop'])} ₽</b> ({p30['net_margin_pct']:.1f}%) | "
        f"CAC: <b>{cac_str}</b>\n\n"
        f"<b>Склад и логистика:</b>\n"
        f"На полке: <b>{int(inv['sku_in_stock'] or 0)} SKU</b> ({int(inv['total_units'] or 0)} шт.) "
        f"на <b>{rub(int(inv['total_value_kop'] or 0))} ₽</b> (AVCO)\n"
        f"{po_line}\n\n"
        f"Архив чатов Авито: <b>{meta['chats_count']}</b> | Синхронизация: <b>{sync_str}</b>"
    )


async def render_ui(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    current_msg_id: Optional[int] = None,
    force_new: bool = False,
) -> Message | None:
    data = await state.get_data()
    msg_id = current_msg_id or data.get("ui_msg_id")

    if not force_new and msg_id:
        try:
            edited = await bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=text,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
            if data.get("ui_msg_id") != msg_id:
                await state.update_data(ui_msg_id=msg_id)
            return edited if isinstance(edited, Message) else None
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                if data.get("ui_msg_id") != msg_id:
                    await state.update_data(ui_msg_id=msg_id)
                return None

    sent = await bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=reply_markup,
        disable_web_page_preview=True,
    )
    await state.update_data(ui_msg_id=sent.message_id)
    return sent


async def render_main_menu(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    account: Dict[str, Any],
    an_svc: AnalyticsService,
    notice: str = "",
    current_msg_id: Optional[int] = None,
    force_new: bool = False,
) -> Message | None:
    dash = await an_svc.get_dashboard_summary(
        int(account["id"]), account.get("timezone") or "Europe/Moscow"
    )
    text = format_dashboard_text(account, dash, notice=notice)
    return await render_ui(
        bot,
        chat_id,
        state,
        text,
        reply_markup=main_menu_kb(),
        current_msg_id=current_msg_id,
        force_new=force_new,
    )
