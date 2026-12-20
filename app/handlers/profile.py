# -*- coding: utf-8 -*-
"""Профиль, мои заказы, реферальная программа, отзывы."""
from aiogram import Bot, F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from .. import config, db
from ..keyboards import back_menu, user_orders_kb
from ..logs import esc, notify
from ..texts import profile_text
from ..utils import edit_or_answer, notify_admins
from aiogram.utils.keyboard import InlineKeyboardBuilder

router = Router()


class ReviewState(StatesGroup):
    rating = State()
    comment = State()


@router.callback_query(F.data == "profile")
async def cb_profile(call: types.CallbackQuery):
    u = await db.get_user(call.from_user.id)
    if not u:
        await call.answer("Нажми /start", show_alert=True)
        return
    orders = await db.get_user_orders(call.from_user.id)
    total = sum(o["amount_usd"] for o in orders if o["status"] in ("paid", "issued", "completed"))
    text = profile_text(u, len(orders), total)
    b = InlineKeyboardBuilder()
    b.button(text="Мои заказы", callback_data="my_orders")
    b.button(text="Реферальная ссылка", callback_data="ref_link")
    b.button(text="Мои обращения", callback_data="tickets:mine:0")
    b.button(text="Поддержка", callback_data="support")
    b.button(text="Главное меню", callback_data="main")
    b.adjust(1, 1, 2, 1)
    await edit_or_answer(call, text, b.as_markup())
    await call.answer()


@router.callback_query(F.data == "ref_link")
async def cb_ref(call: types.CallbackQuery, bot: Bot):
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start={call.from_user.id}"
    invited, earned = await db.referral_stats(call.from_user.id)
    percent = f"{float(config.REFERRAL_PERCENT):g}"
    text = (f"<b>РЕФЕРАЛЬНАЯ ПРОГРАММА</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"<code>{link}</code>\n━━━━━━━━━━━━━━━━━━\n"
            f"Приглашено: <b>{invited}</b>\nЗаработано: <b>{earned:.2f} ₽</b>\n"
            f"Бонус: <b>{percent}%</b> с каждой оплаченной покупки приглашённого.\n"
            f"Начисление автоматически на баланс.")
    await edit_or_answer(call, text, back_menu("profile"))
    await call.answer()


@router.callback_query(F.data == "my_orders")
async def cb_my_orders(call: types.CallbackQuery):
    orders = await db.get_user_orders(call.from_user.id)
    if not orders:
        text = "<b>МОИ ЗАКАЗЫ</b>\n━━━━━━━━━━━━━━━━━━\nУ тебя пока нет заказов."
        await edit_or_answer(call, text, back_menu("profile"))
    else:
        text = "<b>МОИ ЗАКАЗЫ</b>\n━━━━━━━━━━━━━━━━━━"
        await edit_or_answer(call, text, user_orders_kb(orders))
    await call.answer()


@router.callback_query(F.data.startswith("my_ord:"))
async def cb_my_order(call: types.CallbackQuery):
    oid = int(call.data.split(":")[1])
    o = await db.get_order(oid)
    if not o or o["user_id"] != call.from_user.id:
        await call.answer("Не найден", show_alert=True)
        return
    text = (
        f"<b>ЗАКАЗ #{o['id']}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"<b>Товар:</b> {esc(o['product_name'])}\n"
        f"<b>Сумма:</b> {o['amount_usd']:.2f} $ / {o['amount_rub']:.2f} ₽\n"
        f"<b>Способ оплаты:</b> {esc(o['payment_method'])}\n"
        f"<b>Статус:</b> {esc(o['status'])}\n"
        f"<b>Трек:</b> <code>{esc(o['track'] or '-')}</code>\n"
        f"<b>Дата:</b> {esc(o['created_at'])}"
    )
    kb = InlineKeyboardBuilder()
    if o["product_id"] and o["status"] in ("completed", "issued") and not await db.review_exists(oid):
        kb.button(text="Оставить отзыв", callback_data=f"review:{oid}")
    kb.button(text="Поддержка", callback_data="support")
    kb.button(text="‹ Мои заказы", callback_data="my_orders")
    kb.button(text="Главное меню", callback_data="main")
    kb.adjust(1)
    await edit_or_answer(call, text, kb.as_markup())
    await call.answer()


