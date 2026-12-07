import html
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_accounting.callbacks import HistCb
from bot_accounting.ui import back_home_row, render_ui, reset_flow, rub
from core.repositories.avito_repo import AvitoRepository
from core.services.sales_service import SalesService

router = Router()

PAGE_SIZE = 8
REASONS = {
    1: ("customer_refusal", "Отказ клиента"),
    2: ("input_error", "Ошибка ввода"),
    3: ("return", "Возврат"),
    4: ("other", "Другое"),
}


class HistStates(StatesGroup):
    edit_price = State()


async def _render_order_card(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    account_id: int,
    order_id: int,
    sales_svc: SalesService,
    notice: str = "",
    current_msg_id: Optional[int] = None,
) -> None:
    await reset_flow(state)
    order = await sales_svc.get_order_details(account_id, order_id)
    if not order:
        await render_ui(
            bot,
            chat_id,
            state,
            "Заказ не найден.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="⬅️ К истории", callback_data=HistCb(a="list", p=0).pack())]]
            ),
            current_msg_id=current_msg_id,
        )
        return

    lines = []
    if notice:
        lines.append(notice + "\n")

    lines.append(f"<b>Заказ #{order['id']}</b> ({order['sale_date']}) | <i>{order['status']}</i>")
    lines.append(f"Покупатель: <b>{html.escape(order['customer_name'])}</b>")
    lines.append(f"Доставка: {order['delivery_method']} | Комиссия: {rub(order['avito_commission_kop'], 2)} ₽")
    if order.get("avito_chat_id"):
        url = f"https://www.avito.ru/profile/messenger/channel/{order['avito_chat_id']}"
        lines.append(f"Авито: <a href=\"{url}\">открыть чат</a> (ID {order.get('buyer_avito_id')})")
    lines.append("")

    kb_rows = []
    if order.get("avito_chat_id"):
        kb_rows.append(
            [InlineKeyboardButton(text="💬 Переписка из архива", callback_data=HistCb(a="chat", v=order_id).pack())]
        )

    for it in order["items"]:
        st_mark = "✅" if it["status"] == "completed" else "❌"
        sn = f" | SN: {html.escape(it['serial_number'])}" if it.get("serial_number") else ""
        op = int(it["gross_profit_kop"]) - int(it["allocated_commission_kop"])
        lines.append(
            f"{st_mark} {html.escape(it['product_name'])} ({html.escape(it['product_variant'])}){sn}\n"
            f"   Цена: {rub(it['sale_price_kop'], 2)} ₽ | COGS: {rub(it['cost_at_sale_kop'], 2)} ₽ | Опер.: {rub(op, 2)} ₽"
        )
        if it["status"] == "completed":
            kb_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"✏️ Цена ({it['product_name'][:14]})",
                        callback_data=HistCb(a="edit_p", v=it["id"]).pack(),
                    ),
                    InlineKeyboardButton(
                        text="❌ Отменить позицию",
                        callback_data=HistCb(a="can_pick", v=it["id"]).pack(),
                    ),
                ]
            )

    kb_rows.append([InlineKeyboardButton(text="⬅️ К истории", callback_data=HistCb(a="list", p=0).pack())])
    kb_rows.append(back_home_row())

    await render_ui(
        bot,
        chat_id,
        state,
        "\n".join(lines)[:4000],
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
        current_msg_id=current_msg_id,
    )


@router.callback_query(HistCb.filter(F.a == "list"))
async def on_hist_list(
    call: CallbackQuery, callback_data: HistCb, state: FSMContext, account_id: int, sales_svc: SalesService
):
    await call.answer()
    await reset_flow(state)
    page = max(0, callback_data.p)
    res = await sales_svc.get_recent_orders(account_id, limit=PAGE_SIZE, offset=page * PAGE_SIZE)
    orders = res["orders"]
    total = res["total"]

    rows = []
    for o in orders:
        st = "✅" if o["status"] == "completed" else ("⚠️" if o["status"] == "partial_canceled" else "❌")
        chat_ic = "💬" if o.get("avito_chat_id") else ""
        label = f"{st}{chat_ic} #{o['id']} | {o['sale_date'][5:]} | {o['customer_name'][:14]} | {rub(o['revenue_kop'])} ₽"
        rows.append([InlineKeyboardButton(text=label[:62], callback_data=HistCb(a="view", v=o["id"]).pack())])

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ Назад", callback_data=HistCb(a="list", p=page - 1).pack()))
    if (page + 1) * PAGE_SIZE < total:
        nav_row.append(InlineKeyboardButton(text="Вперед ▶️", callback_data=HistCb(a="list", p=page + 1).pack()))
    if nav_row:
        rows.append(nav_row)

    rows.append(back_home_row())
    text = f"<b>История продаж</b> (всего заказов: {total}, стр. {page + 1}):"
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=call.message.message_id,
    )


