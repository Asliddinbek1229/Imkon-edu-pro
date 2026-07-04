from __future__ import annotations

from aiogram.enums import ButtonStyle

from .base import PaymentMethodInfo

# CLICK — mavjud, ishlab turgan usul. Bu yerda faqat hujjatlashtirish uchun
# ko'rsatilgan — uning tugmasi va butun oqimi `handlers/users/courses/main.py`
# ichida o'zgarishsiz qoladi (talab: CLICK logikasi 100% saqlanadi).
CLICK_METHOD = PaymentMethodInfo(
    code="click",
    label="💳 CLICK orqali to'lash",
    action="pay_full",
    style=ButtonStyle.SUCCESS,
)

# Qo'lda to'lash — yangi usul. Uning tugmasi shu metadatadan yasaladi
# (`handlers/users/courses/main.py::_payment_method_keyboard`), haqiqiy oqim esa
# `handlers/users/payment/manual.py`da joylashgan.
MANUAL_METHOD = PaymentMethodInfo(
    code="manual",
    label="🖐 Qo'lda to'lash (karta orqali)",
    action="pay_manual",
    style=ButtonStyle.PRIMARY,
)

# Kelajakda Payme/Uzum Bank va h.k. qo'shilganda — shu ro'yxatga yangi
# PaymentMethodInfo yozuvi va o'z alohida handler moduli qo'shiladi.
PAYMENT_METHODS: list[PaymentMethodInfo] = [CLICK_METHOD, MANUAL_METHOD]
