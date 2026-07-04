from __future__ import annotations

import math
from math import ceil

from aiogram import F, Router, html, types
from aiogram.enums import ButtonStyle
from aiogram.filters import StateFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

from handlers.users.payment.main import NextInstallmentCallback
from handlers.users.purchases.main import MyPurchaseDetailCallback, MyPurchasesPageCallback
from loader import bot, db
from states import CouponState
from utils.misc.api.course_payment import check_order_status, create_course_payment
from utils.payments.registry import MANUAL_METHOD

router = Router()

COURSES_PER_PAGE = 5
CATALOG_BUTTON_TEXT = "📚 Kurslar katalogi"
TELEGRAM_CAPTION_LIMIT = 1024


class CatalogPageCallback(CallbackData, prefix="cat_page"):
    page: int


class CatalogDetailCallback(CallbackData, prefix="cat_detail"):
    course_id: int
    page: int


class CatalogActionCallback(CallbackData, prefix="cat_action"):
    action: str  # menu | cancel | buy | free_join
    page: int = 1
    course_id: int = 0


class BuyFlowCallback(CallbackData, prefix="buyf"):
    # coupon_enter | coupon_skip | plan_full | plan_inst2 | plan_inst3 (reja tanlash) |
    # pay_full | pay_inst2 | pay_inst3 (CLICK, o'zgarmagan) | pay_manual (qo'lda) | cancel
    action: str
    course_id: int
    coupon_id: int = 0
    page: int = 1
    count: int = 0  # pay_manual uchun: 0 = to'liq, 2/3 = bo'lib to'lash oy soni


def format_price(price: int) -> str:
    if price <= 0:
        return "BEPUL"
    return f"{price:,}".replace(",", " ") + " so'm"


def fit_caption(text: str) -> str:
    if len(text) <= TELEGRAM_CAPTION_LIMIT:
        return text
    suffix = "\n\n…\nTo'liq tavsif uchun admin bilan bog'laning."
    return text[: TELEGRAM_CAPTION_LIMIT - len(suffix)].rstrip() + suffix


async def _sync_pending_purchase(active: dict) -> dict:
    """Webhook kelmagan bo'lsa ham, Django'dan haqiqiy holatni tekshirib lokal bazani yangilaydi."""
    if active["status"] != "pending":
        return active

    if active.get("is_installment"):
        plan = await db.get_installment_plan_by_purchase(active["id"])
        if not plan:
            return active
        next_payment = await db.get_next_pending_installment(plan["id"])
        if not next_payment or not next_payment.get("click_order_id"):
            return active
        order_data = await check_order_status(next_payment["click_order_id"])
        if order_data and order_data.get("paid"):
            await db.approve_installment_by_click(
                click_order_id=next_payment["click_order_id"],
                invite_link=order_data.get("course_link") or None,
            )
        else:
            return active
    else:
        if not active.get("click_order_id"):
            return active
        order_data = await check_order_status(active["click_order_id"])
        if not (order_data and order_data.get("paid")):
            return active
        await db.approve_click_purchase(
            click_order_id=active["click_order_id"],
            invite_link=order_data.get("course_link") or None,
        )

    return await db.select_purchase_by_id(active["id"])


async def _get_installment_continuation(purchase_id: int) -> dict | None:
    plan = await db.get_installment_plan_by_purchase(purchase_id)
    if not plan:
        return None
    payments = await db.get_installment_payments(plan["id"])
    pending = [p for p in payments if p["status"] == "pending"]
    if not pending:
        return None
    nxt = pending[0]
    return {
        "plan_id": plan["id"],
        "purchase_id": purchase_id,
        "next_amount": nxt["amount"],
        "payment_number": nxt["payment_number"],
        "total_count": plan["installments_count"],
        "due_date": nxt.get("due_date"),
        "click_order_id": nxt.get("click_order_id"),
    }


def course_catalog_text(courses: list, page: int, total: int) -> str:
    if not courses:
        return (
            "💎 <b>IMKON-EDU PRO KURSLAR</b>\n\n"
            "Hozircha faol kurslar mavjud emas.\n"
            "Keyinroq qayta tekshirib ko'ring."
        )

    total_pages = max(ceil(total / COURSES_PER_PAGE), 1)
    lines = [
        "💎 <b>IMKON-EDU PRO KURSLAR</b>",
        "Saralangan video kurslar",
        "",
        f"📄 Sahifa: <b>{page}/{total_pages}</b>",
        "",
    ]
    for index, course in enumerate(courses, start=1):
        status = "🎁" if course["price"] <= 0 else "💎"
        lines.append(f"{index}. {status} <b>{html.quote(course['name'])}</b>")

    lines.extend(
        [
            "",
            "Kurs haqida premium taqdimotni ko'rish uchun raqamni tanlang.",
        ]
    )
    return "\n".join(lines)


