# -*- coding: utf-8 -*-
from aiogram import F, Router, types
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext

from .. import db
from ..keyboards import back_menu
from ..utils import is_admin
from .admin import router as admin_router
from .panels import router as panels_router
from .catalog import router as catalog_router
from .payment import router as payment_router
from .profile import router as profile_router
from .promo import router as promo_router
from .start import router as start_router
from .topup import router as topup_router

privacy_router = Router()
fallback_router = Router()


@privacy_router.callback_query(lambda call: not call.message or call.message.chat.type != "private")
async def reject_public_callback(call: types.CallbackQuery):
    await call.answer("Открой личный чат с ботом.", show_alert=True)


@privacy_router.message(F.chat.type != "private")
async def ignore_public_message(message: types.Message):
    # Команды, личная переписка и экраны админки доступны только в ЛС.
    return


@privacy_router.message(Command("cancel"))
async def cancel_input(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Ввод отменён.", reply_markup=back_menu())


async def _blocked(event):
    if not event.from_user or is_admin(event.from_user.id):
        return False
    user = await db.get_user(event.from_user.id)
    return bool(user and user["is_banned"])


@privacy_router.message(_blocked)
@privacy_router.callback_query(_blocked)
async def blocked(event, state: FSMContext):
    await state.clear()
    if isinstance(event, types.CallbackQuery):
        return await event.answer("Доступ ограничен.", show_alert=True)
    await event.answer("Доступ ограничен.")


@privacy_router.callback_query(F.data == "noop")
async def acknowledge_page_number(call: types.CallbackQuery):
    await call.answer()


@privacy_router.callback_query(F.data.startswith("adm"), lambda call: not is_admin(call.from_user.id))
async def reject_admin_button(call: types.CallbackQuery):
    await call.answer("Нет доступа", show_alert=True)


@privacy_router.callback_query()
async def leave_private_form(call: types.CallbackQuery, state: FSMContext):
    current = await state.get_state()
    data = call.data or ""
    # Подтверждения и оценка сверяют своё состояние в целевых обработчиках.
    if data.startswith(("mod_ok:", "review_rate:", "review_skip:")):
        raise SkipHandler
    if current:
        await state.clear()
    raise SkipHandler


@fallback_router.callback_query()
async def expired_button(call: types.CallbackQuery):
    await call.answer("Кнопка устарела. Открой меню заново.", show_alert=True)
    await call.message.answer("Выбери раздел.", reply_markup=back_menu())


@fallback_router.message()
async def idle_message(message: types.Message):
    await message.answer("Открой меню, чтобы выбрать действие.", reply_markup=back_menu())


routers = [
    privacy_router,
    panels_router,
    admin_router,
    start_router,
    catalog_router,
    profile_router,
    promo_router,
    topup_router,
    payment_router,
    fallback_router,
]
