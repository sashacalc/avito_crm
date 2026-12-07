import html
from datetime import datetime
from typing import Any, Dict, Optional

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_accounting.callbacks import ExpCb, SetCb
from bot_accounting.ui import back_home_row, render_main_menu, render_ui, reset_flow
from core.services.analytics_service import AnalyticsService
from core.services.export_service import ExportService
from core.services.sales_service import SalesService

router = Router()


class SetStates(StatesGroup):
    add_manager = State()


async def _render_settings(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    account_id: int,
    sales_svc: SalesService,
    notice: str = "",
    current_msg_id: Optional[int] = None,
) -> None:
    await reset_flow(state)
    cfg = await sales_svc.get_account_settings(account_id)
    users = await sales_svc.get_account_users(account_id)

    ser_txt = "ВКЛ" if cfg["serial_number_tracking"] else "ВЫКЛ"

    lines = []
    if notice:
        lines.append(notice + "\n")
    lines.append("<b>Настройки магазина</b>\n")
    lines.append(f"• Учет серийных номеров: <b>{ser_txt}</b>\n")
    lines.append("<b>Доступы к магазину:</b>")
    for u in users:
        uname = f" @{u['username']}" if u.get("username") else ""
        lines.append(f"• <code>{u['telegram_id']}</code>{html.escape(uname)} ({u['role']})")
    lines.append("\n<i>Менеджеры получают доступ только к Боту 2 (чаты/отзывы/CPX), без доступа к финансам.</i>")

    rows = [
        [
            InlineKeyboardButton(
                text=f"Серийники: {ser_txt}", callback_data=SetCb(a="toggle", v="serial").pack()
            )
        ],
        [InlineKeyboardButton(text="➕ Добавить менеджера (Бот 2)", callback_data=SetCb(a="add_mgr").pack())],
    ]
    for u in users:
        if u["role"] == "manager":
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🗑 Удалить менеджера {u['telegram_id']}",
                        callback_data=SetCb(a="del_mgr", v=str(u["telegram_id"])).pack(),
                    )
                ]
            )
    rows.append(back_home_row())

    await render_ui(
        bot,
        chat_id,
        state,
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        current_msg_id=current_msg_id,
    )


@router.callback_query(SetCb.filter(F.a == "menu"))
async def on_settings_menu(
    call: CallbackQuery, state: FSMContext, account_id: int, sales_svc: SalesService
):
    await call.answer()
    await _render_settings(
        call.bot, call.message.chat.id, state, account_id, sales_svc, current_msg_id=call.message.message_id
    )


@router.callback_query(SetCb.filter(F.a == "toggle"))
async def on_settings_toggle(
    call: CallbackQuery, callback_data: SetCb, state: FSMContext, account_id: int, sales_svc: SalesService
):
    if callback_data.v == "serial":
        await sales_svc.toggle_setting(account_id, "serial_number_tracking")
    await call.answer("Обновлено")
    await _render_settings(
        call.bot, call.message.chat.id, state, account_id, sales_svc, current_msg_id=call.message.message_id
    )


@router.callback_query(SetCb.filter(F.a == "add_mgr"))
async def on_add_mgr_click(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(SetStates.add_manager)
    await render_ui(
        call.bot,
        call.message.chat.id,
        state,
        "Введи Telegram ID менеджера (можно с username через пробел, например <code>123456789 ivan</code>):",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data=SetCb(a="menu").pack())]]
        ),
        current_msg_id=call.message.message_id,
    )


@router.message(SetStates.add_manager, F.text)
async def on_add_mgr_input(
    message: Message, state: FSMContext, account_id: int, sales_svc: SalesService
):
    parts = message.text.strip().split()
    if not parts or not parts[0].isdigit():
        await render_ui(
            message.bot,
            message.chat.id,
            state,
            "⚠️ Первым значением должен быть числовой Telegram ID. Попробуй снова:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data=SetCb(a="menu").pack())]]
            ),
        )
        return

    tg_id = int(parts[0])
    uname = parts[1].lstrip("@") if len(parts) > 1 else None
    try:
        await sales_svc.add_manager(account_id, tg_id, uname)
    except ValueError as exc:
        await _render_settings(message.bot, message.chat.id, state, account_id, sales_svc, notice=f"⚠️ {exc}")
        return

    await _render_settings(
        message.bot,
        message.chat.id,
        state,
        account_id,
        sales_svc,
        notice=f"✅ Менеджер <code>{tg_id}</code> добавлен (доступ к Боту 2).",
    )


@router.callback_query(SetCb.filter(F.a == "del_mgr"))
async def on_del_mgr(
    call: CallbackQuery, callback_data: SetCb, state: FSMContext, account_id: int, sales_svc: SalesService
):
    await sales_svc.remove_manager(account_id, int(callback_data.v))
    await call.answer("Удален")
    await _render_settings(
        call.bot,
        call.message.chat.id,
        state,
        account_id,
        sales_svc,
        notice=f"🗑 Менеджер <code>{callback_data.v}</code> удален.",
        current_msg_id=call.message.message_id,
    )


# ---------- EXCEL EXPORT ----------
@router.callback_query(ExpCb.filter(F.a == "xlsx"))
async def on_export_xlsx(
    call: CallbackQuery,
    state: FSMContext,
    account_id: int,
    account: Dict[str, Any],
    export_svc: ExportService,
    an_svc: AnalyticsService,
):
    await call.answer("Собираю отчет...")
    xlsx_bytes = await export_svc.build_account_xlsx(account_id)
    fname = f"crm_report_{datetime.now().strftime('%Y-%m-%d_%H%M')}.xlsx"

    old_id = call.message.message_id
    await call.bot.send_document(
        chat_id=call.message.chat.id,
        document=BufferedInputFile(xlsx_bytes, filename=fname),
        caption="Отчет CRM (Сводка P&L с формулами, Склад, Продажи, Закупки).",
    )
    try:
        await call.bot.delete_message(chat_id=call.message.chat.id, message_id=old_id)
    except Exception:
        pass

    await state.clear()
    await render_main_menu(
        call.bot,
        call.message.chat.id,
        state,
        account,
        an_svc,
        force_new=True,
    )