def catalog_keyboard(courses: list, page: int, total: int) -> InlineKeyboardMarkup:
    total_pages = max(ceil(total / COURSES_PER_PAGE), 1)
    rows: list[list[InlineKeyboardButton]] = []

    if courses:
        rows.append(
            [
                InlineKeyboardButton(
                    text=str(index),
                    callback_data=CatalogDetailCallback(course_id=course["id"], page=page).pack(),
                    style=ButtonStyle.PRIMARY,
                )
                for index, course in enumerate(courses, start=1)
            ]
        )

    nav_row: list[InlineKeyboardButton] = []
    if page > 1:
        nav_row.append(
            InlineKeyboardButton(
                text="⬅️ Oldingi",
                callback_data=CatalogPageCallback(page=page - 1).pack(),
                style=ButtonStyle.PRIMARY,
            )
        )
    if page < total_pages:
        nav_row.append(
            InlineKeyboardButton(
                text="Keyingi ➡️",
                callback_data=CatalogPageCallback(page=page + 1).pack(),
                style=ButtonStyle.PRIMARY,
            )
        )
    if nav_row:
        rows.append(nav_row)

    rows.append(
        [
            InlineKeyboardButton(
                text="🏠 Asosiy menyu",
                callback_data=CatalogActionCallback(action="menu").pack(),
                style=ButtonStyle.SUCCESS,
            ),
            InlineKeyboardButton(
                text="❌ Bekor qilish",
                callback_data=CatalogActionCallback(action="cancel").pack(),
                style=ButtonStyle.DANGER,
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def course_detail_text(course) -> str:
    includes = course["includes"] or "Video darslar, chizmalar, testlar va tahlillar"
    target_exam = course["target_exam"] or "DTM, Milliy Sertifikat, Attestatsiya"
    duration = course["duration"] or "Admin tomonidan belgilanadi"
    price_badge = "🎁 <b>BEPUL KURS</b>" if course["price"] <= 0 else "💎 <b>PREMIUM KURS</b>"
    price_line = f"💰 Narx: <b>{format_price(course['price'])}</b>\n" if course["show_price"] else ""

    return (
        "✨ <b>IMKON-EDU PRO</b>\n"
        f"{price_badge}\n\n"
        f"📘 <b>{html.quote(course['name'])}</b>\n"
        f"👨‍🏫 <b>Muallif:</b> {html.quote(course['author'])}\n\n"
        "━━━━━━━━━━━━━━\n"
        "📌 <b>Kurs paketi</b>\n"
        f"{price_line}"
        f"🎬 Video: <b>{course['video_count']} ta dars</b>\n"
        f"⏱ Davomiylik: <b>{html.quote(duration)}</b>\n"
        f"♾ Kirish: <b>{html.quote(course['access_type'])}</b>\n\n"
        "🎯 <b>Imtihonlar</b>\n"
        f"{html.quote(target_exam)}\n\n"
        "✨ <b>Ichida nimalar bor</b>\n"
        f"{html.quote(includes)}\n\n"
        "📝 <b>Tavsif</b>\n"
        f"{html.quote(course['description'])}\n\n"
        "⚡️ Joyingizni band qilish uchun pastdagi tugmani bosing."
    )


def course_detail_keyboard(
    course,
    page: int,
    pending_purchase=None,
    has_approved=False,
    installment_continuation: dict | None = None,
) -> InlineKeyboardMarkup:
    course_id = course["id"]
    show_free = course["show_free_button"] and bool(course["free_telegram_link"])
    show_paid = course["show_paid_button"] and course["price"] > 0

    action_rows: list[list[InlineKeyboardButton]] = []

    if show_free:
        action_rows.append([
            InlineKeyboardButton(
                text="🎁 Bepul kirish",
                callback_data=CatalogActionCallback(action="free_join", course_id=course_id, page=page).pack(),
                style=ButtonStyle.SUCCESS,
            )
        ])

    if show_paid and not has_approved:
        if installment_continuation:
            nxt_num = installment_continuation["payment_number"]
            total = installment_continuation["total_count"]
            nxt_amount = format_price(installment_continuation["next_amount"])
            due = installment_continuation.get("due_date")
            due_str = f" · {due.strftime('%d.%m.%Y')}" if due else ""
            action_rows.append([
                InlineKeyboardButton(
                    text=f"⚡ {nxt_num}/{total}-to'lov: {nxt_amount}{due_str}",
                    callback_data=NextInstallmentCallback(
                        plan_id=installment_continuation["plan_id"],
                        purchase_id=installment_continuation["purchase_id"],
                    ).pack(),
                    style=ButtonStyle.PRIMARY,
                )
            ])
        elif pending_purchase:
            action_rows.append([
                InlineKeyboardButton(
                    text="⚡ To'lovni davom ettirish",
                    callback_data=CatalogActionCallback(action="buy", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.PRIMARY,
                )
            ])
        elif course["show_price"]:
            action_rows.append([
                InlineKeyboardButton(
                    text=f"💎 {format_price(course['price'])} | Sotib olish",
                    callback_data=CatalogActionCallback(action="buy", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.SUCCESS,
                )
            ])
        else:
            action_rows.append([
                InlineKeyboardButton(
                    text="💎 Sotib olish",
                    callback_data=CatalogActionCallback(action="buy", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.SUCCESS,
                )
            ])

    if not show_free and not show_paid and course["price"] <= 0:
        # Narxi 0, show_free_button o'chirilgan — eski bepul olish xatti-harakati
        action_rows.append([
            InlineKeyboardButton(
                text="🎁 Bepul olish",
                callback_data=CatalogActionCallback(action="buy", course_id=course_id, page=page).pack(),
                style=ButtonStyle.SUCCESS,
            )
        ])

    return InlineKeyboardMarkup(
        inline_keyboard=[
            *action_rows,
            [
                InlineKeyboardButton(
                    text="📋 Kurs nomini nusxalash",
                    copy_text=CopyTextButton(text=course["name"][:256]),
                    style=ButtonStyle.PRIMARY,
                )
            ],
            [
                InlineKeyboardButton(
                    text="↩️ Orqaga",
                    callback_data=CatalogPageCallback(page=page).pack(),
                    style=ButtonStyle.PRIMARY,
                ),
                InlineKeyboardButton(
                    text="❌ Bekor qilish",
                    callback_data=CatalogActionCallback(action="cancel").pack(),
                    style=ButtonStyle.DANGER,
                ),
            ],
        ]
    )


async def render_catalog(message: types.Message, page: int = 1) -> None:
    total = await db.count_active_courses()
    total_pages = max(ceil(total / COURSES_PER_PAGE), 1)
    page = min(max(page, 1), total_pages)
    offset = (page - 1) * COURSES_PER_PAGE
    courses = await db.select_active_courses_page(limit=COURSES_PER_PAGE, offset=offset)

    await message.answer(
        course_catalog_text(courses=courses, page=page, total=total),
        reply_markup=catalog_keyboard(courses=courses, page=page, total=total),
    )


async def edit_or_send_catalog(call: types.CallbackQuery, page: int = 1, answer: bool = True) -> None:
    total = await db.count_active_courses()
    total_pages = max(ceil(total / COURSES_PER_PAGE), 1)
    page = min(max(page, 1), total_pages)
    offset = (page - 1) * COURSES_PER_PAGE
    courses = await db.select_active_courses_page(limit=COURSES_PER_PAGE, offset=offset)
    text = course_catalog_text(courses=courses, page=page, total=total)
    markup = catalog_keyboard(courses=courses, page=page, total=total)

    if answer:
        await call.answer()
    if call.message.photo or call.message.video:
        await call.message.delete()
        await call.message.answer(text, reply_markup=markup)
        return
    await call.message.edit_text(text, reply_markup=markup)


async def render_course_detail(call: types.CallbackQuery, course_id: int, page: int) -> None:
    course = await db.select_course(course_id)
    if not course or not course["is_active"]:
        await call.answer("Kurs topilmadi yoki vaqtincha yopilgan.", show_alert=True)
        await edit_or_send_catalog(call, page=page, answer=False)
        return

    await call.answer()
    text = course_detail_text(course)

    pending_purchase = None
    has_approved = False
    installment_continuation = None

    if course["price"] > 0:
        user = await db.select_user(telegram_id=call.from_user.id)
        if user:
            active = await db.select_active_purchase_for_course(user["id"], course["id"], purchase_type="paid")
            if active is not None and active["status"] == "pending":
                active = await _sync_pending_purchase(active)
            if active is None:
                pass  # Xarid yo'q — oddiy "Sotib olish" tugmasi
            elif active["status"] == "approved":
                if active.get("is_installment"):
                    installment_continuation = await _get_installment_continuation(active["id"])
                    if installment_continuation is None:
                        has_approved = True  # Barcha bo'limlar to'langan
                else:
                    has_approved = True
            elif active["status"] == "pending":
                if active.get("is_installment"):
                    installment_continuation = await _get_installment_continuation(active["id"])
                else:
                    pending_purchase = active

    markup = course_detail_keyboard(
        course=course,
        page=page,
        pending_purchase=pending_purchase,
        has_approved=has_approved,
        installment_continuation=installment_continuation,
    )
    caption = fit_caption(text)

    if course.get("video_file_id"):
        if call.message.video:
            await call.message.edit_caption(caption=caption, reply_markup=markup)
            return
        await call.message.delete()
        await call.message.answer_video(
            video=course["video_file_id"], caption=caption, reply_markup=markup
        )
        return

    if course["thumbnail"]:
        if call.message.photo:
            await call.message.edit_caption(caption=caption, reply_markup=markup)
            return
        await call.message.delete()
        await call.message.answer_photo(photo=course["thumbnail"], caption=caption, reply_markup=markup)
        return

    if call.message.photo or call.message.video:
        await call.message.delete()
        await call.message.answer(text, reply_markup=markup)
        return
    await call.message.edit_text(text, reply_markup=markup)


@router.message(F.text == CATALOG_BUTTON_TEXT)
async def show_catalog(message: types.Message):
    await render_catalog(message=message, page=1)


@router.callback_query(CatalogPageCallback.filter())
async def paginate_catalog(call: types.CallbackQuery, callback_data: CatalogPageCallback):
    await edit_or_send_catalog(call=call, page=callback_data.page)


@router.callback_query(CatalogDetailCallback.filter())
async def show_course_detail(call: types.CallbackQuery, callback_data: CatalogDetailCallback):
    await render_course_detail(
        call=call,
        course_id=callback_data.course_id,
        page=callback_data.page,
    )


@router.callback_query(CatalogActionCallback.filter(F.action == "menu"))
async def catalog_back_to_menu(call: types.CallbackQuery):
    await call.answer("Asosiy menyu ochiq.")
    await call.message.delete()


@router.callback_query(CatalogActionCallback.filter(F.action == "cancel"))
async def catalog_cancel(call: types.CallbackQuery):
    await call.answer("Bekor qilindi.")
    await call.message.delete()


@router.callback_query(CatalogActionCallback.filter(F.action == "free_join"))
async def catalog_free_join(call: types.CallbackQuery, callback_data: CatalogActionCallback):
    course = await db.select_course(callback_data.course_id)
    if not course or not course["is_active"]:
        await call.answer("Kurs topilmadi yoki vaqtincha yopilgan.", show_alert=True)
        return
    if not course["show_free_button"] or not course["free_telegram_link"]:
        await call.answer("Bepul kirish hozir mavjud emas.", show_alert=True)
        return

    purchase = await db.create_free_purchase(call.from_user.id, course["id"])
    if not purchase:
        await call.answer("Avval ro'yxatdan o'ting: /start", show_alert=True)
        return

    access_link = purchase["invite_link"] or course["free_telegram_link"]
    text = (
        "🎁 <b>Bepul kirish tasdiqlandi!</b>\n\n"
        f"📘 Kurs: <b>{html.quote(course['name'])}</b>\n\n"
        "Pastdagi tugmani bosib bepul kanalga kirish mumkin."
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔗 Bepul kanalga kirish",
                    url=access_link,
                    style=ButtonStyle.SUCCESS,
                )
            ],
            [
                InlineKeyboardButton(
                    text="📚 Katalogga qaytish",
                    callback_data=CatalogPageCallback(page=callback_data.page).pack(),
                    style=ButtonStyle.PRIMARY,
                )
            ],
        ]
    )
    await call.answer("Bepul kirish linki yuborildi.")
    if call.message.photo or call.message.video:
        await call.message.delete()
        await call.message.answer(text, reply_markup=markup)
        return
    await call.message.edit_text(text, reply_markup=markup)


def _coupon_keyboard(course_id: int, page: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎟 Kupon kodim bor",
                    callback_data=BuyFlowCallback(action="coupon_enter", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.PRIMARY,
                )
            ],
            [
                InlineKeyboardButton(
                    text="⏭️ Kuponsiz davom etish",
                    callback_data=BuyFlowCallback(action="coupon_skip", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.SUCCESS,
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ Bekor qilish",
                    callback_data=BuyFlowCallback(action="cancel", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.DANGER,
                )
            ],
        ]
    )


def _plan_keyboard(course, discounted_price: int, coupon_id: int, page: int) -> InlineKeyboardMarkup:
    """1-ekran: to'lov REJASINI tanlash (to'liq / 2 oyga / 3 oyga).
    Kanal (CLICK/Qo'lda) bu bosqichda hali so'ralmaydi — u reja tanlangandan
    keyin `_method_keyboard()` orqali ko'rsatiladi."""
    course_id = course["id"]
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=f"💳 To'liq to'lash – {format_price(discounted_price)}",
                callback_data=BuyFlowCallback(
                    action="plan_full", course_id=course_id, coupon_id=coupon_id, page=page
                ).pack(),
                style=ButtonStyle.SUCCESS,
            )
        ]
    ]
    if course.get("installment_available"):
        inst2 = math.ceil(discounted_price / 2)
        inst3 = math.ceil(discounted_price / 3)
        rows.append([
            InlineKeyboardButton(
                text=f"📅 2 oyga – {format_price(inst2)} × 2",
                callback_data=BuyFlowCallback(
                    action="plan_inst2", course_id=course_id, coupon_id=coupon_id, page=page
                ).pack(),
                style=ButtonStyle.PRIMARY,
            )
        ])
        rows.append([
            InlineKeyboardButton(
                text=f"📅 3 oyga – {format_price(inst3)} × 3",
                callback_data=BuyFlowCallback(
                    action="plan_inst3", course_id=course_id, coupon_id=coupon_id, page=page
                ).pack(),
                style=ButtonStyle.PRIMARY,
            )
        ])
    rows.append([
        InlineKeyboardButton(
            text="❌ Bekor qilish",
            callback_data=BuyFlowCallback(action="cancel", course_id=course_id, page=page).pack(),
            style=ButtonStyle.DANGER,
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _method_keyboard(
    course_id: int, coupon_id: int, page: int, count: int, manual_enabled: bool = True,
) -> InlineKeyboardMarkup:
    """2-ekran: reja tanlangandan keyin to'lov KANALINI tanlash (CLICK / Qo'lda).
    CLICK tugmasi mavjud `pay_full`/`pay_inst2`/`pay_inst3` action'larini ishlatadi —
    shu orqali eski, o'zgarmagan handlerlar (buy_pay_full/buy_pay_installment) chaqiriladi.
    `manual_enabled` — admin panel → To'lov sozlamalaridagi yoqish/o'chirish tugmasi."""
    click_action = "pay_full" if count == 0 else f"pay_inst{count}"
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text="💳 CLICK orqali to'lash",
                callback_data=BuyFlowCallback(
                    action=click_action, course_id=course_id, coupon_id=coupon_id, page=page
                ).pack(),
                style=ButtonStyle.SUCCESS,
            )
        ]
    ]
    if manual_enabled:
        rows.append(
            [
                InlineKeyboardButton(
                    text=MANUAL_METHOD.label,
                    callback_data=BuyFlowCallback(
                        action=MANUAL_METHOD.action, course_id=course_id, coupon_id=coupon_id,
                        page=page, count=count,
                    ).pack(),
                    style=MANUAL_METHOD.style,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="❌ Bekor qilish",
                callback_data=BuyFlowCallback(action="cancel", course_id=course_id, page=page).pack(),
                style=ButtonStyle.DANGER,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _send_or_edit(call: types.CallbackQuery, text: str, markup=None) -> types.Message:
    if call.message.photo or call.message.video:
        await call.message.delete()
        return await call.message.answer(text, reply_markup=markup)
    await call.message.edit_text(text, reply_markup=markup)
    return call.message


async def _show_payment_methods(chat_id: int, msg_id: int, course, discounted_price: int, coupon, page: int):
    original = course["price"]
    course_line = f"📚 <b>{html.quote(course['name'])}</b>"
    if coupon:
        discount_display = (
            f"{coupon['discount_percent']}%"
            if coupon["discount_percent"]
            else format_price(coupon["discount_amount"])
        )
        price_line = (
            f"\n💰 Narx: <s>{format_price(original)}</s> → <b>{format_price(discounted_price)}</b>"
            f"\n🎟 Kupon chegirmasi: <b>-{discount_display}</b>"
        )
    else:
        price_line = f"\n💰 Narx: <b>{format_price(discounted_price)}</b>"
    coupon_id = coupon["id"] if coupon else 0
    text = (
        "💳 <b>TO'LOV REJASINI TANLANG</b>\n\n"
        f"{course_line}"
        f"{price_line}\n\n"
        "Qanday to'lashni xohlaysiz?"
    )
    markup = _plan_keyboard(course, discounted_price, coupon_id, page)
    await bot.edit_message_text(chat_id=chat_id, message_id=msg_id, text=text, reply_markup=markup)


@router.callback_query(BuyFlowCallback.filter(F.action.in_({"plan_full", "plan_inst2", "plan_inst3"})))
async def buy_choose_method(call: types.CallbackQuery, callback_data: BuyFlowCallback, state: FSMContext):
    """2-ekran: reja (to'liq/2oy/3oy) tanlangandan keyin to'lov kanalini (CLICK/Qo'lda) so'raydi."""
    await call.answer()
    data = await state.get_data()
    course = await db.select_course(callback_data.course_id)
    if not course:
        return

    count = 0 if callback_data.action == "plan_full" else int(callback_data.action[-1])
    discounted = data.get("buy_discounted_price", course["price"])

    if count == 0:
        plan_line = f"💳 To'liq to'lash — <b>{format_price(discounted)}</b>"
    else:
        part = math.ceil(discounted / count)
        plan_line = f"📅 {count} oyga bo'lib to'lash — <b>{format_price(part)} × {count}</b>"

    text = (
        "💳 <b>TO'LOV KANALINI TANLANG</b>\n\n"
        f"📚 <b>{html.quote(course['name'])}</b>\n"
        f"{plan_line}\n\n"
        "Qaysi usul orqali to'lashni xohlaysiz?"
    )
    manual_enabled = await db.is_manual_payment_enabled()
    markup = _method_keyboard(
        course_id=callback_data.course_id, coupon_id=callback_data.coupon_id, page=callback_data.page,
        count=count, manual_enabled=manual_enabled,
    )
    msg_id = data.get("buy_status_msg_id", call.message.message_id)
    await bot.edit_message_text(chat_id=call.message.chat.id, message_id=msg_id, text=text, reply_markup=markup)


@router.callback_query(CatalogActionCallback.filter(F.action == "buy"))
async def catalog_buy(call: types.CallbackQuery, callback_data: CatalogActionCallback, state: FSMContext):
    course = await db.select_course(callback_data.course_id)
    if not course or not course["is_active"]:
        await call.answer("Kurs topilmadi yoki vaqtincha yopilgan.", show_alert=True)
        return

    await state.clear()

    if course["price"] > 0:
        user = await db.select_user(telegram_id=call.from_user.id)
        if user:
            existing = await db.select_active_purchase_for_course(
                user["id"], course["id"], purchase_type="paid"
            )
            # Eski (keshlangan) xabardagi "Sotib olish" tugmasi bosilganda ham
            # foydalanuvchi allaqachon tasdiqlangan xaridga ega bo'lib qolishi mumkin —
            # bunda uni qayta to'lov jarayoniga kiritmaymiz.
            if existing and existing["status"] == "approved" and not existing.get("is_installment"):
                await call.answer("Bu kursni allaqachon sotib olgansiz!", show_alert=True)
                access_link = existing.get("invite_link") or existing.get("course_telegram_link")
                text = (
                    "✅ <b>Siz bu kursni allaqachon sotib olgansiz!</b>\n\n"
                    f"📚 Kurs: <b>{html.quote(course['name'])}</b>\n\n"
                    + (
                        "Pastdagi tugma orqali kursga qo'shiling."
                        if access_link
                        else "Admin tez orada kurs linkini yuboradi."
                    )
                )
                buttons = []
                if access_link:
                    buttons.append([InlineKeyboardButton(
                        text="🔗 Kursga qo'shilish", url=access_link, style=ButtonStyle.SUCCESS,
                    )])
                buttons.append([InlineKeyboardButton(
                    text="📚 Katalogga qaytish",
                    callback_data=CatalogPageCallback(page=callback_data.page).pack(),
                    style=ButtonStyle.PRIMARY,
                )])
                await _send_or_edit(call, text, InlineKeyboardMarkup(inline_keyboard=buttons))
                return
            # "Davom ettirish" bosilganda eski to'liq to'lov buyurtmasini bekor qilishdan
            # oldin CLICK'dan haqiqiy holatni tekshiramiz — aks holda webhook kechikkan
            # taqdirda ALLAQACHON TO'LANGAN xarid soqov ravishda "bekor qilingan" bo'lib
            # qolib, foydalanuvchi ikkinchi marta to'lashga majbur bo'lardi.
            if (
                existing
                and existing["status"] == "pending"
                and not existing.get("is_installment")
            ):
                if existing.get("click_order_id"):
                    order_data = await check_order_status(existing["click_order_id"])
                    if order_data and order_data.get("paid"):
                        approved = await db.approve_click_purchase(
                            click_order_id=existing["click_order_id"],
                            invite_link=order_data.get("course_link") or None,
                        )
                        if approved:
                            access_link = approved.get("invite_link") or approved.get("course_telegram_link")
                            await call.answer("To'lovingiz allaqachon tasdiqlangan!", show_alert=True)
                            text = (
                                "✅ <b>To'lovingiz allaqachon tasdiqlangan edi!</b>\n\n"
                                f"📚 Kurs: <b>{html.quote(course['name'])}</b>\n\n"
                                + (
                                    "Pastdagi tugma orqali kursga qo'shiling."
                                    if access_link
                                    else "Admin tez orada kurs linkini yuboradi."
                                )
                            )
                            buttons = []
                            if access_link:
                                buttons.append([InlineKeyboardButton(
                                    text="🔗 Kursga qo'shilish", url=access_link, style=ButtonStyle.SUCCESS,
                                )])
                            buttons.append([InlineKeyboardButton(
                                text="📚 Katalogga qaytish",
                                callback_data=CatalogPageCallback(page=callback_data.page).pack(),
                                style=ButtonStyle.PRIMARY,
                            )])
                            await _send_or_edit(call, text, InlineKeyboardMarkup(inline_keyboard=buttons))
                            return

                    # Hali to'lanmagan — kupon/narx tarixi shu xaridda ALLAQACHON
                    # qulflangan, shuning uchun kupon va to'lov usulini QAYTA
                    # SO'RAMAYMIZ. Faqat eskirgan CLICK havolasi o'rniga yangisini
                    # yaratib, xuddi shu xarid yozuviga bog'laymiz.
                    result = await create_course_payment(
                        tg_id=call.from_user.id,
                        course_id=course["id"],
                        course_name=course["name"],
                        course_link="",
                        amount=existing["amount"],
                    )
                    if result and result.get("payment_url"):
                        await db.update_purchase_click_order(existing["id"], result["order_id"])
                        await call.answer()
                        text = (
                            "💳 <b>CLICK orqali to'lov</b>\n\n"
                            f"📚 Kurs: <b>{html.quote(course['name'])}</b>\n"
                            f"💰 Summa: <b>{format_price(existing['amount'])}</b>\n\n"
                            "Avvalgi to'lov havolasi eskirgan edi — yangisi tayyorlandi.\n"
                            "Pastdagi tugmani bosib to'lovni amalga oshiring."
                        )
                        markup = InlineKeyboardMarkup(inline_keyboard=[
                            [InlineKeyboardButton(text="💳 CLICK orqali to'lash", url=result["payment_url"])],
                            [InlineKeyboardButton(
                                text="❌ Bekor qilish",
                                callback_data=CatalogPageCallback(page=callback_data.page).pack(),
                                style=ButtonStyle.DANGER,
                            )],
                        ])
                        await _send_or_edit(call, text, markup)
                        return
                    # Yangi havola yaratib bo'lmadi — pastga tushib eski (qayta boshlash) yo'lga o'tamiz.

                else:
                    # Qo'lda to'lash kutilayotgan edi — kupon/narx shu xaridda
                    # qulflangan, karta ma'lumotlarini xuddi shu xarid uchun
                    # qayta ko'rsatamiz, hech narsa qayta so'ralmaydi.
                    from handlers.users.payment.manual import render_manual_payment_instructions

                    await call.answer()
                    msg = await _send_or_edit(call, "⏳ Yuklanmoqda...", None)
                    msg_id = msg.message_id if msg else call.message.message_id
                    await render_manual_payment_instructions(
                        chat_id=call.message.chat.id, msg_id=msg_id, purchase=existing,
                    )
                    return

    await db.cancel_pending_purchases_for_course(call.from_user.id, callback_data.course_id)

    if course["price"] <= 0:
        purchase = await db.create_pending_purchase(call.from_user.id, course["id"])
        if not purchase:
            await call.answer("Avval ro'yxatdan o'ting: /start", show_alert=True)
            return
        await call.answer("Kurs biriktirildi.")
        text = (
            "✅ <b>Kurs sizga biriktirildi.</b>\n\n"
            f"📚 Kurs: <b>{html.quote(purchase['course_name'])}</b>\n"
            "Holat: ✅ Faol\n\n"
            "Kursni 'Mening sotib olganlarim' bo'limidan ko'rishingiz mumkin."
        )
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(
                    text="🛒 Xaridni ko'rish",
                    callback_data=MyPurchaseDetailCallback(purchase_id=purchase["id"], page=1).pack(),
                    style=ButtonStyle.SUCCESS,
                )],
                [InlineKeyboardButton(
                    text="📚 Katalogga qaytish",
                    callback_data=CatalogPageCallback(page=callback_data.page).pack(),
                    style=ButtonStyle.PRIMARY,
                )],
            ]
        )
        await _send_or_edit(call, text, markup)
        return

    await call.answer()
    text = (
        "🎟 <b>KUPON KODI</b>\n\n"
        f"📚 <b>{html.quote(course['name'])}</b>\n"
        f"💰 Narx: <b>{format_price(course['price'])}</b>\n\n"
        "Chegirma kupon kodingiz bormi?\n"
        "Kupon kurs narxini kamaytiradi."
    )
    msg = await _send_or_edit(call, text, _coupon_keyboard(course["id"], callback_data.page))
    msg_id = msg.message_id if msg else call.message.message_id
    await state.update_data(
        buy_course_id=course["id"],
        buy_original_price=course["price"],
        buy_discounted_price=course["price"],
        buy_coupon_id=0,
        buy_coupon_discount=0,
        buy_status_msg_id=msg_id,
        buy_status_chat_id=call.message.chat.id,
        buy_page=callback_data.page,
    )


