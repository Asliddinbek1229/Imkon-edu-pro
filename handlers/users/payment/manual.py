from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from aiogram import F, Router, html, types
from aiogram.enums import ButtonStyle
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from data.config import ADMINS
from filters.admin import IsBotAdminFilter
from loader import bot, db
from states import PaymentReceiptState

manual_router = Router()
logger = logging.getLogger(__name__)

# "kind" — bu chek qaysi narsaga tegishli ekanini bildiradi:
#   "purchase"    — to'liq to'lov (purchases jadvali)
#   "installment" — bo'lib to'lashning 1-qismi (installment_payments jadvali)
# Bo'lib to'lashning 2/3-qismlari hozircha faqat CLICK orqali, "Mening
# sotib olganlarim" bo'limidagi mavjud oqim orqali to'lanadi.


class ManualPaymentActionCallback(CallbackData, prefix="manpay"):
    action: str  # await_receipt | cancel
    kind: str = "purchase"
    target_id: int = 0


class ManualReviewCallback(CallbackData, prefix="manrev"):
    action: str  # approve | reject
    kind: str = "purchase"
    target_id: int = 0


def format_price(price: int) -> str:
    if price <= 0:
        return "BEPUL"
    return f"{price:,}".replace(",", " ") + " so'm"


def _card_pretty(card_number: str) -> str:
    card = card_number.replace(" ", "")
    if len(card) == 16 and card.isdigit():
        return " ".join(card[index:index + 4] for index in range(0, 16, 4))
    return card_number


def _purchase_price_block(purchase) -> str:
    orig = purchase.get("original_amount") or 0
    disc = purchase.get("coupon_discount") or 0
    final = purchase.get("amount") or 0
    if disc and orig and orig != final:
        return (
            f"💰 Asl narx: <s>{format_price(orig)}</s>\n"
            f"🎟 Chegirma: <b>-{format_price(disc)}</b>\n"
            f"💰 To'lanadigan summa: <b>{format_price(final)}</b>\n"
        )
    return f"💰 To'lanadigan summa: <b>{format_price(final)}</b>\n"


def _installment_price_block(detail) -> str:
    plan_total = detail.get("plan_total", 0)
    this_amount = detail.get("amount", 0)
    payment_number = detail["payment_number"]
    total_count = detail["installments_count"]
    orig = detail.get("original_amount") or 0
    disc = detail.get("coupon_discount") or 0
    lines = []
    if disc and orig and orig != plan_total:
        lines.append(f"💰 Asl narx: <s>{format_price(orig)}</s>")
        lines.append(f"🎟 Chegirma: <b>-{format_price(disc)}</b>")
    lines.append(f"📅 Jami kurs narxi: <b>{format_price(plan_total)}</b> ({total_count} qismga bo'lingan)")
    lines.append(f"💰 Hozir to'lanadigan ({payment_number}/{total_count}-qism): <b>{format_price(this_amount)}</b>")
    return "\n".join(lines) + "\n"


def _card_block(settings: dict, payment_note: str) -> str:
    bank_line = (
        f"\n🏦 Bank: <b>{html.quote(settings['payment_bank_name'])}</b>"
        if settings["payment_bank_name"]
        else ""
    )
    return (
        "━━━━━━━━━━━━━━\n"
        f"💳 Karta: <code>{html.quote(_card_pretty(settings['payment_card_number']))}</code>\n"
        f"👤 Karta egasi: <b>{html.quote(settings['payment_card_owner'])}</b>"
        f"{bank_line}\n"
        f"📝 Izoh uchun: <code>{payment_note}</code>\n"
        "━━━━━━━━━━━━━━\n\n"
        "✅ <b>Qanday to'lash kerak?</b>\n"
        "1. Yuqoridagi kartaga aynan ko'rsatilgan summani o'tkazing.\n"
        "2. To'lov amalga oshgach, chek/screenshotni saqlang.\n"
        "3. Chekni rasm yoki PDF holida shu chatga yuboring.\n"
        "4. Admin tasdiqlagach, kurs guruhi yoki kanal linki avtomatik keladi.\n\n"
        "Muhim: boshqa kurs yoki boshqa summa uchun shu chekni yubormang."
    )


