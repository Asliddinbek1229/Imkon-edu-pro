from __future__ import annotations

import logging

from loader import bot, db

logger = logging.getLogger(__name__)

_SEND_MAP = {
    "video": "send_video",
    "photo": "send_photo",
    "audio": "send_audio",
}


async def deliver_course_gifts(telegram_id: int, course_id: int) -> None:
    """Kurs sotib olingandan/tasdiqlangandan so'ng biriktirilgan sovg'alarni yuboradi."""
    course = await db.select_course(course_id)
    if not course or not course.get("gift_enabled"):
        return

    gifts = await db.list_course_gifts(course_id, only_active=True)
    if not gifts:
        return

    try:
        await bot.send_message(telegram_id, "🎁 <b>Sizga qo'shimcha sovg'alar tayyor!</b>")
    except Exception as exc:
        logger.warning("Gift intro message failed tg_id=%s: %s", telegram_id, exc)
        return

    for gift in gifts:
        try:
            caption = f"🎁 {gift['title']}"
            if gift.get("description"):
                caption += f"\n{gift['description']}"
            method_name = _SEND_MAP.get(gift["file_type"], "send_document")
            sender = getattr(bot, method_name)
            await sender(telegram_id, gift["file_id"], caption=caption)
        except Exception as exc:
            logger.warning(
                "Gift delivery failed gift_id=%s tg_id=%s: %s", gift.get("id"), telegram_id, exc
            )
