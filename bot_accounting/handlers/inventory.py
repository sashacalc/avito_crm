import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from bot_accounting.callbacks import InvCb
from bot_accounting.ui import back_home_row, render_ui, reset_flow, rub
from core.services.inventory_service import InventoryService

router = Router()


def _inv_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📋 Весь склад", callback_data=InvCb(a="list").pack()),
                InlineKeyboardButton(text="🔄 Оборачиваемость", callback_data=InvCb(a="turn").pack()),
            ],
            [
                InlineKeyboardButton(text="⚠️ Неликвид (30д)", callback_data=InvCb(a="dead").pack()),
                InlineKeyboardButton(text="✅ Сверка журнала", callback_data=InvCb(a="check").pack()),
            ],
            back_home_row(),
        ]
    )


@router.callback_query(InvCb.filter(F.a == "home"))
async def show_inventory_summary(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    await call.answer()
    await reset_flow(state)
    rows = await inv_svc.get_inventory_analytics(account_id, window_days=30)
    total_units = sum(r["total_quantity"] for r in rows)
    total_val = sum(r["inventory_value_kop"] for r in rows)
    in_stock_sku = sum(1 for r in rows if r["total_quantity"] > 0)
    dead_cnt = sum(1 for r in rows if r["is_dead_stock"])

    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        f"<b>Склад</b>\n\n"
        f"SKU в наличии: <b>{in_stock_sku}</b> (всего активных: {len(rows)})\n"
        f"Всего единиц: <b>{total_units} шт.</b>\n"
        f"Заморожено капитала (AVCO): <b>{rub(total_val)} ₽</b>\n"
        f"Без продаж 30+ дней: <b>{dead_cnt} SKU</b>",
        reply_markup=_inv_kb(),
        current_msg_id=call.message.message_id,
    )


@router.callback_query(InvCb.filter(F.a == "list"))
async def on_inv_list(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    rows = await inv_svc.get_products(account_id, in_stock_only=True)
    await call.answer()
    if not rows:
        text = "Склад пуст."
    else:
        lines = ["<b>Товары в наличии:</b>\n"]
        for p in rows:
            q = int(p["total_quantity"])
            dot = "🟢" if q > 5 else "🟡"
            val = q * int(p["average_purchase_price_kop"])
            lines.append(
                f"{dot} <b>{html.escape(p['name'])}</b> ({html.escape(p['variant'])}) "
                f"- {q} шт. x {rub(p['average_purchase_price_kop'])} = {rub(val)} ₽"
            )
        text = "\n".join(lines)[:4000]
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=_inv_kb(), current_msg_id=call.message.message_id
    )


@router.callback_query(InvCb.filter(F.a == "turn"))
async def on_inv_turnover(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    rows = [r for r in await inv_svc.get_inventory_analytics(account_id, 30) if r["sold_window"] > 0]
    rows.sort(key=lambda x: x["days_of_stock_left"] if x["days_of_stock_left"] is not None else 9999)
    await call.answer()
    if not rows:
        text = "За последние 30 дней продаж не было."
    else:
        lines = ["<b>Оборачиваемость (30 дней, сначала риск обнуления):</b>\n"]
        for r in rows[:20]:
            d_left = f"{r['days_of_stock_left']:.0f} дн." if r["days_of_stock_left"] is not None else "-"
            lines.append(
                f"• <b>{html.escape(r['name'])}</b> ({html.escape(r['variant'])})\n"
                f"  Остаток: {r['total_quantity']} шт. | Продано 30д: {r['sold_window']} | Хватит на: <b>{d_left}</b>"
            )
        text = "\n".join(lines)[:4000]
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=_inv_kb(), current_msg_id=call.message.message_id
    )


@router.callback_query(InvCb.filter(F.a == "dead"))
async def on_inv_dead(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    rows = [r for r in await inv_svc.get_inventory_analytics(account_id, 30) if r["is_dead_stock"]]
    rows.sort(key=lambda x: x["inventory_value_kop"], reverse=True)
    await call.answer()
    if not rows:
        text = "Неликвида (30+ дней без продаж) нет."
    else:
        lines = ["<b>Неликвид (в наличии, 0 продаж за 30 дней):</b>\n"]
        for r in rows[:20]:
            lines.append(
                f"• {html.escape(r['name'])} ({html.escape(r['variant'])}) - "
                f"{r['total_quantity']} шт. (<b>{rub(r['inventory_value_kop'])} ₽</b>)"
            )
        text = "\n".join(lines)[:4000]
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=_inv_kb(), current_msg_id=call.message.message_id
    )


@router.callback_query(InvCb.filter(F.a == "check"))
async def on_inv_check(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    diffs = await inv_svc.check_ledger_integrity(account_id)
    await call.answer()
    if not diffs:
        text = "Сверка пройдена: остатки в products и inventory_ledger сходятся в ноль."
    else:
        lines = ["<b>Найдены расхождения склада с журналом:</b>\n"]
        for d in diffs:
            lines.append(
                f"• id={d['product_id']} {html.escape(d['name'])}: кэш={d['cached_qty']}, журнал={d['ledger_qty']} (diff={d['diff']})"
            )
        text = "\n".join(lines)[:4000]
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=_inv_kb(), current_msg_id=call.message.message_id
    )
