import html
from typing import Any, Callable, Dict

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from core.avito_client import AvitoAPIError, AvitoClient
from core.config import Settings
from core.repositories.avito_repo import AvitoRepository

router = Router()


class ReviewCb(CallbackData, prefix="rev"):
    action: str
    review_id: int


class CpxCb(CallbackData, prefix="cpx"):
    action: str
    item_id: int


class OpsStates(StatesGroup):
    waiting_review_reply = State()
    waiting_cpx_bid = State()


def build_client_factory(settings: Settings, cipher) -> Callable[[Dict[str, Any]], AvitoClient]:
    cache: Dict[int, AvitoClient] = {}

    def get_client(account: Dict[str, Any]) -> AvitoClient:
        acc_id = account["id"]
        if acc_id not in cache:
            cache[acc_id] = AvitoClient(
                client_id=account["avito_client_id"],
                client_secret=cipher.decrypt(account["avito_client_secret_enc"]),
                user_id=account["avito_user_id"],
            )
        return cache[acc_id]

    return get_client


@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext, account: Dict[str, Any], user_role: str):
    await state.clear()
    shop = html.escape(account.get("shop_name") or f"Shop #{account['id']}")
    await message.answer(
        f"<b>Avito Ops Bot</b> ({shop}, role: <code>{user_role}</code>)\n\n"
        f"Active monitors: incoming chats (20s) and new reviews (15m).\n\n"
        f"Commands:\n"
        f"/reviews - unanswered reviews\n"
        f"/cpx - view and edit CPX bids\n"
        f"/stats - 7-day funnel and clean ad spend\n"
        f"/cancel - cancel current input"
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Canceled.")


# ---------- REVIEWS ----------
@router.message(Command("reviews"))
async def cmd_reviews(message: Message, account_id: int, repo: AvitoRepository):
    reviews = await repo.get_unanswered_reviews(account_id, limit=10)
    if not reviews:
        await message.answer("No unanswered reviews cached.")
        return

    for r in reviews:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Reply",
                        callback_data=ReviewCb(action="reply", review_id=r["review_id"]).pack(),
                    )
                ]
            ]
        )
        text = html.escape(r["review_text"] or "(no text)")
        await message.answer(
            f"<b>Review #{r['review_id']} ({r['score']}*)</b>\n\n{text}",
            reply_markup=kb,
        )


@router.callback_query(ReviewCb.filter(F.action == "reply"))
async def on_review_reply_click(call: CallbackQuery, callback_data: ReviewCb, state: FSMContext):
    await state.set_state(OpsStates.waiting_review_reply)
    await state.update_data(review_id=callback_data.review_id)
    await call.answer()
    await call.message.answer(
        f"Send your reply text for review <code>{callback_data.review_id}</code> (or /cancel):"
    )


@router.message(OpsStates.waiting_review_reply, F.text)
async def on_review_reply_text(
    message: Message,
    state: FSMContext,
    account: Dict[str, Any],
    repo: AvitoRepository,
    get_client,
):
    data = await state.get_data()
    review_id = int(data["review_id"])
    client: AvitoClient = get_client(account)
    try:
        res = await client.reply_to_review(review_id, message.text)
        await repo.mark_review_answered(account["id"], review_id, res.get("id"))
        await state.clear()
        await message.answer(f"Reply published for review <code>{review_id}</code>.")
    except AvitoAPIError as exc:
        await message.answer(f"Avito API error: {html.escape(str(exc))}")


# ---------- CPX BIDS ----------
@router.message(Command("cpx"))
async def cmd_cpx(message: Message, account_id: int, repo: AvitoRepository):
    items = await repo.get_active_items(account_id)
    if not items:
        await message.answer("No active listings synced yet. Wait for the worker catalog sync.")
        return

    rows = [
        [
            InlineKeyboardButton(
                text=f"{it['title'][:38]}",
                callback_data=CpxCb(action="inspect", item_id=it["avito_item_id"]).pack(),
            )
        ]
        for it in items[:25]
    ]
    await message.answer(
        "Select a listing to inspect CPX bids:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(CpxCb.filter(F.action == "inspect"))
async def on_cpx_inspect(
    call: CallbackQuery,
    callback_data: CpxCb,
    account: Dict[str, Any],
    repo: AvitoRepository,
    settings: Settings,
    get_client,
):
    item_id = callback_data.item_id
    client: AvitoClient = get_client(account)
    await call.answer()
    try:
        bids = await client.get_cpx_bids(item_id)
    except AvitoAPIError as exc:
        await call.message.answer(f"CPX error for {item_id}: {html.escape(str(exc))}")
        return

    manual = bids.get("manual") or {}
    cur_rub = manual.get("bidPenny", 0) / 100
    min_rub = manual.get("minBidPenny", 0) / 100
    rec_rub = manual.get("recBidPenny", 0) / 100
    lim_rub = manual.get("limitPenny", 0) / 100
    await repo.update_item_cpx_cache(
        account["id"], item_id, manual.get("bidPenny"), manual.get("limitPenny")
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Set manual bid",
                    callback_data=CpxCb(action="set", item_id=item_id).pack(),
                ),
                InlineKeyboardButton(
                    text="Stop CPX",
                    callback_data=CpxCb(action="stop", item_id=item_id).pack(),
                ),
            ]
        ]
    )
    await call.message.answer(
        f"<b>CPX Item {item_id}</b>\n"
        f"Mode: <code>{bids.get('selectedType')}</code> | ActionType: <code>{bids.get('actionTypeID')}</code>\n"
        f"Current bid: <b>{cur_rub:.2f} RUB</b>\n"
        f"Min: {min_rub:.2f} RUB | Avito Rec: {rec_rub:.2f} RUB\n"
        f"Daily limit: {lim_rub:.2f} RUB\n"
        f"Bot safety cap: {settings.max_cpx_bid_kop / 100:.0f} RUB",
        reply_markup=kb,
    )