@router.callback_query(BuyFlowCallback.filter(F.action == "coupon_enter"))
async def buy_coupon_enter(call: types.CallbackQuery, callback_data: BuyFlowCallback, state: FSMContext):
    await call.answer()
    data = await state.get_data()
    msg_id = data.get("buy_status_msg_id", call.message.message_id)
    await state.set_state(CouponState.enter_code)
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="❌ Bekor qilish",
            callback_data=BuyFlowCallback(
                action="cancel", course_id=callback_data.course_id, page=callback_data.page
            ).pack(),
            style=ButtonStyle.DANGER,
        )
    ]])
    await bot.edit_message_text(
        chat_id=call.message.chat.id,
        message_id=msg_id,
        text=(
            "🎟 <b>KUPON KODI</b>\n\n"
            "Kupon kodingizni yozing:\n"
            "<i>Misol: IMKON200</i>"
        ),
        reply_markup=markup,
    )


@router.callback_query(BuyFlowCallback.filter(F.action == "coupon_skip"))
async def buy_coupon_skip(call: types.CallbackQuery, callback_data: BuyFlowCallback, state: FSMContext):
    await call.answer()
    data = await state.get_data()
    course = await db.select_course(callback_data.course_id)
    if not course:
        await call.answer("Kurs topilmadi.", show_alert=True)
        return
    await state.update_data(buy_coupon_id=0, buy_coupon_discount=0, buy_discounted_price=course["price"])
    await _show_payment_methods(
        chat_id=call.message.chat.id,
        msg_id=data.get("buy_status_msg_id", call.message.message_id),
        course=course,
        discounted_price=course["price"],
        coupon=None,
        page=data.get("buy_page", 1),
    )