@router.callback_query(HistCb.filter(F.a == "view"))
async def on_hist_view(
    call: CallbackQuery, callback_data: HistCb, state: FSMContext, account_id: int, sales_svc: SalesService
):
    await call.answer()
    await _render_order_card(
        call.bot, call.message.chat.id, state, account_id, callback_data.v, sales_svc, current_msg_id=call.message.message_id
    )


@router.callback_query(HistCb.filter(F.a == "chat"))
async def on_hist_chat(
    call: CallbackQuery,
    callback_data: HistCb,
    state: FSMContext,
    account_id: int,
    sales_svc: SalesService,
    avito_repo: AvitoRepository,
):
    order = await sales_svc.get_order_details(account_id, callback_data.v)
    if not order or not order.get("avito_chat_id"):
        await call.answer("Чат не привязан", show_alert=True)
        return
    await call.answer()

    msgs = await avito_repo.get_chat_history(account_id, order["avito_chat_id"], limit=25)
    if not msgs:
        body = "Сообщений в локальном архиве по этому чату пока нет."
    else:
        lines = [f"<b>Архив переписки по заказу #{order['id']} ({html.escape(order['customer_name'])}):</b>\n"]
        for m in msgs:
            who = "Покупатель" if m["direction"] == "in" else "Вы"
            ts = m["sent_at"][5:16]
            lines.append(f"<b>{who}</b> ({ts}): {html.escape(m['body'] or '')}")
        body = "\n".join(lines)[:4000]

    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ К заказу", callback_data=HistCb(a="view", v=order["id"]).pack())]]
    )
    await render_ui(
        call.bot, call.message.chat.id, state, body, reply_markup=kb, current_msg_id=call.message.message_id
    )


@router.callback_query(HistCb.filter(F.a == "edit_p"))
async def on_hist_edit_price_click(call: CallbackQuery, callback_data: HistCb, state: FSMContext):
    await call.answer()
    await state.update_data(edit_item_id=callback_data.v)
    await state.set_state(HistStates.edit_price)
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        "Введи новую цену продажи для этой позиции (в рублях):",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=HistCb(a="list", p=0).pack())]]
        ),
        current_msg_id=call.message.message_id,
    )


@router.message(HistStates.edit_price, F.text)
async def on_hist_edit_price_input(
    message: Message, state: FSMContext, account_id: int, sales_svc: SalesService
):
    raw = message.text.strip().replace(",", ".").replace(" ", "")
    try:
        price_rub = float(raw)
        if price_rub < 0:
            raise ValueError
    except ValueError:
        await render_ui(
            message.bot,
            message.chat.id,
            state,
            "⚠️ Введи корректную цену в рублях:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=HistCb(a="list", p=0).pack())]]
            ),
        )
        return

    data = await state.get_data()
    item_id = int(data["edit_item_id"])
    try:
        order_id = await sales_svc.update_sale_item_price(account_id, item_id, int(round(price_rub * 100)))
    except ValueError as exc:
        await reset_flow(state)
        await render_ui(message.bot, message.chat.id, state, f"⚠️ {exc}")
        return

    await _render_order_card(
        message.bot, message.chat.id, state, account_id, order_id, sales_svc, notice="✅ Цена обновлена."
    )


@router.callback_query(HistCb.filter(F.a == "can_pick"))
async def on_hist_cancel_pick(call: CallbackQuery, callback_data: HistCb, state: FSMContext):
    await call.answer()
    item_id = callback_data.v
    rows = [
        [InlineKeyboardButton(text=label, callback_data=HistCb(a="can_do", v=item_id, p=code).pack())]
        for code, (_, label) in REASONS.items()
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=HistCb(a="list", p=0).pack())])
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        "Выбери причину отмены (товар вернется на склад и поставится задача обновления остатка на Авито):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=call.message.message_id,
    )


@router.callback_query(HistCb.filter(F.a == "can_do"))
async def on_hist_cancel_do(
    call: CallbackQuery, callback_data: HistCb, state: FSMContext, account_id: int, sales_svc: SalesService
):
    reason_key, reason_label = REASONS.get(callback_data.p, ("other", "Другое"))
    try:
        res = await sales_svc.cancel_sale_item(account_id, callback_data.v, cancel_reason=reason_key)
    except ValueError as exc:
        await call.answer(str(exc), show_alert=True)
        return

    await call.answer("Позиция отменена")
    await _render_order_card(
        call.bot,
        call.message.chat.id,
        state,
        account_id,
        res["order_id"],
        sales_svc,
        notice=f"✅ Позиция отменена ({reason_label}). Остаток возвращен на склад.",
        current_msg_id=call.message.message_id,
    )