def _instruction_text_purchase(purchase, settings: dict) -> str:
    receipt_line = (
        "\n\n📎 Avvalgi chek saqlangan. Yangi screenshot yuborsangiz, "
        "eski chek o'rniga yangisi ko'rib chiqiladi."
        if purchase.get("receipt_file_id")
        else ""
    )
    payment_note = f"ImkonEdu #{purchase['id']}"
    return (
        "💳 <b>QO'LDA TO'LOV MA'LUMOTLARI</b>\n\n"
        f"📘 Kurs: <b>{html.quote(purchase['course_name'])}</b>\n"
        f"{_purchase_price_block(purchase)}"
        f"🧾 To'lov ID: <code>#{purchase['id']}</code>\n\n"
        f"{_card_block(settings, payment_note)}"
        f"{receipt_line}"
    )


def _instruction_text_installment(detail, settings: dict) -> str:
    receipt_line = (
        "\n\n📎 Avvalgi chek saqlangan. Yangi screenshot yuborsangiz, "
        "eski chek o'rniga yangisi ko'rib chiqiladi."
        if detail.get("receipt_file_id")
        else ""
    )
    payment_note = f"ImkonEdu #{detail['purchase_id']}/{detail['payment_number']}"
    return (
        "💳 <b>QO'LDA TO'LOV MA'LUMOTLARI (bo'lib to'lash)</b>\n\n"
        f"📘 Kurs: <b>{html.quote(detail['course_name'])}</b>\n"
        f"{_installment_price_block(detail)}"
        f"🧾 To'lov ID: <code>#{detail['purchase_id']}/{detail['payment_number']}</code>\n\n"
        f"{_card_block(settings, payment_note)}"
        "\nKeyingi qismlarni \"Mening sotib olganlarim\" bo'limidan to'lay olasiz."
        f"{receipt_line}"
    )


def _instruction_keyboard(kind: str, target_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📸 Chek yuboraman",
                    callback_data=ManualPaymentActionCallback(
                        action="await_receipt", kind=kind, target_id=target_id
                    ).pack(),
                    style=ButtonStyle.SUCCESS,
                ),
                InlineKeyboardButton(
                    text="❌ Bekor qilish",
                    callback_data=ManualPaymentActionCallback(
                        action="cancel", kind=kind, target_id=target_id
                    ).pack(),
                    style=ButtonStyle.DANGER,
                ),
            ],
        ]
    )


async def _settings_ready() -> tuple[bool, dict]:
    settings = await db.get_payment_settings()
    ready = bool(settings["payment_card_number"] and settings["payment_card_owner"])
    return ready, settings


NOT_READY_TEXT = (
    "⚠️ <b>Qo'lda to'lash vaqtincha mavjud emas.</b>\n\n"
    "Admin hali karta ma'lumotlarini sozlamagan. Boshqa to'lov usulini tanlang "
    "yoki admin bilan bog'laning."
)


async def render_manual_payment_instructions(chat_id: int, msg_id: int, purchase) -> None:
    """To'liq to'lov uchun karta ma'lumotlarini ko'rsatadi."""
    ready, settings = await _settings_ready()
    if not ready:
        logger.error("Qo'lda to'lash sozlanmagan | purchase_id=%s", purchase["id"])
        await bot.edit_message_text(chat_id=chat_id, message_id=msg_id, text=NOT_READY_TEXT)
        return

    await bot.edit_message_text(
        chat_id=chat_id,
        message_id=msg_id,
        text=_instruction_text_purchase(purchase, settings),
        reply_markup=_instruction_keyboard(kind="purchase", target_id=purchase["id"]),
    )


async def render_manual_installment_instructions(chat_id: int, msg_id: int, installment_payment_id: int) -> None:
    """Bo'lib to'lashning 1-qismi uchun karta ma'lumotlarini ko'rsatadi."""
    detail = await db.get_installment_payment_detail(installment_payment_id)
    if not detail:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id,
            text="⚠️ Xatolik yuz berdi. Qayta urinib ko'ring.",
        )
        return

    ready, settings = await _settings_ready()
    if not ready:
        logger.error(
            "Qo'lda to'lash sozlanmagan | installment_payment_id=%s", installment_payment_id,
        )
        await bot.edit_message_text(chat_id=chat_id, message_id=msg_id, text=NOT_READY_TEXT)
        return

    await bot.edit_message_text(
        chat_id=chat_id,
        message_id=msg_id,
        text=_instruction_text_installment(detail, settings),
        reply_markup=_instruction_keyboard(kind="installment", target_id=installment_payment_id),
    )


