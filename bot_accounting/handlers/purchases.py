import html
from typing import Any, Dict, List, Optional

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_accounting.callbacks import PoCb
from bot_accounting.ui import back_home_row, render_ui, reset_flow, rub
from core.services.inventory_service import InventoryService

router = Router()


class PoStates(StatesGroup):
    enter_new_seller = State()
    pick_product = State()
    enter_new_prod_name = State()
    enter_new_prod_variant = State()
    enter_qty = State()
    enter_cost = State()
    cart_decision = State()
    recv_partial_qty = State()
    edit_sup_qty = State()
    edit_sup_cost = State()


def _back_po_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ К закупкам", callback_data=PoCb(a="menu").pack())]]
    )


async def _render_po_menu(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    account_id: int,
    inv_svc: InventoryService,
    notice: str = "",
    current_msg_id: Optional[int] = None,
) -> None:
    await reset_flow(state)
    open_items = await inv_svc.get_open_po_items(account_id, limit=18)

    rows = [
        [
            InlineKeyboardButton(text="➕ Новый заказ", callback_data=PoCb(a="new").pack()),
            InlineKeyboardButton(text="✏️ Править поставку", callback_data=PoCb(a="edits").pack()),
        ],
        [InlineKeyboardButton(text="⏱ Сроки поставщиков", callback_data=PoCb(a="stats").pack())],
    ]

    if open_items:
        for it in open_items:
            label = (
                f"📦 PO#{it['po_id']} | {it['product_name']} ({it['product_variant']}) "
                f"x{it['ordered_qty']} | {it['seller_name'][:14]}"
            )
            rows.append(
                [InlineKeyboardButton(text=label[:62], callback_data=PoCb(a="item", v=it["po_item_id"]).pack())]
            )

    rows.append(back_home_row())

    header = f"{notice}\n\n" if notice else ""
    body = (
        f"<b>Закупки в пути ({len(open_items)} поз.):</b>\nНажми на позицию, чтобы принять на склад или отменить."
        if open_items
        else "<b>Закупки</b>\nОткрытых заказов в пути сейчас нет."
    )
    await render_ui(
        bot,
        chat_id,
        state,
        header + body,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=current_msg_id,
    )


@router.callback_query(PoCb.filter(F.a == "menu"))
async def on_po_menu(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    await call.answer()
    await _render_po_menu(
        call.bot, call.message.chat.id, state, account_id, inv_svc, current_msg_id=call.message.message_id
    )


@router.callback_query(PoCb.filter(F.a == "item"))
async def on_po_item_card(
    call: CallbackQuery, callback_data: PoCb, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    it = await inv_svc.get_po_item(account_id, callback_data.v)
    if not it:
        await call.answer("Позиция не найдена", show_alert=True)
        return
    await call.answer()
    total_kop = int(it["ordered_qty"]) * int(it["unit_cost_kop"])
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✅ Принять все ({it['ordered_qty']} шт.)",
                    callback_data=PoCb(a="recv_full", v=it["id"]).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ Принять другое кол-во",
                    callback_data=PoCb(a="recv_part", v=it["id"]).pack(),
                ),
                InlineKeyboardButton(
                    text="🗑 Отменить",
                    callback_data=PoCb(a="cancel_item", v=it["id"]).pack(),
                ),
            ],
            [InlineKeyboardButton(text="⬅️ К закупкам", callback_data=PoCb(a="menu").pack())],
        ]
    )
    text = (
        f"<b>Заказ #{it['purchase_order_id']}</b> от {it['ordered_at'][:10]}\n"
        f"Поставщик: <b>{html.escape(it['seller_name'])}</b>\n"
        f"Товар: <b>{html.escape(it['product_name'])} ({html.escape(it['product_variant'])})</b>\n"
        f"Заказано: <b>{it['ordered_qty']} шт.</b> по {rub(it['unit_cost_kop'], 2)} ₽ (итого {rub(total_kop, 2)} ₽)\n"
        f"Текущий остаток: {it['current_stock']} шт. (AVCO {rub(it['current_avg_kop'], 2)} ₽)"
    )
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=kb, current_msg_id=call.message.message_id
    )