@router.message(StateFilter(CouponState.enter_code))
async def buy_coupon_code_input(message: types.Message, state: FSMContext):
    code = (message.text or "").strip()
    data = await state.get_data()
    chat_id = data.get("buy_status_chat_id", message.chat.id)
    msg_id = data.get("buy_status_msg_id")
    course_id = data.get("buy_course_id")
    original_price = data.get("buy_original_price", 0)
    page = data.get("buy_page", 1)

    await message.delete()

    coupon = await db.get_coupon_by_code(code)
    if not coupon or not coupon["is_active"]:
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text="⏭️ Kuponsiz davom etish",
                callback_data=BuyFlowCallback(action="coupon_skip", course_id=course_id, page=page).pack(),
                style=ButtonStyle.SUCCESS,
            )],
            [InlineKeyboardButton(
                text="❌ Bekor qilish",
                callback_data=BuyFlowCallback(action="cancel", course_id=course_id, page=page).pack(),
                style=ButtonStyle.DANGER,
            )],
        ])
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=msg_id,
            text=(
                "❌ <b>Kupon topilmadi yoki faol emas.</b>\n\n"
                "Kupon kodini qayta kiriting yoki kuponsiz davom eting:"
            ),
            reply_markup=markup,
        )
        return

    from datetime import datetime, timezone
    if coupon["expires_at"] and coupon["expires_at"] < datetime.now(tz=timezone.utc):
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id,
            text="❌ <b>Kupon muddati tugagan.</b>\n\nBoshqa kupon kiriting yoki kuponsiz davom eting:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="⏭️ Kuponsiz",
                    callback_data=BuyFlowCallback(action="coupon_skip", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.SUCCESS,
                ),
                InlineKeyboardButton(
                    text="❌ Bekor",
                    callback_data=BuyFlowCallback(action="cancel", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.DANGER,
                ),
            ]]),
        )
        return

    if coupon["max_uses"] is not None and coupon["uses_count"] >= coupon["max_uses"]:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id,
            text="❌ <b>Kupon limitiga yetildi.</b>\n\nBu kupon endi ishlamaydi.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="⏭️ Kuponsiz",
                    callback_data=BuyFlowCallback(action="coupon_skip", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.SUCCESS,
                ),
                InlineKeyboardButton(
                    text="❌ Bekor",
                    callback_data=BuyFlowCallback(action="cancel", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.DANGER,
                ),
            ]]),
        )
        return

    already_used = await db.has_user_used_coupon(coupon["id"], message.from_user.id)
    if already_used:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id,
            text="❌ <b>Bu kuponi allaqachon ishlatgansiz.</b>\n\nHar bir kupon bir marta ishlatiladi.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="⏭️ Kuponsiz",
                    callback_data=BuyFlowCallback(action="coupon_skip", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.SUCCESS,
                ),
                InlineKeyboardButton(
                    text="❌ Bekor",
                    callback_data=BuyFlowCallback(action="cancel", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.DANGER,
                ),
            ]]),
        )
        return

    if coupon.get("course_id") and coupon["course_id"] != course_id:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id,
            text="❌ <b>Bu kupon ushbu kurs uchun mo'ljallanmagan.</b>\n\nBoshqa kupon kiriting yoki kuponsiz davom eting:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="⏭️ Kuponsiz",
                    callback_data=BuyFlowCallback(action="coupon_skip", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.SUCCESS,
                ),
                InlineKeyboardButton(
                    text="❌ Bekor",
                    callback_data=BuyFlowCallback(action="cancel", course_id=course_id, page=page).pack(),
                    style=ButtonStyle.DANGER,
                ),
            ]]),
        )
        return

    if coupon["discount_percent"]:
        discount = int(original_price * coupon["discount_percent"] / 100)
    else:
        discount = coupon["discount_amount"]
    discounted = max(original_price - discount, 0)

    await state.update_data(
        buy_coupon_id=coupon["id"],
        buy_coupon_discount=discount,
        buy_discounted_price=discounted,
    )
    await state.set_state(None)

    course = await db.select_course(course_id)
    await _show_payment_methods(chat_id, msg_id, course, discounted, coupon, page)