@router.callback_query(CpxCb.filter(F.action == "set"))
async def on_cpx_set_click(call: CallbackQuery, callback_data: CpxCb, state: FSMContext, settings: Settings):
    await state.set_state(OpsStates.waiting_cpx_bid)
    await state.update_data(item_id=callback_data.item_id)
    await call.answer()
    await call.message.answer(
        f"Enter <code>bid_rub</code> or <code>bid_rub daily_limit_rub</code> for item <code>{callback_data.item_id}</code>.\n"
        f"Whole rubles only. Max cap: {settings.max_cpx_bid_kop // 100} RUB. Example: <code>2 300</code>"
    )


@router.message(OpsStates.waiting_cpx_bid, F.text)
async def on_cpx_bid_input(
    message: Message,
    state: FSMContext,
    account: Dict[str, Any],
    repo: AvitoRepository,
    settings: Settings,
    get_client,
):
    parts = message.text.strip().split()
    if len(parts) not in (1, 2) or not all(p.isdigit() for p in parts):
        await message.answer("Use whole rubles, e.g. <code>2</code> or <code>2 300</code>.")
        return

    bid_kop = int(parts[0]) * 100
    limit_kop = int(parts[1]) * 100 if len(parts) == 2 else settings.default_daily_limit_kop
    data = await state.get_data()
    item_id = int(data["item_id"])
    client: AvitoClient = get_client(account)

    try:
        await client.set_cpx_manual_bid(
            item_id=item_id,
            bid_kop=bid_kop,
            max_bid_kop=settings.max_cpx_bid_kop,
            daily_limit_kop=limit_kop,
        )
        await repo.update_item_cpx_cache(account["id"], item_id, bid_kop, limit_kop)
        await state.clear()
        await message.answer(
            f"Updated CPX for <code>{item_id}</code>: bid <b>{bid_kop // 100} RUB</b>, "
            f"daily limit <b>{limit_kop // 100} RUB</b>."
        )
    except (ValueError, AvitoAPIError) as exc:
        await message.answer(f"Rejected: {html.escape(str(exc))}")


@router.callback_query(CpxCb.filter(F.action == "stop"))
async def on_cpx_stop(
    call: CallbackQuery, callback_data: CpxCb, account: Dict[str, Any], repo: AvitoRepository, get_client
):
    client: AvitoClient = get_client(account)
    await call.answer()
    try:
        res = await client.remove_cpx_promo(callback_data.item_id)
        await repo.update_item_cpx_cache(account["id"], callback_data.item_id, 0, 0)
        await call.message.answer(f"CPX stopped for <code>{callback_data.item_id}</code>: {html.escape(str(res))}")
    except AvitoAPIError as exc:
        await call.message.answer(f"Error: {html.escape(str(exc))}")


# ---------- QUICK FUNNEL STATS ----------
@router.message(Command("stats"))
async def cmd_stats(message: Message, account_id: int, repo: AvitoRepository):
    rows = await repo.get_recent_funnel_summary(account_id, days=7)
    if not rows:
        await message.answer("No stats/v2 rows synced yet.")
        return

    lines = ["<b>Avito Funnel (last 7 days, clean ad spend)</b>\n"]
    for r in rows:
        ad_rub = r["clean_ad_spend_kop"] / 100
        cpl = ad_rub / r["contacts"] if r["contacts"] else 0.0
        ctr = (r["views"] / r["impressions"] * 100) if r["impressions"] else 0.0
        lines.append(
            f"<b>{html.escape(r['title'][:36])}</b>\n"
            f"  Views: {r['views']} (CTR {ctr:.1f}%) | Contacts: {r['contacts']} | Orders: {r['ordered_items']}\n"
            f"  Ad spend: {ad_rub:.0f} RUB | CPL: {cpl:.0f} RUB"
        )
    await message.answer("\n".join(lines))