@router.callback_query(PoCb.filter(F.a == "recv_full"))
async def on_po_recv_full(
    call: CallbackQuery, callback_data: PoCb, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    try:
        res = await inv_svc.receive_po_item(account_id, callback_data.v)
    except ValueError as exc:
        await call.answer(str(exc), show_alert=True)
        return
    await call.answer("Принято на склад")
    p = res["product"]
    notice = (
        f"✅ Принято +{res['received_qty']} шт. <b>{html.escape(p['name'])} ({html.escape(p['variant'])})</b>\n"
        f"Новый остаток: {p['total_quantity']} шт. | AVCO: {rub(p['average_purchase_price_kop'], 2)} ₽"
    )
    await _render_po_menu(
        call.bot,
        call.message.chat.id,
        state,
        account_id,
        inv_svc,
        notice=notice,
        current_msg_id=call.message.message_id,
    )


@router.callback_query(PoCb.filter(F.a == "recv_part"))
async def on_po_recv_part(
    call: CallbackQuery, callback_data: PoCb, state: FSMContext
):
    await call.answer()
    await state.update_data(recv_po_item_id=callback_data.v)
    await state.set_state(PoStates.recv_partial_qty)
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        "Введи фактическое принятое количество (целое число > 0):",
        reply_markup=_back_po_kb(),
        current_msg_id=call.message.message_id,
    )