@router.callback_query(BuyFlowCallback.filter(F.action == "pay_full"))
async def buy_pay_full(call: types.CallbackQuery, callback_data: BuyFlowCallback, state: FSMContext):
    await call.answer("To'lov sahifasi tayyorlanmoqda…")
    data = await state.get_data()
    course = await db.select_course(callback_data.course_id)
    if not course:
        return

    discounted = data.get("buy_discounted_price", course["price"])
    coupon_id = callback_data.coupon_id or None
    coupon_discount = data.get("buy_coupon_discount", 0)
    original_price = data.get("buy_original_price", course["price"])
    msg_id = data.get("buy_status_msg_id", call.message.message_id)
    page = data.get("buy_page", callback_data.page)

    result = await create_course_payment(
        tg_id=call.from_user.id,
        course_id=course["id"],
        course_name=course["name"],
        course_link="",
        amount=discounted,
    )

    if not result or not result.get("payment_url"):
        await bot.edit_message_text(
            chat_id=call.message.chat.id, message_id=msg_id,
            text="⚠️ <b>To'lov tizimida xatolik.</b>\n\nKeyinroq urinib ko'ring yoki admin bilan bog'laning.",
        )
        await state.clear()
        return

    await db.create_custom_purchase(
        telegram_id=call.from_user.id,
        course_id=course["id"],
        amount=discounted,
        coupon_id=coupon_id,
        original_amount=original_price,
        coupon_discount=coupon_discount,
        is_installment=False,
        click_order_id=result["order_id"],
    )
    # Kupon hisoblash webhook tasdiqlashida amalga oshiriladi (approve_click_purchase ichida)
    await state.clear()

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 CLICK orqali to'lash", url=result["payment_url"])],
        [InlineKeyboardButton(
            text="❌ Bekor qilish",
            callback_data=CatalogPageCallback(page=page).pack(),
            style=ButtonStyle.DANGER,
        )],
    ])
    await bot.edit_message_text(
        chat_id=call.message.chat.id,
        message_id=msg_id,
        text=(
            "💳 <b>CLICK orqali to'lov</b>\n\n"
            f"📚 Kurs: <b>{html.quote(course['name'])}</b>\n"
            f"💰 Summa: <b>{format_price(discounted)}</b>\n\n"
            "Pastdagi tugmani bosib to'lovni amalga oshiring.\n"
            "To'lov tasdiqlangach, kurs linki <b>avtomatik</b> yuboriladi."
        ),
        reply_markup=markup,
    )


