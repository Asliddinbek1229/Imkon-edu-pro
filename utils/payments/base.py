from __future__ import annotations

from dataclasses import dataclass

from aiogram.enums import ButtonStyle


@dataclass(frozen=True)
class PaymentMethodInfo:
    """"To'lov usulini tanlang" ekranidagi bitta variantning metadatasi.

    Bu klass faqat tugmani qanday chizish kerakligini tasvirlaydi — har bir
    usulning haqiqiy to'lov yaratish/tasdiqlash oqimi o'z alohida modulida
    (masalan `handlers/users/courses/main.py`dagi CLICK handlerlari yoki
    `handlers/users/payment/manual.py`) joylashadi. Yangi to'lov usulini
    (Payme, Uzum Bank va h.k.) qo'shish uchun shu ro'yxatga yangi yozuv va
    o'z alohida handler modulini qo'shish kifoya — mavjud usullarga tegilmaydi.
    """

    code: str
    label: str
    action: str
    style: ButtonStyle = ButtonStyle.PRIMARY
