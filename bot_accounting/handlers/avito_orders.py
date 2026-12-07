import html
from typing import Any, Dict, List, Optional

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_accounting.callbacks import AoCb
from bot_accounting.ui import back_home_row, render_main_menu, render_ui, reset_flow, rub
from core.avito_client import AvitoAPIError, AvitoClient
from core.config import Settings
from core.crypto import SecretCipher
from core.repositories.avito_repo import AvitoRepository
from core.services.analytics_service import AnalyticsService
from core.services.inventory_service import InventoryService
from core.services.sales_service import SalesService

router = Router()


class AoStates(StatesGroup):
    pick_product = State()
    enter_serials = State()
    enter_commission = State()


def _back_ao_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ К заказам Авито", callback_data=AoCb(a="list").pack())]]
    )

def _extract_buyer_from_chat(
    chat: Dict[str, Any], owner_user_id: int
) -> tuple[Optional[int], Optional[str]]:
    for u in chat.get("users") or []:
        uid = u.get("id")
        if uid is not None and int(uid) != int(owner_user_id):
            name = (u.get("name") or "").strip() or None
            return int(uid), name
    return None, None


async def _sync_orders_from_api(
    account: Dict[str, Any], avito_repo: AvitoRepository, cfg: Settings
) -> int:
    if not (account.get("avito_client_id") and account.get("avito_client_secret_enc") and account.get("avito_user_id")):
        return 0
    owner_id = int(account["avito_user_id"])
    cipher = SecretCipher(cfg.avito_fernet_key)
    client = AvitoClient(
        account["avito_client_id"],
        cipher.decrypt(account["avito_client_secret_enc"]),
        owner_id,
    )
    try:
        orders = await client.get_all_orders(days=30)
        account_id = int(account["id"])
        saved = await avito_repo.upsert_avito_orders(account_id, orders)

        missing_chats = await avito_repo.get_pending_order_chats_without_buyer(account_id)
        for chat_id in missing_chats:
            try:
                chat = await client.get_chat(chat_id)
            except AvitoAPIError:
                continue
            buyer_id, buyer_name = _extract_buyer_from_chat(chat, owner_id)
            if buyer_id or buyer_name:
                await avito_repo.update_avito_order_buyer(account_id, chat_id, buyer_id, buyer_name)
        return saved
    finally:
        await client.close()


async def _render_orders_list(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    account_id: int,
    avito_repo: AvitoRepository,
    notice: str = "",
    current_msg_id: Optional[int] = None,
) -> None:
    await reset_flow(state)
    orders = await avito_repo.get_pending_avito_orders(account_id, limit=15)

    rows = [
        [InlineKeyboardButton(text="🔄 Обновить с Авито", callback_data=AoCb(a="sync").pack())]
    ]
    for o in orders:
        first_title = (o["items"][0].get("title") if o["items"] else "Заказ")[:24]
        buyer = o.get("buyer_name") or "Покупатель"
        label = f"📦 {first_title} | {rub(o['total_price_kop'])} ₽ | {buyer[:12]}"
        rows.append(
            [InlineKeyboardButton(text=label[:62], callback_data=AoCb(a="view", v=o["avito_order_id"]).pack())]
        )
    rows.append(back_home_row())

    prefix = f"{notice}\n\n" if notice else ""
    body = (
        f"<b>Заказы Авито Доставки ({len(orders)} новых):</b>\nВыбери заказ для проведения в CRM или нажми «Обновить»."
        if orders
        else "<b>Заказы Авито Доставки</b>\nНовых непроведенных заказов нет. Нажми «🔄 Обновить с Авито», чтобы проверить."
    )
    await render_ui(
        bot,
        chat_id,
        state,
        prefix + body,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=current_msg_id,
    )


@router.callback_query(AoCb.filter(F.a == "list"))
async def on_ao_list(
    call: CallbackQuery, state: FSMContext, account_id: int, avito_repo: AvitoRepository
):
    await call.answer()
    await _render_orders_list(
        call.bot, call.message.chat.id, state, account_id, avito_repo, current_msg_id=call.message.message_id
    )


