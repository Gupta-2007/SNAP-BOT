import logging
from typing import Any, Awaitable, Callable, Dict
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

logger = logging.getLogger(__name__)


class OwnerMiddleware(BaseMiddleware):
    """Strictly restricts all bot updates (messages & callbacks) to OWNER_ID."""

    def __init__(self, owner_id: int) -> None:
        self.owner_id = owner_id

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user_id: int | None = None
        if isinstance(event, Message) and event.from_user:
            user_id = event.from_user.id
        elif isinstance(event, CallbackQuery) and event.from_user:
            user_id = event.from_user.id

        if user_id != self.owner_id:
            if isinstance(event, CallbackQuery):
                await event.answer("Unauthorized.", show_alert=False)
            logger.debug("Ignored unauthorized update from user_id=%s", user_id)
            return None

        return await handler(event, data)