@router.message(PoStates.recv_partial_qty, F.text)
async def on_po_recv_part_input(
    message: Message, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    raw = message.text.strip()
    if not raw.isdigit() or int(raw) <= 0:
        await render_ui(
            message.bot,
            message.chat.id,
            state,
            "⚠️ Введи целое число больше 0:",
            reply_markup=_back_po_kb(),
        )
        return
    data = await state.get_data()
    try:
        res = await inv_svc.receive_po_item(account_id, int(data["recv_po_item_id"]), received_qty=int(raw))
    except ValueError as exc:
        await _render_po_menu(message.bot, message.chat.id, state, account_id, inv_svc, notice=f"⚠️ {exc}")
        return

    p = res["product"]
    notice = (
        f"✅ Принято +{res['received_qty']} шт. <b>{html.escape(p['name'])} ({html.escape(p['variant'])})</b>\n"
        f"Новый остаток: {p['total_quantity']} шт. | AVCO: {rub(p['average_purchase_price_kop'], 2)} ₽"
    )
    await _render_po_menu(message.bot, message.chat.id, state, account_id, inv_svc, notice=notice)


@router.callback_query(PoCb.filter(F.a == "cancel_item"))
async def on_po_cancel_item(
    call: CallbackQuery, callback_data: PoCb, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    try:
        await inv_svc.cancel_po_item(account_id, callback_data.v)
    except ValueError as exc:
        await call.answer(str(exc), show_alert=True)
        return
    await call.answer("Позиция отменена")
    await _render_po_menu(
        call.bot,
        call.message.chat.id,
        state,
        account_id,
        inv_svc,
        notice="🗑 Позиция закупки отменена.",
        current_msg_id=call.message.message_id,
    )


# ---------- CREATE NEW PURCHASE ORDER ----------
@router.callback_query(PoCb.filter(F.a == "new"))
async def on_po_new(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    await call.answer()
    await reset_flow(state)
    await state.update_data(po_lines=[])
    sellers = await inv_svc.get_sellers(account_id)
    rows = [
        [InlineKeyboardButton(text=s["name"][:50], callback_data=PoCb(a="sel", v=s["id"]).pack())]
        for s in sellers[:30]
    ]
    rows.append([InlineKeyboardButton(text="➕ Новый поставщик", callback_data=PoCb(a="new_sel").pack())])
    rows.append([InlineKeyboardButton(text="⬅️ К закупкам", callback_data=PoCb(a="menu").pack())])
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        "<b>Новый заказ поставщику</b>\nВыбери поставщика:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=call.message.message_id,
    )


@router.callback_query(PoCb.filter(F.a == "new_sel"))
async def on_po_new_seller_click(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(PoStates.enter_new_seller)
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        "Введи название нового поставщика:",
        reply_markup=_back_po_kb(),
        current_msg_id=call.message.message_id,
    )


@router.message(PoStates.enter_new_seller, F.text)
async def on_po_new_seller_entered(
    message: Message, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    try:
        seller = await inv_svc.get_or_create_seller(account_id, message.text)
    except ValueError as exc:
        await render_ui(message.bot, message.chat.id, state, f"⚠️ {exc}", reply_markup=_back_po_kb())
        return
    await state.update_data(po_seller_id=seller["id"], po_seller_name=seller["name"])
    await _show_po_product_picker(message.bot, message.chat.id, state, account_id, inv_svc)


@router.callback_query(PoCb.filter(F.a == "sel"))
async def on_po_seller_picked(
    call: CallbackQuery, callback_data: PoCb, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    seller = await inv_svc.get_seller(account_id, callback_data.v)
    if not seller:
        await call.answer("Поставщик не найден", show_alert=True)
        return
    await call.answer()
    await state.update_data(po_seller_id=seller["id"], po_seller_name=seller["name"])
    await _show_po_product_picker(
        call.bot, call.message.chat.id, state, account_id, inv_svc, current_msg_id=call.message.message_id
    )


async def _show_po_product_picker(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    account_id: int,
    inv_svc: InventoryService,
    current_msg_id: Optional[int] = None,
) -> None:
    prods = await inv_svc.get_products(account_id, in_stock_only=False)
    rows = [
        [
            InlineKeyboardButton(
                text=f"{p['name']} ({p['variant']}) | ост. {p['total_quantity']}",
                callback_data=PoCb(a="prod", v=p["id"]).pack(),
            )
        ]
        for p in prods[:35]
    ]
    rows.append([InlineKeyboardButton(text="➕ Новый товар", callback_data=PoCb(a="new_prod").pack())])
    rows.append([InlineKeyboardButton(text="⬅️ Отмена", callback_data=PoCb(a="menu").pack())])
    await state.set_state(PoStates.pick_product)
    data = await state.get_data()
    await render_ui(
        bot,
        chat_id,
        state,
        f"Поставщик: <b>{html.escape(data['po_seller_name'])}</b>\nВыбери товар для закупки:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=current_msg_id,
    )


@router.callback_query(PoStates.pick_product, PoCb.filter(F.a == "new_prod"))
async def on_po_new_prod_click(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(PoStates.enter_new_prod_name)
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        "Введи название нового товара (например <code>Soundcore Liberty 5</code>):",
        reply_markup=_back_po_kb(),
        current_msg_id=call.message.message_id,
    )


@router.message(PoStates.enter_new_prod_name, F.text)
async def on_po_new_prod_name(message: Message, state: FSMContext):
    name = message.text.strip()
    if not name:
        await render_ui(message.bot, message.chat.id, state, "⚠️ Название пустое. Введи название:", reply_markup=_back_po_kb())
        return
    await state.update_data(new_prod_name=name)
    await state.set_state(PoStates.enter_new_prod_variant)
    await render_ui(
        message.bot,
        message.chat.id,
        state,
        f"Товар: <b>{html.escape(name)}</b>\nВведи вариант / цвет (например <code>Black</code>):",
        reply_markup=_back_po_kb(),
    )


@router.message(PoStates.enter_new_prod_variant, F.text)
async def on_po_new_prod_variant(
    message: Message, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    data = await state.get_data()
    try:
        prod = await inv_svc.get_or_create_product(account_id, data["new_prod_name"], message.text)
    except ValueError as exc:
        await render_ui(message.bot, message.chat.id, state, f"⚠️ {exc}", reply_markup=_back_po_kb())
        return
    await state.update_data(po_cur_prod={"id": prod["id"], "name": prod["name"], "variant": prod["variant"]})
    await state.set_state(PoStates.enter_qty)
    await render_ui(
        message.bot,
        message.chat.id,
        state,
        f"<b>{html.escape(prod['name'])} ({html.escape(prod['variant'])})</b>\nВведи количество к заказу (шт.):",
        reply_markup=_back_po_kb(),
    )


@router.callback_query(PoStates.pick_product, PoCb.filter(F.a == "prod"))
async def on_po_prod_picked(
    call: CallbackQuery, callback_data: PoCb, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    prod = await inv_svc.get_product(account_id, callback_data.v)
    if not prod:
        await call.answer("Товар не найден", show_alert=True)
        return
    await call.answer()
    await state.update_data(po_cur_prod={"id": prod["id"], "name": prod["name"], "variant": prod["variant"]})
    await state.set_state(PoStates.enter_qty)
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        f"<b>{html.escape(prod['name'])} ({html.escape(prod['variant'])})</b>\n"
        f"Текущая AVCO: {rub(prod['average_purchase_price_kop'], 2)} ₽\n\n"
        f"Введи количество к заказу (шт.):",
        reply_markup=_back_po_kb(),
        current_msg_id=call.message.message_id,
    )


@router.message(PoStates.enter_qty, F.text)
async def on_po_qty_entered(message: Message, state: FSMContext):
    raw = message.text.strip()
    if not raw.isdigit() or int(raw) <= 0:
        await render_ui(message.bot, message.chat.id, state, "⚠️ Введи целое число > 0:", reply_markup=_back_po_kb())
        return
    data = await state.get_data()
    p = data["po_cur_prod"]
    p["ordered_qty"] = int(raw)
    await state.update_data(po_cur_prod=p)
    await state.set_state(PoStates.enter_cost)
    await render_ui(
        message.bot,
        message.chat.id,
        state,
        f"<b>{html.escape(p['name'])} ({html.escape(p['variant'])})</b> x{p['ordered_qty']}\n"
        f"Введи закупочную цену за 1 шт. (в рублях):",
        reply_markup=_back_po_kb(),
    )


@router.message(PoStates.enter_cost, F.text)
async def on_po_cost_entered(message: Message, state: FSMContext):
    raw = message.text.strip().replace(",", ".").replace(" ", "")
    try:
        cost_rub = float(raw)
        if cost_rub < 0:
            raise ValueError
    except ValueError:
        await render_ui(message.bot, message.chat.id, state, "⚠️ Введи корректную цену в рублях:", reply_markup=_back_po_kb())
        return

    data = await state.get_data()
    p = data["po_cur_prod"]
    p["unit_cost_kop"] = int(round(cost_rub * 100))
    lines: List[Dict[str, Any]] = list(data.get("po_lines", []))
    lines.append(
        {
            "product_id": p["id"],
            "name": p["name"],
            "variant": p["variant"],
            "ordered_qty": p["ordered_qty"],
            "unit_cost_kop": p["unit_cost_kop"],
        }
    )
    await state.update_data(po_lines=lines, po_cur_prod=None)
    await state.set_state(PoStates.cart_decision)

    total_kop = sum(x["ordered_qty"] * x["unit_cost_kop"] for x in lines)
    text_lines = [f"<b>Заказ поставщику: {html.escape(data['po_seller_name'])}</b>\n"]
    for idx, x in enumerate(lines, 1):
        text_lines.append(
            f"{idx}. {html.escape(x['name'])} ({html.escape(x['variant'])}) x{x['ordered_qty']} по {rub(x['unit_cost_kop'], 2)} ₽"
        )
    text_lines.append(f"\nСумма заказа: <b>{rub(total_kop, 2)} ₽</b>")

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ Еще позицию", callback_data=PoCb(a="cart_add").pack()),
                InlineKeyboardButton(text="✅ Сохранить заказ", callback_data=PoCb(a="cart_save").pack()),
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=PoCb(a="menu").pack())],
        ]
    )
    await render_ui(message.bot, message.chat.id, state, "\n".join(text_lines), reply_markup=kb)


@router.callback_query(PoStates.cart_decision, PoCb.filter(F.a == "cart_add"))
async def on_po_cart_add(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    await call.answer()
    await _show_po_product_picker(
        call.bot, call.message.chat.id, state, account_id, inv_svc, current_msg_id=call.message.message_id
    )


@router.callback_query(PoStates.cart_decision, PoCb.filter(F.a == "cart_save"))
async def on_po_cart_save(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    data = await state.get_data()
    try:
        po = await inv_svc.create_purchase_order(
            account_id=account_id,
            seller_id=int(data["po_seller_id"]),
            lines=data["po_lines"],
        )
    except ValueError as exc:
        await call.answer(str(exc), show_alert=True)
        return
    await call.answer("Заказ создан")
    await _render_po_menu(
        call.bot,
        call.message.chat.id,
        state,
        account_id,
        inv_svc,
        notice=f"✅ Создан заказ <b>PO#{po['id']}</b> ({len(data['po_lines'])} поз.).",
        current_msg_id=call.message.message_id,
    )


# ---------- EDIT LAST SUPPLY & SELLER STATS ----------
@router.callback_query(PoCb.filter(F.a == "edits"))
async def on_po_edits(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    await call.answer()
    supplies = await inv_svc.get_editable_supplies(account_id, limit=12)
    rows = [
        [
            InlineKeyboardButton(
                text=f"#{s['supply_id']} {s['product_name']} ({s['product_variant']}) | {s['quantity']} шт. x {rub(s['unit_cost_kop'])} ₽",
                callback_data=PoCb(a="edit_sup", v=s["supply_id"]).pack(),
            )
        ]
        for s in supplies
    ]
    rows.append([InlineKeyboardButton(text="⬅️ К закупкам", callback_data=PoCb(a="menu").pack())])
    text = (
        "<b>Правка последней поставки</b>\nВыбери поставку (можно изменить количество, цену или обнулить при ошибке):"
        if supplies
        else "Нет поставок со снимком состояния, доступных для правки."
    )
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=call.message.message_id,
    )


@router.callback_query(PoCb.filter(F.a == "edit_sup"))
async def on_po_edit_sup_pick(call: CallbackQuery, callback_data: PoCb, state: FSMContext):
    await call.answer()
    await state.update_data(edit_supply_id=callback_data.v)
    await state.set_state(PoStates.edit_sup_qty)
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        f"Правка поставки #{callback_data.v}\nВведи новое количество (или <code>0</code> чтобы отменить приход):",
        reply_markup=_back_po_kb(),
        current_msg_id=call.message.message_id,
    )


@router.message(PoStates.edit_sup_qty, F.text)
async def on_po_edit_sup_qty(
    message: Message, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    raw = message.text.strip()
    if not raw.isdigit():
        await render_ui(message.bot, message.chat.id, state, "⚠️ Введи целое число >= 0:", reply_markup=_back_po_kb())
        return
    qty = int(raw)
    data = await state.get_data()
    sup_id = int(data["edit_supply_id"])

    if qty == 0:
        try:
            res = await inv_svc.edit_last_supply(account_id, sup_id, new_qty=0)
        except ValueError as exc:
            await _render_po_menu(message.bot, message.chat.id, state, account_id, inv_svc, notice=f"⚠️ {exc}")
            return
        p = res["product"]
        await _render_po_menu(
            message.bot,
            message.chat.id,
            state,
            account_id,
            inv_svc,
            notice=f"✅ Поставка #{sup_id} обнулена. Остаток {p['name']}: {p['total_quantity']} шт. (AVCO {rub(p['average_purchase_price_kop'], 2)} ₽).",
        )
        return

    await state.update_data(edit_sup_new_qty=qty)
    await state.set_state(PoStates.edit_sup_cost)
    await render_ui(
        message.bot,
        message.chat.id,
        state,
        f"Новое количество: <b>{qty} шт.</b>\nВведи новую цену за 1 шт. (в рублях):",
        reply_markup=_back_po_kb(),
    )


@router.message(PoStates.edit_sup_cost, F.text)
async def on_po_edit_sup_cost(
    message: Message, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    raw = message.text.strip().replace(",", ".").replace(" ", "")
    try:
        cost_rub = float(raw)
        if cost_rub < 0:
            raise ValueError
    except ValueError:
        await render_ui(message.bot, message.chat.id, state, "⚠️ Введи корректную цену в рублях:", reply_markup=_back_po_kb())
        return

    data = await state.get_data()
    sup_id = int(data["edit_supply_id"])
    qty = int(data["edit_sup_new_qty"])
    try:
        res = await inv_svc.edit_last_supply(account_id, sup_id, new_qty=qty, new_unit_cost_kop=int(round(cost_rub * 100)))
    except ValueError as exc:
        await _render_po_menu(message.bot, message.chat.id, state, account_id, inv_svc, notice=f"⚠️ {exc}")
        return

    p = res["product"]
    await _render_po_menu(
        message.bot,
        message.chat.id,
        state,
        account_id,
        inv_svc,
        notice=f"✅ Поставка #{sup_id} обновлена. Остаток {p['name']}: {p['total_quantity']} шт. | AVCO: {rub(p['average_purchase_price_kop'], 2)} ₽.",
    )


@router.callback_query(PoCb.filter(F.a == "stats"))
async def on_po_stats(
    call: CallbackQuery, state: FSMContext, account_id: int, inv_svc: InventoryService
):
    await call.answer()
    rows = await inv_svc.get_seller_delivery_stats(account_id)
    if not rows:
        text = "Нет данных по поставщикам."
    else:
        lines = ["<b>Поставщики и реальные сроки доставки (без backfill):</b>\n"]
        for r in rows:
            days = f"{r['avg_real_delivery_days']:.1f} дн." if r["avg_real_delivery_days"] is not None else "н/д"
            lines.append(
                f"• <b>{html.escape(r['seller_name'])}</b>\n"
                f"  Принято: {r['received_lines']}/{r['total_lines']} | Срок: <b>{days}</b> | Сумма: {r['total_spent_rub']:,.0f} ₽"
            )
        text = "\n".join(lines)[:4000]
    await render_ui(
        call.bot, call.message.chat.id, state, text, reply_markup=_back_po_kb(), current_msg_id=call.message.message_id
    )
