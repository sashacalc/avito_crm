from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from core.repositories.avito_repo import AvitoRepository


class AvitoAuthMiddleware(BaseMiddleware):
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
        if not account:
            text = "Access denied. Ask the shop owner to add your Telegram ID to account_users."
            if isinstance(event, Message):
                await event.answer(text)
            elif isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
            return None

        data["account"] = account
        data["account_id"] = account["id"]
        data["user_role"] = account["role"]
        return await handler(event, data)