"""Main entrypoint for the personal Telegram media downloader bot."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from aiogram import Bot, Dispatcher, F

from config import MAX_UPLOAD_MB, MTPROTO_ENABLED, load_bot_credentials
from handlers import cancel_all_active_jobs, job_cleanup_loop, router
from uploader import close_uploader

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def main() -> None:
    """Initialize bot, enforce single-user access filter, and start polling."""
    bot_token, allowed_user_id = load_bot_credentials()

    bot = Bot(token=bot_token)
    dp = Dispatcher()

    # Strictly ignore all updates from anyone except the authorized user.
    dp.message.filter(F.from_user.id == allowed_user_id)
    dp.callback_query.filter(F.from_user.id == allowed_user_id)
    dp.include_router(router)

    cleanup_task = asyncio.create_task(job_cleanup_loop())
    logger.info(
        "Starting bot polling for allowed_user_id=%s (mtproto_large_uploads=%s, max_upload_mb=%.1f)",
        allowed_user_id,
        MTPROTO_ENABLED,
        MAX_UPLOAD_MB,
    )

    try:
        await dp.start_polling(bot)
    finally:
        cleanup_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cleanup_task
        await cancel_all_active_jobs()
        await close_uploader()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