@router.callback_query(BuyFlowCallback.filter(F.action.in_({"pay_inst2", "pay_inst3"})))
async def buy_pay_installment(call: types.CallbackQuery, callback_data: BuyFlowCallback, state: FSMContext):
    await call.answer()
    data = await state.get_data()
    course = await db.select_course(callback_data.course_id)
    if not course:
        return

    count = 2 if callback_data.action == "pay_inst2" else 3
    discounted = data.get("buy_discounted_price", course["price"])
    coupon_id = callback_data.coupon_id or None
    coupon_discount = data.get("buy_coupon_discount", 0)
    original_price = data.get("buy_original_price", course["price"])
    msg_id = data.get("buy_status_msg_id", call.message.message_id)

    purchase = await db.create_custom_purchase(
        telegram_id=call.from_user.id,
        course_id=course["id"],
        amount=discounted,
        coupon_id=coupon_id,
        original_amount=original_price,
        coupon_discount=coupon_discount,
        is_installment=True,
    )
    if not purchase:
        await call.answer("Xatolik. Qayta urinib ko'ring.", show_alert=True)
        return

    # Kupon hisoblash 1-to'lov webhook tasdiqlashida amalga oshiriladi (approve_installment_by_click ichida)
    plan = await db.create_installment_plan(purchase["id"], discounted, count)
    first_payment = await db.get_next_pending_installment(plan["id"])

    result = await create_course_payment(
        tg_id=call.from_user.id,
        course_id=course["id"],
        course_name=course["name"],
        course_link="",
        amount=first_payment["amount"],
    )

    await state.clear()

    if not result or not result.get("payment_url"):
        await bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=msg_id,
            text="⚠️ <b>To'lov tizimida xatolik.</b>\n\nKeyinroq urinib ko'ring yoki admin bilan bog'laning.",
        )
        return

    await db.set_installment_click_order(first_payment["id"], result["order_id"])

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 CLICK orqali to'lash", url=result["payment_url"])],
    ])
    await bot.edit_message_text(
        chat_id=call.message.chat.id,
        message_id=msg_id,
        text=(
            f"📅 <b>MUDDATLI TO'LOV — 1/{count}</b>\n\n"
            f"📚 Kurs: <b>{html.quote(course['name'])}</b>\n"
            f"💰 1-to'lov summasi: <b>{format_price(first_payment['amount'])}</b>\n"
            f"💰 Jami kurs narxi: <b>{format_price(discounted)}</b>\n\n"
            "Pastdagi tugma orqali birinchi to'lovni CLICK orqali amalga oshiring.\n"
            "✅ Birinchi to'lov tasdiqlanishi bilan kursga kirish huquqi beriladi."
        ),
        reply_markup=markup,
    )


