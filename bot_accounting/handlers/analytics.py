import html
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from bot_accounting.callbacks import AnCb
from bot_accounting.ui import back_home_row, render_ui, reset_flow, rub
from core.services.analytics_service import AnalyticsService

router = Router()


def _delta_str(cur: int, prev: int) -> str:
    if prev == 0:
        return ""
    pct = (cur - prev) / abs(prev) * 100
    sign = "+" if pct > 0 else ""
    return f" ({sign}{pct:.1f}%)"


def _an_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="P&L 7д", callback_data=AnCb(a="pnl", days=7).pack()),
                InlineKeyboardButton(text="P&L 30д", callback_data=AnCb(a="pnl", days=30).pack()),
                InlineKeyboardButton(text="P&L 90д", callback_data=AnCb(a="pnl", days=90).pack()),
            ],
            [
                InlineKeyboardButton(text="🎯 CAC по SKU (30д)", callback_data=AnCb(a="sku_cac", days=30).pack()),
                InlineKeyboardButton(text="👥 Топ LTV покупатели", callback_data=AnCb(a="ltv", days=0).pack()),
            ],
            back_home_row(),
        ]
    )


def _date_bounds(days: int, tz_name: str = "Europe/Moscow") -> tuple[str, str]:
    today = datetime.now(ZoneInfo(tz_name)).date()
    start = today - timedelta(days=days - 1)
    return start.isoformat(), today.isoformat()


@router.callback_query(AnCb.filter(F.a == "pnl"))
async def on_pnl_click(
    call: CallbackQuery,
    callback_data: AnCb,
    state: FSMContext,
    account_id: int,
    account: dict,
    an_svc: AnalyticsService,
):
    await call.answer()
    await reset_flow(state)
    days = callback_data.days
    d_from, d_to = _date_bounds(days, account.get("timezone") or "Europe/Moscow")
    rep = await an_svc.get_pnl_report(account_id, d_from, d_to)
    c, p = rep["current"], rep["previous"]

    cac_str = f"{rub(c['cac_kop'])} ₽" if c["cac_kop"] is not None else "-"
    cpl_str = f"{rub(c['cpl_kop'])} ₽" if c["cpl_kop"] is not None else "-"
    deliv = ", ".join(f"{k}: {v}" for k, v in rep["delivery_split"].items()) or "-"

    text = (
        f"<b>P&L и CAC за {days} дн.</b> ({d_from} .. {d_to})\n\n"
        f"Заказов: <b>{c['orders_count']}</b> (единиц: {c['units_sold']})\n"
        f"Отмены: {c['real_cancels']} (ошибок ввода: {c['input_error_cancels']})\n"
        f"Каналы: {html.escape(deliv)}\n\n"
        f"Выручка: <b>{rub(c['revenue_kop'])} ₽</b>{_delta_str(c['revenue_kop'], p['revenue_kop'])}\n"
        f"COGS: {rub(c['cogs_kop'])} ₽\n"
        f"Валовая прибыль: <b>{rub(c['gross_profit_kop'])} ₽</b> ({c['gross_margin_pct']:.1f}%)\n"
        f"Комиссии Авито: {rub(c['commission_kop'])} ₽\n"
        f"Операционная прибыль: <b>{rub(c['op_profit_kop'])} ₽</b>\n"
        f"Чистая реклама + подписки: {rub(c['total_mkt_kop'])} ₽\n"
        f"<b>Чистая прибыль: {rub(c['net_profit_kop'])} ₽</b> ({c['net_margin_pct']:.1f}%){_delta_str(c['net_profit_kop'], p['net_profit_kop'])}\n\n"
        f"Просмотры: {c['views']} | Контакты: {c['contacts']}\n"
        f"CPL: <b>{cpl_str}</b> | CAC: <b>{cac_str}</b>"
    )
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=_an_kb(), current_msg_id=call.message.message_id
    )


@router.callback_query(AnCb.filter(F.a == "sku_cac"))
async def on_sku_cac_click(
    call: CallbackQuery,
    callback_data: AnCb,
    state: FSMContext,
    account_id: int,
    account: dict,
    an_svc: AnalyticsService,
):
    await call.answer()
    d_from, d_to = _date_bounds(callback_data.days, account.get("timezone") or "Europe/Moscow")
    rows = await an_svc.get_sku_cac_report(account_id, d_from, d_to, limit=12)
    if not rows:
        text = "Нет данных по продажам или рекламе stats_v2 за период."
    else:
        lines = [f"<b>CAC и чистая прибыль по SKU ({callback_data.days} дн.):</b>\n"]
        for r in rows:
            cac = f"{rub(r['cac_kop'])} ₽" if r["cac_kop"] is not None else "-"
            lines.append(
                f"<b>{html.escape(r['name'])}</b> ({html.escape(r['variant'])})\n"
                f"  Заказов: {r['orders_count']} ({r['units_sold']} шт.) | Реклама: {rub(r['ad_spend_kop'])} ₽ | CAC: <b>{cac}</b>\n"
                f"  Чистая прибыль: <b>{rub(r['net_profit_kop'])} ₽</b>"
            )
        text = "\n".join(lines)[:4000]
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=_an_kb(), current_msg_id=call.message.message_id
    )


@router.callback_query(AnCb.filter(F.a == "ltv"))
async def on_ltv_click(
    call: CallbackQuery, state: FSMContext, account_id: int, an_svc: AnalyticsService
):
    await call.answer()
    rows = await an_svc.get_top_buyers_ltv(account_id, limit=15)
    if not rows:
        text = "Пока нет продаж, привязанных к чатам покупателей Авито."
    else:
        lines = ["<b>Топ покупателей по LTV (привязанные к чатам Авито):</b>\n"]
        for r in rows:
            lines.append(
                f"• <b>{html.escape(r['buyer_name'])}</b> (ID {r['buyer_avito_id']}): "
                f"{r['orders_count']} зак. ({r['units_bought']} шт.) | "
                f"Выручка: {r['total_revenue_rub']:,.0f} ₽ | Опер. прибыль: {r['total_op_profit_rub']:,.0f} ₽"
            )
        text = "\n".join(lines)[:4000]
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=_an_kb(), current_msg_id=call.message.message_id
    )
