import html
from typing import Any, Dict, List, Optional

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_accounting.callbacks import SellCb
from bot_accounting.ui import render_main_menu, render_ui, reset_flow, rub
from core.repositories.avito_repo import AvitoRepository
from core.services.analytics_service import AnalyticsService
from core.services.inventory_service import InventoryService
from core.services.sales_service import SalesService

router = Router()


class SellStates(StatesGroup):
    pick_product = State()
    enter_price = State()
    enter_qty = State()
    enter_serials = State()
    cart_decision = State()
    pick_buyer = State()
    enter_buyer_manual = State()
    pick_delivery = State()
    enter_commission = State()


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=SellCb(a="cancel").pack())]]
    )


async def _show_product_picker(
    bot: Bot,
    chat_id: int,
    account: Dict[str, Any],
    inv_svc: InventoryService,
    an_svc: AnalyticsService,
    state: FSMContext,
    current_msg_id: Optional[int] = None,
) -> None:
    account_id = int(account["id"])
    products = await inv_svc.get_products(account_id, in_stock_only=True)
    if not products:
        await reset_flow(state)
        await render_main_menu(
            bot,
            chat_id,
            state,
            account,
            an_svc,
            notice="На складе нет товаров с положительным остатком.",
            current_msg_id=current_msg_id,
        )
        return

    rows = [
        [
            InlineKeyboardButton(
                text=f"{p['name']} ({p['variant']}) | {p['total_quantity']} шт. | {rub(p['average_purchase_price_kop'], 2)} ₽",
                callback_data=SellCb(a="prod", v=str(p["id"])).pack(),
            )
        ]
        for p in products[:40]
    ]
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data=SellCb(a="cancel").pack())])
    await state.set_state(SellStates.pick_product)
    await render_ui(
        bot,
        chat_id,
        state,
        "<b>Новая продажа</b>\nВыбери товар со склада:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=current_msg_id,
    )


@router.callback_query(SellCb.filter(F.a == "start"))
async def start_sell(
    call: CallbackQuery,
    state: FSMContext,
    account_id: int,
    account: Dict[str, Any],
    inv_svc: InventoryService,
    sales_svc: SalesService,
    an_svc: AnalyticsService,
):
    await call.answer()
    await reset_flow(state)
    cfg = await sales_svc.get_account_settings(account_id)
    await state.update_data(cart=[], cfg=cfg, ui_msg_id=call.message.message_id)
    await _show_product_picker(
        call.bot,
        call.message.chat.id,
        account,
        inv_svc,
        an_svc,
        state,
        current_msg_id=call.message.message_id,
    )


@router.callback_query(SellCb.filter(F.a == "cancel"))
async def cancel_sell(
    call: CallbackQuery, state: FSMContext, account: Dict[str, Any], an_svc: AnalyticsService
):
    await call.answer("Отменено")
    await reset_flow(state)
    await render_main_menu(
        call.bot,
        call.message.chat.id,
        state,
        account,
        an_svc,
        current_msg_id=call.message.message_id,
    )


@router.callback_query(SellStates.pick_product, SellCb.filter(F.a == "prod"))
async def on_product_picked(
    call: CallbackQuery, callback_data: SellCb, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    pid = int(callback_data.v)
    prod = await inv_svc.get_product(account_id, pid)
    if not prod or int(prod["total_quantity"]) < 1:
        await call.answer("Товар закончился", show_alert=True)
        return

    await state.update_data(
        cur_line={
            "product_id": pid,
            "name": prod["name"],
            "variant": prod["variant"],
            "stock": int(prod["total_quantity"]),
            "avg_kop": int(prod["average_purchase_price_kop"]),
        }
    )
    await state.set_state(SellStates.enter_price)
    await call.answer()
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        f"<b>{html.escape(prod['name'])} ({html.escape(prod['variant'])})</b>\n"
        f"Остаток: {prod['total_quantity']} шт. | Себестоимость AVCO: {rub(prod['average_purchase_price_kop'], 2)} ₽\n\n"
        f"Введи цену продажи за 1 шт. (в рублях):",
        reply_markup=_cancel_kb(),
        current_msg_id=call.message.message_id,
    )