@manual_router.callback_query(ManualPaymentActionCallback.filter(F.action == "await_receipt"))
async def await_receipt(
    call: types.CallbackQuery, callback_data: ManualPaymentActionCallback, state: FSMContext,
):
    if callback_data.kind == "installment":
        target = await db.select_user_installment_payment(call.from_user.id, callback_data.target_id)
        if not target:
            await call.answer("To'lov topilmadi.", show_alert=True)
            return
        if target["status"] != "pending":
            await call.answer("Bu to'lov allaqachon tasdiqlangan.", show_alert=True)
            return
    else:
        target = await db.select_user_purchase(call.from_user.id, callback_data.target_id)
        if not target:
            await call.answer("Xarid topilmadi.", show_alert=True)
            return
        if target["status"] == "approved":
            await call.answer("Bu xarid allaqachon tasdiqlangan.", show_alert=True)
            return

    await state.clear()
    await state.update_data(manual_kind=callback_data.kind, manual_target_id=callback_data.target_id)
    await state.set_state(PaymentReceiptState.awaiting_receipt)
    await call.answer("Chek rasmini yuboring.")
    await call.message.answer(
        "📸 Chek screenshotini kutyapman.\n\n"
        "Rasm sifatida yuboring. Agar bank ilovasi PDF bergan bo'lsa, PDF hujjat ham qabul qilinadi."
    )