@router.callback_query(BuyFlowCallback.filter(F.action == MANUAL_METHOD.action))
async def buy_pay_manual(call: types.CallbackQuery, callback_data: BuyFlowCallback, state: FSMContext):
    """Qo'lda to'lash (karta orqali) — CLICK bilan hech qanday aloqasi yo'q,
    mustaqil oqim. Haqiqiy davomi handlers/users/payment/manual.py da.

    `callback_data.count` — 0 bo'lsa to'liq narx, 2/3 bo'lsa bo'lib to'lashning
    BIRINCHI qismi (2/3-chi qismlar hozircha faqat CLICK orqali, "Mening
    sotib olganlarim" bo'limidagi mavjud oqim orqali to'lanadi)."""
    from handlers.users.payment.manual import (
        render_manual_installment_instructions,
        render_manual_payment_instructions,
    )

    await call.answer()
    if not await db.is_manual_payment_enabled():
        await call.answer("Qo'lda to'lash hozircha o'chirilgan. CLICK orqali to'lang.", show_alert=True)
        return

    data = await state.get_data()
    course = await db.select_course(callback_data.course_id)
    if not course:
        return

    discounted = data.get("buy_discounted_price", course["price"])
    coupon_id = callback_data.coupon_id or None
    coupon_discount = data.get("buy_coupon_discount", 0)
    original_price = data.get("buy_original_price", course["price"])
    msg_id = data.get("buy_status_msg_id", call.message.message_id)
    count = callback_data.count

    purchase = await db.create_custom_purchase(
        telegram_id=call.from_user.id,
        course_id=course["id"],
        amount=discounted,
        coupon_id=coupon_id,
        original_amount=original_price,
        coupon_discount=coupon_discount,
        is_installment=count != 0,
    )
    if not purchase:
        await call.answer("Xatolik. Qayta urinib ko'ring.", show_alert=True)
        return

    await state.clear()

    if count == 0:
        await render_manual_payment_instructions(
            chat_id=call.message.chat.id, msg_id=msg_id, purchase=purchase,
        )
        return

    plan = await db.create_installment_plan(purchase["id"], discounted, count)
    first_payment = await db.get_next_pending_installment(plan["id"])
    await render_manual_installment_instructions(
        chat_id=call.message.chat.id, msg_id=msg_id, installment_payment_id=first_payment["id"],
    )


@router.callback_query(BuyFlowCallback.filter(F.action == "cancel"))
async def buy_flow_cancel(call: types.CallbackQuery, callback_data: BuyFlowCallback, state: FSMContext):
    await call.answer("Bekor qilindi.")
    await state.clear()
    await call.message.delete()