@router.callback_query(AoCb.filter(F.a == "sync"))
async def on_ao_sync(
    call: CallbackQuery,
    state: FSMContext,
    account_id: int,
    account: Dict[str, Any],
    avito_repo: AvitoRepository,
    cfg: Settings,
):
    await call.answer("Загружаю заказы...")
    try:
        cnt = await _sync_orders_from_api(account, avito_repo, cfg)
        notice = f"✅ Синхронизировано заказов из API: {cnt}."
    except AvitoAPIError as exc:
        notice = f"⚠️ Ошибка Avito API: {html.escape(str(exc))}"
    await _render_orders_list(
        call.bot,
        call.message.chat.id,
        state,
        account_id,
        avito_repo,
        notice=notice,
        current_msg_id=call.message.message_id,
    )


@router.callback_query(AoCb.filter(F.a == "view"))
async def on_ao_view(
    call: CallbackQuery,
    callback_data: AoCb,
    state: FSMContext,
    account_id: int,
    avito_repo: AvitoRepository,
):
    order = await avito_repo.get_avito_order(account_id, callback_data.v)
    if not order:
        await call.answer("Заказ не найден", show_alert=True)
        return
    await call.answer()

    items_lines = []
    for it in order["items"]:
        p = (it.get("prices") or {}).get("price", 0)
        items_lines.append(f"• {html.escape(it.get('title', 'Товар'))} x{it.get('count', 1)} ({p} ₽)")

    buyer = html.escape(order.get("buyer_name") or "Покупатель Авито")
    chat_str = (
        f"<a href=\"https://www.avito.ru/profile/messenger/channel/{order['chat_id']}\">открыть чат</a>"
        if order.get("chat_id")
        else "нет"
    )
    text = (
        f"<b>Заказ Авито #{order['avito_order_id']}</b>\n"
        f"Статус: <code>{order['status']}</code> | Создан: {(order.get('avito_created_at') or '')[:10]}\n"
        f"Доставка: {html.escape(order.get('delivery_service') or 'Авито')} "
        f"(трек: <code>{html.escape(order.get('tracking_number') or '-')}</code>)\n"
        f"Покупатель: <b>{buyer}</b> | Чат: {chat_str}\n\n"
        + "\n".join(items_lines)
        + f"\n\nСумма: <b>{rub(order['total_price_kop'], 2)} ₽</b> | "
        f"Комиссия API (подсказка): {rub(order['api_commission_kop'], 2)} ₽"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Провести продажу",
                    callback_data=AoCb(a="imp", v=order["avito_order_id"]).pack(),
                ),
                InlineKeyboardButton(
                    text="🙈 Пропустить",
                    callback_data=AoCb(a="ignore", v=order["avito_order_id"]).pack(),
                ),
            ],
            [InlineKeyboardButton(text="⬅️ К заказам Авито", callback_data=AoCb(a="list").pack())],
        ]
    )
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=kb, current_msg_id=call.message.message_id
    )


@router.callback_query(AoCb.filter(F.a == "ignore"))
async def on_ao_ignore(
    call: CallbackQuery,
    callback_data: AoCb,
    state: FSMContext,
    account_id: int,
    avito_repo: AvitoRepository,
):
    await avito_repo.set_avito_order_crm_status(account_id, callback_data.v, "ignored")
    await call.answer("Скрыто")
    await _render_orders_list(
        call.bot,
        call.message.chat.id,
        state,
        account_id,
        avito_repo,
        notice=f"🙈 Заказ #{callback_data.v} пропущен.",
        current_msg_id=call.message.message_id,
    )