@manual_router.callback_query(ManualPaymentActionCallback.filter(F.action == "cancel"))
async def cancel_waiting(call: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await call.answer("Bekor qilindi.")
    if call.message.photo or call.message.video:
        await call.message.delete()
        return
    await call.message.edit_text("❌ To'lov jarayoni bekor qilindi.")


def _receipt_payload(message: types.Message) -> tuple[str | None, str | None]:
    if message.photo:
        return message.photo[-1].file_id, "photo"

    document = message.document
    if not document:
        return None, None

    mime_type = document.mime_type or ""
    if mime_type.startswith("image/") or mime_type == "application/pdf":
        return document.file_id, "document"
    return None, None


def _review_text_purchase(purchase) -> str:
    time_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    return (
        f"🧾 <b>YANGI TO'LOV CHEKI #{purchase['id']}</b>\n\n"
        f"👤 F.I.O: <b>{html.quote(purchase.get('full_name') or '-')}</b>\n"
        f"🆔 Telegram ID: <code>{purchase['telegram_id']}</code>\n"
        f"🔗 Username: {'@' + html.quote(purchase['username']) if purchase.get('username') else '—'}\n\n"
        f"📘 Kurs: <b>{html.quote(purchase['course_name'])}</b>\n"
        f"🆔 Kurs ID: <code>{purchase['course_id']}</code>\n"
        f"{_purchase_price_block(purchase)}"
        "📊 To'lov usuli: <b>Qo'lda to'lash</b>\n"
        f"🕐 Vaqti: {time_str}\n\n"
        "Kartaga pul tushganini tekshirib, tasdiqlang yoki rad eting."
    )


def _review_text_installment(detail) -> str:
    time_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    return (
        f"🧾 <b>YANGI TO'LOV CHEKI (bo'lib to'lash) #{detail['purchase_id']}/{detail['payment_number']}</b>\n\n"
        f"👤 F.I.O: <b>{html.quote(detail.get('full_name') or '-')}</b>\n"
        f"🆔 Telegram ID: <code>{detail['telegram_id']}</code>\n"
        f"🔗 Username: {'@' + html.quote(detail['username']) if detail.get('username') else '—'}\n\n"
        f"📘 Kurs: <b>{html.quote(detail['course_name'])}</b>\n"
        f"🆔 Kurs ID: <code>{detail['course_id']}</code>\n"
        f"{_installment_price_block(detail)}"
        "📊 To'lov usuli: <b>Qo'lda to'lash (bo'lib to'lash, 1-qism)</b>\n"
        f"🕐 Vaqti: {time_str}\n\n"
        "Kartaga pul tushganini tekshirib, tasdiqlang yoki rad eting."
    )


# Ba'zi foydalanuvchilarning maxfiylik sozlamasi (Telegram: Settings → Privacy →
# "Forwarded Messages" → hisobga havola qo'shishni taqiqlash) "tg://user?id=" turidagi
# tugmani BUTUN XABARNI rad etishga majburlaydi — bu DOIMIY xato, qayta-qayta bir xil
# tugma bilan urinish hech qachon yordam bermaydi. Shuning uchun bunday xatoda darhol
# shu tugmasiz (fallback) klaviatura bilan qayta yuboriladi.
_PRIVACY_ERROR = "BUTTON_USER_PRIVACY_RESTRICTED"


def _review_keyboard(
    kind: str, target_id: int, telegram_id: int, include_user_link: bool = True,
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text="✅ Tasdiqlash",
                callback_data=ManualReviewCallback(action="approve", kind=kind, target_id=target_id).pack(),
                style=ButtonStyle.SUCCESS,
            ),
            InlineKeyboardButton(
                text="❌ Rad etish",
                callback_data=ManualReviewCallback(action="reject", kind=kind, target_id=target_id).pack(),
                style=ButtonStyle.DANGER,
            ),
        ],
    ]
    if include_user_link:
        rows.append(
            [
                InlineKeyboardButton(
                    text="👤 Userga yozish",
                    url=f"tg://user?id={telegram_id}",
                    style=ButtonStyle.PRIMARY,
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _try_send(
    chat_id: int, text: str, markup: InlineKeyboardMarkup, receipt_file_id: str, receipt_kind: str,
) -> tuple[bool, Exception | None]:
    try:
        if receipt_kind == "photo":
            await bot.send_photo(chat_id=chat_id, photo=receipt_file_id, caption=text, reply_markup=markup)
        else:
            await bot.send_document(chat_id=chat_id, document=receipt_file_id, caption=text, reply_markup=markup)
        return True, None
    except Exception as exc:
        return False, exc


async def _send_to_one(
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup,
    fallback_markup: InlineKeyboardMarkup,
    receipt_file_id: str,
    receipt_kind: str,
) -> bool:
    """Bitta manzilga chekni yuborishga urinadi. Ikki xil xatoga chidamli:
    1) Tarmoq/vaqtinchalik xato — 2 martagacha, orasida 1 soniya kutib qayta uradi.
    2) `_PRIVACY_ERROR` — xaridorning maxfiylik sozlamasi "Userga yozish" tugmasini
       taqiqlagan bo'lsa, DARHOL o'sha tugmasiz (fallback_markup) qayta yuboradi —
       chunki bu xato qayta urinish bilan emas, faqat tugmani olib tashlash bilan
       tuzaladi."""
    for attempt in range(1, 3):
        ok, exc = await _try_send(chat_id, text, markup, receipt_file_id, receipt_kind)
        if ok:
            return True

        if exc and _PRIVACY_ERROR in str(exc):
            logger.warning(
                "'Userga yozish' tugmasi taqiqlangan (xaridor maxfiyligi) — "
                "tugmasiz qayta yuborilmoqda | chat_id=%s",
                chat_id,
            )
            ok, exc = await _try_send(chat_id, text, fallback_markup, receipt_file_id, receipt_kind)
            if ok:
                return True

        logger.warning(
            "Qo'lda to'lov chekini yuborishda xatolik | chat_id=%s | urinish=%s/2 | xato=%s",
            chat_id, attempt, exc,
        )
        if attempt < 2:
            await asyncio.sleep(1)

    return False


async def _send_review(
    text: str,
    markup: InlineKeyboardMarkup,
    fallback_markup: InlineKeyboardMarkup,
    receipt_file_id: str,
    receipt_kind: str,
    log_ref: str,
) -> int:
    settings = await db.get_payment_settings()
    group_id = settings["payment_approval_group_id"]
    targets = [group_id] if group_id else []
    fallback_targets = ADMINS if not targets else []
    sent_count = 0

    for chat_id in [*targets, *fallback_targets]:
        ok = await _send_to_one(chat_id, text, markup, fallback_markup, receipt_file_id, receipt_kind)
        if ok:
            sent_count += 1
        elif targets:
            # Asosiy manzil (tasdiqlash guruhi) butunlay ishlamadi — adminlarga
            # shaxsiy xabar sifatida ham yuborishga urinamiz, chek yo'qolib ketmasin.
            for admin_id in ADMINS:
                if await _send_to_one(admin_id, text, markup, fallback_markup, receipt_file_id, receipt_kind):
                    sent_count += 1

    if not sent_count:
        logger.error(
            "Qo'lda to'lov cheki HECH KIMGA YUBORILMADI — QO'LDA TEKSHIRISH KERAK | %s | "
            "guruh_id=%s | adminlar=%s",
            log_ref, group_id or "sozlanmagan", ADMINS,
        )

    return sent_count


@manual_router.message(PaymentReceiptState.awaiting_receipt, F.photo)
@manual_router.message(PaymentReceiptState.awaiting_receipt, F.document)
async def receive_receipt(message: types.Message, state: FSMContext):
    data = await state.get_data()
    kind = data.get("manual_kind", "purchase")
    target_id = data.get("manual_target_id")
    if not target_id:
        await state.clear()
        await message.answer("To'lov sessiyasi topilmadi. Kursni qayta tanlab, 'Qo'lda to'lash'ni bosing.")
        return

    receipt_file_id, receipt_kind = _receipt_payload(message)
    if not receipt_file_id or not receipt_kind:
        await message.answer("Chekni rasm yoki PDF hujjat shaklida yuboring.")
        return

    if kind == "installment":
        detail = await db.submit_installment_receipt(
            installment_payment_id=target_id,
            telegram_id=message.from_user.id,
            receipt_file_id=receipt_file_id,
        )
        if not detail:
            await state.clear()
            await message.answer("To'lov topilmadi yoki allaqachon tasdiqlangan. /start orqali qayta tekshiring.")
            return
        sent = await _send_review(
            _review_text_installment(detail),
            _review_keyboard("installment", detail["id"], detail["telegram_id"]),
            _review_keyboard("installment", detail["id"], detail["telegram_id"], include_user_link=False),
            detail["receipt_file_id"], receipt_kind, f"installment_payment_id={detail['id']}",
        )
        course_name, amount, ref = detail["course_name"], detail["amount"], f"{detail['purchase_id']}/{detail['payment_number']}"
    else:
        purchase = await db.submit_purchase_receipt(
            purchase_id=target_id, telegram_id=message.from_user.id, receipt_file_id=receipt_file_id,
        )
        if not purchase:
            await state.clear()
            await message.answer("Xarid topilmadi yoki allaqachon tasdiqlangan. /start orqali qayta tekshiring.")
            return
        sent = await _send_review(
            _review_text_purchase(purchase),
            _review_keyboard("purchase", purchase["id"], purchase["telegram_id"]),
            _review_keyboard("purchase", purchase["id"], purchase["telegram_id"], include_user_link=False),
            purchase["receipt_file_id"], receipt_kind, f"purchase_id={purchase['id']}",
        )
        course_name, amount, ref = purchase["course_name"], purchase["amount"], str(purchase["id"])

    await state.clear()
    if not sent:
        await message.answer(
            "⚠️ Chek saqlandi, lekin adminlarga yuborishda texnik xatolik bo'ldi. Admin bilan bog'laning."
        )
    await message.answer(
        "✅ <b>Chek qabul qilindi.</b>\n\n"
        f"📘 Kurs: <b>{html.quote(course_name)}</b>\n"
        f"💰 Summa: <b>{format_price(amount)}</b>\n"
        f"🧾 To'lov ID: <code>#{ref}</code>\n\n"
        "Admin to'lovni tekshiradi. Tasdiqlangach kurs guruhi yoki kanal linki avtomatik yuboriladi."
    )


@manual_router.message(PaymentReceiptState.awaiting_receipt)
async def receive_receipt_invalid(message: types.Message):
    await message.answer(
        "📸 Iltimos, to'lov chekini rasm sifatida yuboring.\nPDF yoki image-hujjat ham qabul qilinadi."
    )


async def _edit_review_message(call: types.CallbackQuery, text: str) -> None:
    try:
        if call.message.photo or call.message.document:
            await call.message.edit_caption(caption=text, reply_markup=None)
            return
        await call.message.edit_text(text, reply_markup=None)
    except TelegramBadRequest as error:
        if "message is not modified" in str(error):
            return
        raise


@manual_router.callback_query(ManualReviewCallback.filter(F.action == "approve"), IsBotAdminFilter(ADMINS))
async def approve_manual_payment(call: types.CallbackQuery, callback_data: ManualReviewCallback):
    admin_name = call.from_user.full_name

    if callback_data.kind == "installment":
        detail = await db.get_installment_payment_detail(callback_data.target_id)
        if not detail:
            await call.answer("To'lov topilmadi.", show_alert=True)
            return
        if detail["status"] != "pending":
            await call.answer("Allaqachon tasdiqlangan.", show_alert=True)
            return

        updated = await db.approve_installment_payment(
            installment_payment_id=detail["id"],
            approved_by=call.from_user.id,
            invite_link=detail.get("course_telegram_link"),
            note="Qo'lda to'lov tasdiqlandi.",
        )
        if not updated:
            await call.answer("Xarid allaqachon tasdiqlangan yoki topilmadi.", show_alert=True)
            return
        await call.answer("To'lov tasdiqlandi.")

        # CLICK va qo'lda to'lov uchun kursga qo'shish/bildirishnoma logikasi BIR XIL
        # bo'lishi uchun aynan CLICK tasdiqlashida ishlatiladigan funksiya qayta ishlatiladi.
        from utils.misc.payment_server import _notify_installment_approved
        await _notify_installment_approved(updated)

        await _edit_review_message(
            call,
            _review_text_installment(updated) + f"\n\n✅ <b>TASDIQLANDI</b>\nAdmin: {html.quote(admin_name)}",
        )
        return

    purchase = await db.select_purchase_by_id(callback_data.target_id)
    if not purchase:
        await call.answer("Xarid topilmadi.", show_alert=True)
        return
    if purchase["status"] == "approved":
        await call.answer("Allaqachon tasdiqlangan.", show_alert=True)
        return

    invite_link = purchase.get("invite_link") or purchase.get("course_telegram_link")
    if not invite_link:
        await call.answer("Kursda guruh/kanal linki yo'q. Avval kurs linkini kiriting.", show_alert=True)
        return

    updated = await db.approve_purchase(
        purchase_id=purchase["id"],
        approved_by=call.from_user.id,
        invite_link=invite_link,
        admin_note="Qo'lda to'lov tasdiqlandi.",
    )
    if not updated:
        await call.answer("Xarid allaqachon tasdiqlangan yoki topilmadi.", show_alert=True)
        return
    await call.answer("To'lov tasdiqlandi.")

    from utils.misc.payment_server import _notify_regular_approved
    await _notify_regular_approved(updated)

    await _edit_review_message(
        call,
        _review_text_purchase(updated) + f"\n\n✅ <b>TASDIQLANDI</b>\nAdmin: {html.quote(admin_name)}",
    )


@manual_router.callback_query(ManualReviewCallback.filter(F.action == "reject"), IsBotAdminFilter(ADMINS))
async def reject_manual_payment(call: types.CallbackQuery, callback_data: ManualReviewCallback):
    admin_name = call.from_user.full_name
    note = "Chek tasdiqlanmadi. To'lov summasi, karta yoki chek rasmini tekshirib qayta yuboring."

    if callback_data.kind == "installment":
        detail = await db.get_installment_payment_detail(callback_data.target_id)
        if not detail:
            await call.answer("To'lov topilmadi.", show_alert=True)
            return
        if detail["status"] != "pending":
            await call.answer("Tasdiqlangan to'lovni rad etib bo'lmaydi.", show_alert=True)
            return

        updated = await db.reject_installment_receipt(
            installment_payment_id=detail["id"], rejected_by=call.from_user.id, note=note,
        )
        if not updated:
            await call.answer("To'lov topilmadi.", show_alert=True)
            return
        await call.answer("Chek rad etildi.")

        try:
            await bot.send_message(
                chat_id=updated["telegram_id"],
                text=(
                    "❌ <b>To'lov cheki rad etildi.</b>\n\n"
                    f"📘 Kurs: <b>{html.quote(updated['course_name'])}</b>\n"
                    f"💰 Summa: <b>{format_price(updated['amount'])}</b>\n"
                    f"📝 Sabab: {html.quote(note)}\n\n"
                    "Yangi chek yuborish uchun kursni qaytadan tanlang."
                ),
            )
        except Exception:
            pass

        await _edit_review_message(
            call,
            _review_text_installment(updated) + f"\n\n❌ <b>RAD ETILDI</b>\nAdmin: {html.quote(admin_name)}",
        )
        return

    purchase = await db.select_purchase_by_id(callback_data.target_id)
    if not purchase:
        await call.answer("Xarid topilmadi.", show_alert=True)
        return
    if purchase["status"] == "approved":
        await call.answer("Tasdiqlangan xaridni rad etib bo'lmaydi.", show_alert=True)
        return

    updated = await db.reject_purchase(
        purchase_id=purchase["id"], rejected_by=call.from_user.id, admin_note=note,
    )
    if not updated:
        await call.answer("Xarid topilmadi.", show_alert=True)
        return
    await call.answer("To'lov rad etildi.")

    try:
        await bot.send_message(
            chat_id=updated["telegram_id"],
            text=(
                "❌ <b>To'lov rad etildi.</b>\n\n"
                f"📘 Kurs: <b>{html.quote(updated['course_name'])}</b>\n"
                f"💰 Summa: <b>{format_price(updated['amount'])}</b>\n"
                f"📝 Sabab: {html.quote(note)}\n\n"
                "Qayta sotib olish orqali to'lov ma'lumotlarini qayta olishingiz mumkin."
            ),
        )
    except Exception:
        pass

    await _edit_review_message(
        call,
        _review_text_purchase(updated) + f"\n\n❌ <b>RAD ETILDI</b>\nAdmin: {html.quote(admin_name)}",
    )


async def _resend_receipt(
    chat_id: int, text: str, markup: InlineKeyboardMarkup, fallback_markup: InlineKeyboardMarkup, receipt_file_id: str,
) -> None:
    """`/cheklar` uchun — chek turi (rasm/hujjat) bazada saqlanmagani sabab avval
    rasm, keyin hujjat sifatida sinaydi; har ikkalasida ham "Userga yozish"
    tugmasi maxfiylik sababli rad etilsa, darhol shu tugmasiz qayta yuboriladi."""
    for kind in ("photo", "document"):
        ok, exc = await _try_send(chat_id, text, markup, receipt_file_id, kind)
        if ok:
            return
        if exc and _PRIVACY_ERROR in str(exc):
            ok, _ = await _try_send(chat_id, text, fallback_markup, receipt_file_id, kind)
            if ok:
                return


@manual_router.message(Command("cheklar"), IsBotAdminFilter(ADMINS))
async def list_pending_manual_receipts(message: types.Message):
    """Xavfsizlik to'ri: guruhga/adminlarga push-xabar yuborish muvaffaqiyatsiz
    bo'lgan taqdirda ham, admin shu komanda orqali kutilayotgan BARCHA qo'lda
    to'lov cheklarini topib, to'g'ridan-to'g'ri shu yerdan tasdiqlashi/rad etishi
    mumkin — hech qanday chek "yo'qolib" ketmasligi kerak."""
    purchases = await db.get_pending_manual_purchases()
    installments = await db.get_pending_manual_installments()

    if not purchases and not installments:
        await message.answer("✅ Hozircha tasdiqlanishi kerak bo'lgan qo'lda to'lov cheki yo'q.")
        return

    await message.answer(
        f"📋 Jami <b>{len(purchases) + len(installments)}</b> ta kutilayotgan chek topildi. "
        "Har biri alohida xabar sifatida yuboriladi:"
    )

    for purchase in purchases:
        text = _review_text_purchase(purchase)
        markup = _review_keyboard("purchase", purchase["id"], purchase["telegram_id"])
        fallback_markup = _review_keyboard("purchase", purchase["id"], purchase["telegram_id"], include_user_link=False)
        await _resend_receipt(message.chat.id, text, markup, fallback_markup, purchase["receipt_file_id"])

    for detail in installments:
        text = _review_text_installment(detail)
        markup = _review_keyboard("installment", detail["id"], detail["telegram_id"])
        fallback_markup = _review_keyboard("installment", detail["id"], detail["telegram_id"], include_user_link=False)
        await _resend_receipt(message.chat.id, text, markup, fallback_markup, detail["receipt_file_id"])