@router.message(SellStates.enter_price, F.text)
async def on_price_entered(message: Message, state: FSMContext):
    raw = message.text.strip().replace(",", ".").replace(" ", "")
    data = await state.get_data()
    cur_line = data["cur_line"]
    try:
        price_rub = float(raw)
        if price_rub < 0:
            raise ValueError
    except ValueError:
        await render_ui(
            message.bot,
            message.chat.id,
            state,
            f"⚠️ Нужна корректная сумма в рублях (например 7500).\n\n"
            f"<b>{html.escape(cur_line['name'])} ({html.escape(cur_line['variant'])})</b>\n"
            f"Введи цену продажи за 1 шт.:",
            reply_markup=_cancel_kb(),
        )
        return

    cur_line["sale_price_kop"] = int(round(price_rub * 100))
    await state.update_data(cur_line=cur_line)
    await state.set_state(SellStates.enter_qty)
    await render_ui(
        message.bot,
        message.chat.id,
        state,
        f"<b>{html.escape(cur_line['name'])} ({html.escape(cur_line['variant'])})</b>\n"
        f"Цена: {rub(cur_line['sale_price_kop'], 2)} ₽\n\n"
        f"Сколько штук? (на складе {cur_line['stock']} шт., введи число):",
        reply_markup=_cancel_kb(),
    )


@router.message(SellStates.enter_qty, F.text)
async def on_qty_entered(message: Message, state: FSMContext):
    raw = message.text.strip()
    data = await state.get_data()
    cur_line = data["cur_line"]
    if not raw.isdigit() or int(raw) <= 0 or int(raw) > cur_line["stock"]:
        await render_ui(
            message.bot,
            message.chat.id,
            state,
            f"⚠️ Введи целое число от 1 до {cur_line['stock']}.\n\n"
            f"<b>{html.escape(cur_line['name'])} ({html.escape(cur_line['variant'])})</b>\nСколько штук?",
            reply_markup=_cancel_kb(),
        )
        return

    qty = int(raw)
    cur_line["quantity"] = qty
    await state.update_data(cur_line=cur_line)
    if data["cfg"].get("serial_number_tracking"):
        await state.set_state(SellStates.enter_serials)
        await render_ui(
            message.bot,
            message.chat.id,
            state,
            f"<b>{html.escape(cur_line['name'])}</b> x{qty}\n\n"
            f"Введи {qty} серийник(а) через запятую или с новой строки (либо <code>-</code>):",
            reply_markup=_cancel_kb(),
        )
        return

    await _push_line_and_show_cart(message.bot, message.chat.id, state)


@router.message(SellStates.enter_serials, F.text)
async def on_serials_entered(message: Message, state: FSMContext):
    data = await state.get_data()
    cur_line = data["cur_line"]
    qty = int(cur_line["quantity"])
    txt = message.text.strip()

    if txt in ("-", "пропустить", "skip"):
        serials = [None] * qty
    else:
        parts = [p.strip() for p in txt.replace("\n", ",").split(",") if p.strip()]
        if len(parts) != qty:
            await render_ui(
                message.bot,
                message.chat.id,
                state,
                f"⚠️ Нужно ровно {qty} серийник(а) или <code>-</code> (получено {len(parts)}).\nВведи заново:",
                reply_markup=_cancel_kb(),
            )
            return
        serials = parts

    cur_line["serial_numbers"] = serials
    await state.update_data(cur_line=cur_line)
    await _push_line_and_show_cart(message.bot, message.chat.id, state)


async def _push_line_and_show_cart(bot: Bot, chat_id: int, state: FSMContext) -> None:
    data = await state.get_data()
    cart: List[Dict[str, Any]] = list(data.get("cart", []))
    cart.append(data["cur_line"])
    await state.update_data(cart=cart, cur_line=None)

    lines = ["<b>Корзина заказа:</b>"]
    total_kop = 0
    for idx, it in enumerate(cart, 1):
        sub = it["quantity"] * it["sale_price_kop"]
        total_kop += sub
        lines.append(
            f"{idx}. {html.escape(it['name'])} ({html.escape(it['variant'])}) x{it['quantity']} = {rub(sub, 2)} ₽"
        )
    lines.append(f"\nИтого: <b>{rub(total_kop, 2)} ₽</b>")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ Добавить товар", callback_data=SellCb(a="cart_add").pack()),
                InlineKeyboardButton(text="✅ К покупателю", callback_data=SellCb(a="cart_done").pack()),
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=SellCb(a="cancel").pack())],
        ]
    )
    await state.set_state(SellStates.cart_decision)
    await render_ui(bot, chat_id, state, "\n".join(lines), reply_markup=kb)