# ---------- ОТЗЫВЫ ----------
@router.callback_query(F.data.regexp(r"^review:[0-9]{1,18}$"))
async def cb_review_start(call: types.CallbackQuery, state: FSMContext):
    oid = int(call.data.split(":")[1])
    order = await db.get_order(oid)
    if (not order or not order["product_id"] or order["user_id"] != call.from_user.id
            or order["status"] not in ("completed", "issued")):
        await call.answer("Отзыв доступен после получения заказа", show_alert=True)
        return
    if await db.review_exists(oid):
        await call.answer("Отзыв уже оставлен", show_alert=True)
        return
    await state.set_data({"review_order_id": oid})
    await state.set_state(ReviewState.rating)
    b = InlineKeyboardBuilder()
    for n in range(1, 6):
        b.button(text=str(n), callback_data=f"review_rate:{oid}:{n}")
    b.button(text="Отмена", callback_data=f"my_ord:{oid}")
    b.button(text="Главное меню", callback_data="main")
    b.adjust(5, 2)
    await edit_or_answer(call, f"<b>Отзыв · #{oid}</b>\n\nВыбери оценку от 1 до 5 ⭐", b.as_markup())
    await call.answer()


def _comment_buttons(oid):
    b = InlineKeyboardBuilder()
    b.button(text="Отправить без комментария", callback_data=f"review_skip:{oid}")
    b.button(text="Изменить оценку", callback_data=f"review:{oid}")
    b.button(text="Отмена", callback_data=f"my_ord:{oid}")
    b.adjust(1, 2)
    return b.as_markup()


@router.callback_query(ReviewState.rating, F.data.regexp(r"^review_rate:[0-9]{1,18}:[1-5]$"))
async def cb_review_rate(call: types.CallbackQuery, state: FSMContext):
    _, number, score = call.data.split(":")
    rating = int(score)
    data = await state.get_data()
    oid = data.get("review_order_id")
    if oid != int(number):
        await call.answer("Эта кнопка относится к другому отзыву.", show_alert=True)
        return
    await state.update_data(review_rating=rating)
    await state.set_state(ReviewState.comment)
    await edit_or_answer(call, f"<b>Отзыв · #{oid}</b>\n{'⭐' * rating}\n\n"
                         "Напиши комментарий до 1000 символов или отправь только оценку. "
                         "Отзыв увидят администраторы.", _comment_buttons(oid))
    await call.answer()


@router.callback_query(ReviewState.comment, F.data.regexp(r"^review_skip:[0-9]{1,18}$"))
async def skip_review_comment(call: types.CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if data.get("review_order_id") != int(call.data.split(":")[1]):
        return await call.answer("Эта кнопка относится к другому отзыву.", show_alert=True)
    await call.answer()
    await _save_review(call.message, call.from_user, state, bot, "", data)


@router.message(ReviewState.comment)
async def save_review(message: types.Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    comment = (message.text or "").strip()
    if not comment or len(comment) > 1000 or comment.startswith("/"):
        await message.answer("Введи текст до 1000 символов или выбери действие.",
                             reply_markup=_comment_buttons(data["review_order_id"]))
        return
    await _save_review(message, message.from_user, state, bot, "" if comment == "-" else comment, data)


async def _save_review(message, user, state, bot, comment, data):
    oid = data.get("review_order_id")
    rating = data.get("review_rating")
    order = await db.get_order(oid) if oid else None
    if (not order or not order["product_id"] or order["user_id"] != user.id
            or order["status"] not in ("completed", "issued") or rating not in range(1, 6)):
        await state.clear()
        await message.answer("Отзыв недоступен.", reply_markup=back_menu("profile"))
        return
    ok = await db.add_review(user.id, oid, order["product_id"], rating, comment)
    if not ok:
        await message.answer("Отзыв по этому заказу уже существует.", reply_markup=back_menu("profile"))
        await state.clear()
        return
    await state.clear()
    await message.answer("Спасибо! Отзыв сохранён.", reply_markup=back_menu("profile"))
    await notify(
        bot, "REVIEW",
        f"Новый отзыв · заказ #{oid} · {'⭐' * rating}",
    )
    await notify_admins(
        bot,
        f"<b>Новый отзыв</b> · заказ #{oid} · {rating}/5\n"
        f"Пользователь <code>{user.id}</code>\n"
        f"{esc(comment) if comment else 'Без комментария'}",
    )
