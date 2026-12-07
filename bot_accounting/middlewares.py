from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message, TelegramObject

from core.repositories.avito_repo import AvitoRepository


class OwnerAuthMiddleware(BaseMiddleware):
    def __init__(self, repo: AvitoRepository):
        self.repo = repo

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if not user:
            return None

        account = await self.repo.get_user_access(user.id)
        if not account or account.get("role") != "owner":
            text = "Доступ закрыт. Бот управленческого учета доступен только владельцу магазина."
            if isinstance(event, Message):
                await event.answer(text)
            elif isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
            return None

        data["account"] = account
        data["account_id"] = int(account["id"])

        try:
            return await handler(event, data)
        finally:
            if isinstance(event, Message):
                try:
                    await event.delete()
                except TelegramBadRequest:
                    pass