@router.callback_query(SellStates.cart_decision, SellCb.filter(F.a == "cart_add"))
async def on_cart_add(
    call: CallbackQuery,
    state: FSMContext,
    account: Dict[str, Any],
    inv_svc: InventoryService,
    an_svc: AnalyticsService,
):
    await call.answer()
    await _show_product_picker(
        call.bot,
        call.message.chat.id,
        account,
        inv_svc,
        an_svc,
        state,
        current_msg_id=call.message.message_id,
    )


@router.callback_query(SellStates.cart_decision, SellCb.filter(F.a == "cart_done"))
async def on_cart_done(
    call: CallbackQuery, state: FSMContext, account_id: int, avito_repo: AvitoRepository
):
    await call.answer()
    await _show_buyer_picker(
        call.bot, call.message.chat.id, state, account_id, avito_repo, current_msg_id=call.message.message_id
    )


async def _show_buyer_picker(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    account_id: int,
    avito_repo: AvitoRepository,
    current_msg_id: Optional[int] = None,
) -> None:
    data = await state.get_data()
    first_pid = data["cart"][0]["product_id"]
    chats = await avito_repo.get_recent_chats_for_sale(account_id, product_id=first_pid, limit=8)
    chats_cache = {c["chat_id"]: c for c in chats}
    await state.update_data(recent_chats=chats_cache)

    rows = []
    for c in chats:
        mark = "⭐ " if c.get("is_same_product") else ""
        label = f"{mark}{c['buyer_name']} ({c['item_title'][:22]})"
        rows.append(
            [InlineKeyboardButton(text=label[:60], callback_data=SellCb(a="chat", v=c["chat_id"]).pack())]
        )

    rows.append(
        [InlineKeyboardButton(text="✍️ Ввести имя вручную (без чата)", callback_data=SellCb(a="manual_buyer").pack())]
    )
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data=SellCb(a="cancel").pack())])

    await state.set_state(SellStates.pick_buyer)
    hint = (
        "Выбери покупателя из последних чатов Авито (⭐ писали по этому товару):"
        if chats
        else "Чатов Авито пока нет в кэше. Введи имя вручную:"
    )
    await render_ui(
        bot,
        chat_id,
        state,
        hint,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=current_msg_id,
    )


@router.callback_query(SellStates.pick_buyer, SellCb.filter(F.a == "chat"))
async def on_buyer_chat_picked(call: CallbackQuery, callback_data: SellCb, state: FSMContext):
    data = await state.get_data()
    chat = (data.get("recent_chats") or {}).get(callback_data.v)
    if not chat:
        await call.answer("Чат устарел, выбери заново", show_alert=True)
        return

    await state.update_data(
        customer_name=chat["buyer_name"],
        avito_chat_id=chat["chat_id"],
        buyer_avito_id=chat["buyer_avito_id"],
    )
    await call.answer()
    await _show_delivery_picker(call.bot, call.message.chat.id, state, current_msg_id=call.message.message_id)


@router.callback_query(SellStates.pick_buyer, SellCb.filter(F.a == "manual_buyer"))
async def on_buyer_manual_click(call: CallbackQuery, state: FSMContext):
    await state.set_state(SellStates.enter_buyer_manual)
    await call.answer()
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        "Введи имя покупателя:",
        reply_markup=_cancel_kb(),
        current_msg_id=call.message.message_id,
    )


@router.message(SellStates.enter_buyer_manual, F.text)
async def on_buyer_manual_entered(message: Message, state: FSMContext):
    name = message.text.strip()
    if not name:
        await render_ui(
            message.bot,
            message.chat.id,
            state,
            "⚠️ Имя не может быть пустым. Введи имя покупателя:",
            reply_markup=_cancel_kb(),
        )
        return
    await state.update_data(customer_name=name, avito_chat_id=None, buyer_avito_id=None)
    await _show_delivery_picker(message.bot, message.chat.id, state)


async def _show_delivery_picker(
    bot: Bot, chat_id: int, state: FSMContext, current_msg_id: Optional[int] = None
) -> None:
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📦 Авито Доставка", callback_data=SellCb(a="deliv", v="avito").pack()),
                InlineKeyboardButton(text="🤝 Личная встреча", callback_data=SellCb(a="deliv", v="meet").pack()),
            ],
            [InlineKeyboardButton(text="Другое", callback_data=SellCb(a="deliv", v="other").pack())],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=SellCb(a="cancel").pack())],
        ]
    )
    await state.set_state(SellStates.pick_delivery)
    await render_ui(bot, chat_id, state, "Выбери способ продажи:", reply_markup=kb, current_msg_id=current_msg_id)