@router.callback_query(AoCb.filter(F.a == "imp"))
async def on_ao_import_start(
    call: CallbackQuery,
    callback_data: AoCb,
    state: FSMContext,
    account_id: int,
    avito_repo: AvitoRepository,
    inv_svc: InventoryService,
    sales_svc: SalesService,
):
    order = await avito_repo.get_avito_order(account_id, callback_data.v)
    if not order or not order["items"]:
        await call.answer("Заказ не найден", show_alert=True)
        return
    await call.answer()

    first_item = order["items"][0]
    qty = int(first_item.get("count") or 1)
    unit_price_kop = int(round(float((first_item.get("prices") or {}).get("price", 0)) * 100))
    avito_item_id = int(first_item["avitoId"]) if str(first_item.get("avitoId", "")).isdigit() else None

    cfg_acc = await sales_svc.get_account_settings(account_id)
    await state.update_data(
        ao_order_id=order["avito_order_id"],
        ao_qty=qty,
        ao_price_kop=unit_price_kop,
        ao_api_comm_kop=int(order["api_commission_kop"]),
        ao_customer=order.get("buyer_name") or f"Авито #{order['avito_order_id'][-5:]}",
        ao_chat_id=order.get("chat_id"),
        ao_buyer_id=order.get("buyer_avito_id"),
        ao_serial_on=cfg_acc["serial_number_tracking"],
    )

    linked = (
        await avito_repo.get_products_for_avito_item(account_id, avito_item_id)
        if avito_item_id
        else []
    )
    in_stock_linked = [p for p in linked if int(p["total_quantity"]) >= qty]

    if len(in_stock_linked) == 1:
        p = in_stock_linked[0]
        await state.update_data(ao_product_id=p["id"], ao_product_label=f"{p['name']} ({p['variant']})")
        await _next_after_product(call.bot, call.message.chat.id, state, current_msg_id=call.message.message_id)
        return

    candidates = in_stock_linked or await inv_svc.get_products(account_id, in_stock_only=True)
    rows = [
        [
            InlineKeyboardButton(
                text=f"{p['name']} ({p['variant']}) | ост. {p['total_quantity']} шт.",
                callback_data=AoCb(a="pick_prod", v=str(p["id"])).pack(),
            )
        ]
        for p in candidates[:35]
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Отмена", callback_data=AoCb(a="list").pack())])
    await state.set_state(AoStates.pick_product)
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        f"<b>Заказ #{order['avito_order_id']}</b>\n"
        f"Объявление: {html.escape(first_item.get('title', ''))}\n\n"
        f"Выбери товар со склада для списания ({qty} шт.):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=call.message.message_id,
    )


@router.callback_query(AoStates.pick_product, AoCb.filter(F.a == "pick_prod"))
async def on_ao_prod_picked(
    call: CallbackQuery,
    callback_data: AoCb,
    state: FSMContext,
    account_id: int,
    inv_svc: InventoryService,
):
    p = await inv_svc.get_product(account_id, int(callback_data.v))
    if not p:
        await call.answer("Товар не найден", show_alert=True)
        return
    await call.answer()
    await state.update_data(ao_product_id=p["id"], ao_product_label=f"{p['name']} ({p['variant']})")
    await _next_after_product(call.bot, call.message.chat.id, state, current_msg_id=call.message.message_id)


async def _next_after_product(
    bot: Bot, chat_id: int, state: FSMContext, current_msg_id: Optional[int] = None
) -> None:
    data = await state.get_data()
    if data.get("ao_serial_on"):
        qty = int(data["ao_qty"])
        await state.set_state(AoStates.enter_serials)
        await render_ui(
            bot,
            chat_id,
            state,
            f"<b>{html.escape(data['ao_product_label'])}</b> x{qty}\n\n"
            f"Введи {qty} серийник(а) (или <code>-</code> чтобы пропустить):",
            reply_markup=_back_ao_kb(),
            current_msg_id=current_msg_id,
        )
        return

    await state.update_data(ao_serials=[None] * int(data["ao_qty"]))
    await _ask_commission(bot, chat_id, state, current_msg_id=current_msg_id)