@router.callback_query(SellStates.pick_delivery, SellCb.filter(F.a == "deliv"))
async def on_delivery_picked(
    call: CallbackQuery,
    callback_data: SellCb,
    state: FSMContext,
    account_id: int,
    account: Dict[str, Any],
    sales_svc: SalesService,
    an_svc: AnalyticsService,
):
    method_map = {"avito": "Avito Delivery", "meet": "Personal Meeting", "other": "Other"}
    method = method_map[callback_data.v]
    await state.update_data(delivery_method=method)
    await call.answer()

    if method == "Avito Delivery":
        await state.set_state(SellStates.enter_commission)
        await render_ui(
            call.bot,
            call.message.chat.id,
            state,
            "Введи комиссию Авито Доставки в рублях (или <code>0</code>):",
            reply_markup=_cancel_kb(),
            current_msg_id=call.message.message_id,
        )
        return

    await _finalize_sale(
        call.bot,
        call.message.chat.id,
        state,
        account_id,
        account,
        sales_svc,
        an_svc,
        commission_kop=0,
        current_msg_id=call.message.message_id,
    )


@router.message(SellStates.enter_commission, F.text)
async def on_commission_entered(
    message: Message,
    state: FSMContext,
    account_id: int,
    account: Dict[str, Any],
    sales_svc: SalesService,
    an_svc: AnalyticsService,
):
    raw = message.text.strip().replace(",", ".").replace(" ", "")
    try:
        comm_rub = float(raw)
        if comm_rub < 0:
            raise ValueError
    except ValueError:
        await render_ui(
            message.bot,
            message.chat.id,
            state,
            "⚠️ Введи комиссию в рублях (например 350 или 0):",
            reply_markup=_cancel_kb(),
        )
        return

    await _finalize_sale(
        message.bot,
        message.chat.id,
        state,
        account_id,
        account,
        sales_svc,
        an_svc,
        commission_kop=int(round(comm_rub * 100)),
    )


async def _finalize_sale(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    account_id: int,
    account: Dict[str, Any],
    sales_svc: SalesService,
    an_svc: AnalyticsService,
    commission_kop: int,
    current_msg_id: Optional[int] = None,
) -> None:
    data = await state.get_data()
    try:
        res = await sales_svc.create_sale_order(
            account_id=account_id,
            customer_name=data["customer_name"],
            delivery_method=data["delivery_method"],
            lines=data["cart"],
            avito_commission_kop=commission_kop,
            avito_chat_id=data.get("avito_chat_id"),
            buyer_avito_id=data.get("buyer_avito_id"),
            tz_name=account.get("timezone") or "Europe/Moscow",
        )
    except ValueError as exc:
        await reset_flow(state)
        await render_main_menu(
            bot,
            chat_id,
            state,
            account,
            an_svc,
            notice=f"Ошибка оформления продажи: {html.escape(str(exc))}",
            current_msg_id=current_msg_id,
        )
        return

    chat_note = ""
    if res["avito_chat_id"]:
        chat_url = f"https://www.avito.ru/profile/messenger/channel/{res['avito_chat_id']}"
        chat_note = f"Чат Авито: <a href=\"{chat_url}\">привязан</a> (ID {res['buyer_avito_id']})\n"

    sync_note = (
        "\nЗадача обновления остатка на Авито поставлена в очередь воркера."
        if res["stock_push_queued"]
        else ""
    )

    items_str = "\n".join(
        f"- {html.escape(i['name'])} ({html.escape(i['variant'])}) - {rub(i['sale_price_kop'], 2)} ₽"
        for i in res["items"]
    )
    receipt_text = (
        f"<b>Продажа #{res['order_id']} сохранена</b> ({res['sale_date']})\n\n"
        f"{items_str}\n\n"
        f"Покупатель: <b>{html.escape(res['customer_name'])}</b>\n"
        f"{chat_note}"
        f"Способ: {res['delivery_method']}\n"
        f"Выручка: <b>{rub(res['revenue_kop'], 2)} ₽</b> | COGS: {rub(res['cogs_kop'], 2)} ₽\n"
        f"Валовая: {rub(res['gross_profit_kop'], 2)} ₽ | Комиссия: {rub(res['commission_kop'], 2)} ₽\n"
        f"Операционная прибыль: <b>{rub(res['op_profit_kop'], 2)} ₽</b>"
        f"{sync_note}"
    )

    await render_ui(
        bot,
        chat_id,
        state,
        receipt_text,
        reply_markup=None,
        current_msg_id=current_msg_id,
    )

    await state.clear()
    await render_main_menu(
        bot,
        chat_id,
        state,
        account,
        an_svc,
        force_new=True,
    )