@router.message(AoStates.enter_serials, F.text)
async def on_ao_serials(message: Message, state: FSMContext):
    data = await state.get_data()
    qty = int(data["ao_qty"])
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
                f"⚠️ Нужно ровно {qty} серийник(а) или <code>-</code> (получено {len(parts)}):",
                reply_markup=_back_ao_kb(),
            )
            return
        serials = parts

    await state.update_data(ao_serials=serials)
    await _ask_commission(message.bot, message.chat.id, state)


async def _ask_commission(
    bot: Bot, chat_id: int, state: FSMContext, current_msg_id: Optional[int] = None
) -> None:
    data = await state.get_data()
    await state.set_state(AoStates.enter_commission)
    await render_ui(
        bot,
        chat_id,
        state,
        f"<b>{html.escape(data['ao_product_label'])}</b> x{data['ao_qty']} | "
        f"Цена: {rub(data['ao_price_kop'], 2)} ₽\n"
        f"Комиссия по API Авито (подсказка): <code>{rub(data['ao_api_comm_kop'], 2)}</code> ₽\n\n"
        f"Введи свою комиссию в рублях (или <code>0</code>):",
        reply_markup=_back_ao_kb(),
        current_msg_id=current_msg_id,
    )


@router.message(AoStates.enter_commission, F.text)
async def on_ao_commission(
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
            reply_markup=_back_ao_kb(),
        )
        return

    data = await state.get_data()
    try:
        res = await sales_svc.create_sale_order(
            account_id=account_id,
            customer_name=data["ao_customer"],
            delivery_method="Avito Delivery",
            lines=[
                {
                    "product_id": int(data["ao_product_id"]),
                    "quantity": int(data["ao_qty"]),
                    "sale_price_kop": int(data["ao_price_kop"]),
                    "serial_numbers": data["ao_serials"],
                }
            ],
            avito_commission_kop=int(round(comm_rub * 100)),
            avito_chat_id=data.get("ao_chat_id"),
            buyer_avito_id=data.get("ao_buyer_id"),
            avito_order_id=data["ao_order_id"],
            tz_name=account.get("timezone") or "Europe/Moscow",
        )
    except ValueError as exc:
        await reset_flow(state)
        await render_main_menu(
            message.bot,
            message.chat.id,
            state,
            account,
            an_svc,
            notice=f"Ошибка проведения заказа: {html.escape(str(exc))}",
        )
        return

    chat_note = (
        f"Чат Авито: <a href=\"https://www.avito.ru/profile/messenger/channel/{res['avito_chat_id']}\">привязан</a>\n"
        if res["avito_chat_id"]
        else ""
    )
    items_str = "\n".join(
        f"- {html.escape(i['name'])} ({html.escape(i['variant'])}) - {rub(i['sale_price_kop'], 2)} ₽"
        for i in res["items"]
    )
    receipt = (
        f"<b>Продажа #{res['order_id']} сохранена</b> ({res['sale_date']})\n"
        f"Заказ Авито: <code>{data['ao_order_id']}</code>\n\n"
        f"{items_str}\n\n"
        f"Покупатель: <b>{html.escape(res['customer_name'])}</b>\n"
        f"{chat_note}"
        f"Способ: Avito Delivery\n"
        f"Выручка: <b>{rub(res['revenue_kop'], 2)} ₽</b> | COGS: {rub(res['cogs_kop'], 2)} ₽\n"
        f"Валовая: {rub(res['gross_profit_kop'], 2)} ₽ | Комиссия: {rub(res['commission_kop'], 2)} ₽\n"
        f"Операционная прибыль: <b>{rub(res['op_profit_kop'], 2)} ₽</b>"
    )
    await render_ui(message.bot, message.chat.id, state, receipt, reply_markup=None)
    await state.clear()
    await render_main_menu(message.bot, message.chat.id, state, account, an_svc, force_new=True)
