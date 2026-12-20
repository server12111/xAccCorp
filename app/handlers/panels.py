"""Личные обращения и модерация пользователей через кнопки."""
from html import escape
from secrets import token_hex

from aiogram import Bot, F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .. import db, logs
from ..utils import edit_or_answer, is_admin

router = Router()


class Moderation(StatesGroup):
    confirm = State()


def _button(text, data):
    return types.InlineKeyboardButton(text=text, callback_data=data)


def _footer(builder, parent, prefix=None, page=0, pages=1):
    if pages > 1:
        nav = []
        if page:
            nav.append(_button("‹", f"{prefix}:{page - 1}"))
        nav.append(_button(f"{page + 1} / {pages}", "noop"))
        if page + 1 < pages:
            nav.append(_button("›", f"{prefix}:{page + 1}"))
        builder.row(*nav)
    builder.row(_button("‹ Назад", parent), _button("Главное меню", "main"))
    return builder.as_markup()


async def _show(call, title, markup, notice=None):
    await call.answer(notice)
    await edit_or_answer(call, title, markup, preview_off=True)


@router.callback_query(F.data.regexp(r"^adm:reviews(?::[0-9]{1,9})?$"))
async def reviews(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return await call.answer("Нет доступа", show_alert=True)
    page = 0 if call.data == "adm:reviews" else int(call.data.split(":")[-1])
    rows, page, pages, total = await db.reviews_page(page)
    parts = [f"<b>Отзывы · {total}</b>"]
    for row in rows:
        stars = "⭐" * min(5, max(0, row["rating"]))
        comment = escape((row["comment"] or "Без комментария")[:1000])
        parts.append(f"{stars} · #{row['order_id']} · <code>{row['user_id']}</code>\n{comment}")
    if not rows:
        parts.append("Пока нет отзывов.")
    kb = _footer(InlineKeyboardBuilder(), "admin", "adm:reviews", page, pages)
    await _show(call, "\n\n".join(parts), kb)


@router.callback_query(F.data.regexp(r"^tickets:(mine|open|answered):[0-9]{1,9}$"))
async def tickets(call: types.CallbackQuery):
    _, mode, number = call.data.split(":")
    mine = mode == "mine"
    if not mine and not is_admin(call.from_user.id):
        return await call.answer("Нет доступа", show_alert=True)
    rows, page, pages, total = await db.tickets_page(
        int(number), owner=call.from_user.id if mine else None, status=mode,
    )
    b = InlineKeyboardBuilder()
    if mine:
        heading = "Мои обращения"
        b.row(_button("＋ Новое обращение", "support_ticket"))
    else:
        heading = "Открытые обращения" if mode == "open" else "С ответом"
        b.row(_button("Открытые" if mode != "open" else "✓ Открытые", "tickets:open:0"),
              _button("С ответом" if mode == "open" else "✓ С ответом", "tickets:answered:0"))
    for row in rows:
        status = "Ожидает ответа" if row["status"] == "open" else "Есть ответ"
        date = (row["created_at"] or "")[:10].split("-")
        label = ".".join(reversed(date))
        b.row(_button(f"#{row['id']} · {label} · {status}", f"ticket:{mode}:{page}:{row['id']}"))
    intro = "Выбери обращение, чтобы прочитать вопрос." if total else "Здесь пока пусто."
    kb = _footer(b, "support" if mine else "admin", f"tickets:{mode}", page, pages)
    await _show(call, f"<b>{heading} · {total}</b>\n\n{intro}", kb)


@router.callback_query(F.data.regexp(r"^ticket:(mine|open|answered):[0-9]{1,9}:[0-9]{1,18}$"))
async def view_ticket(call: types.CallbackQuery):
    _, mode, page, number = call.data.split(":")
    mine = mode == "mine"
    if not mine and not is_admin(call.from_user.id):
        return await call.answer("Нет доступа", show_alert=True)
    ticket = await db.get_ticket(int(number))
    if not ticket or (mine and ticket["user_id"] != call.from_user.id):
        return await call.answer("Обращение недоступно", show_alert=True)
    pending = ticket["status"] == "open"
    status = "Ожидает ответа" if pending else "Ответ отправлен в личный чат"
    text = (f"<b>Обращение #{ticket['id']}</b>\n{status}\n"
            f"{escape(ticket['created_at'] or '')} UTC\n\n{escape(ticket['message'])}")
    b = InlineKeyboardBuilder()
    if not mine and pending:
        b.row(_button("Ответить", f"adm_reply:{number}:{page}"))
    if mine and pending:
        b.row(_button("Обновить статус", call.data))
    await _show(call, text, _footer(b, f"tickets:{mode}:{page}"))


def _name(user):
    return " ".join((user["first_name"] or "Без имени").split())[:32]


@router.callback_query(F.data == "adm:users")
@router.callback_query(F.data.regexp(r"^people:(all|blocked):[0-9]{1,9}$"))
async def people(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return await call.answer("Нет доступа", show_alert=True)
    mode, page = ("all", "0") if call.data == "adm:users" else call.data.split(":")[1:]
    blocked = mode == "blocked"
    rows, page, pages, total = await db.users_page(int(page), blocked)
    b = InlineKeyboardBuilder()
    b.row(_button("Все" if blocked else "✓ Все", "people:all:0"),
          _button("✓ Заблокированы" if blocked else "Заблокированы", "people:blocked:0"))
    for user in rows:
        name = "@" + user["username"] if user["username"] else _name(user)
        mark = "🔒 " if user["is_banned"] else ""
        b.row(_button(f"{mark}{name} · {user['id']}", f"person:{mode}:{page}:{user['id']}"))
    title = "Заблокированы" if blocked else "Пользователи"
    hint = "Выбери пользователя." if total else "Список пуст."
    kb = _footer(b, "admin", f"people:{mode}", page, pages)
    await _show(call, f"<b>{title} · {total}</b>\n\n{hint}", kb)


async def _show_person(call, user, mode, page, notice=None):
    uid = user["id"]
    blocked = bool(user["is_banned"])
    label = "Заблокирован" if blocked else "Доступ открыт"
    handle = "@" + escape(user["username"]) if user["username"] else "Без username"
    text = (f"<b>{escape(_name(user))}</b> · {handle}\n"
            f"ID <code>{uid}</code>\n{label}")
    b = InlineKeyboardBuilder()
    if not is_admin(uid):
        action = "Разблокировать" if blocked else "Заблокировать"
        b.row(_button(action, f"moderate:{mode}:{page}:{uid}:{int(not blocked)}"))
    else:
        text += "\nАдминистратор"
    await _show(call, text, _footer(b, f"people:{mode}:{page}"), notice)


@router.callback_query(F.data.regexp(r"^person:(all|blocked):[0-9]{1,9}:[0-9]{1,16}$"))
async def person(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return await call.answer("Нет доступа", show_alert=True)
    _, mode, page, uid = call.data.split(":")
    user = await db.get_user(int(uid))
    if not user:
        return await call.answer("Пользователь не найден", show_alert=True)
    await _show_person(call, user, mode, page)


@router.callback_query(F.data.regexp(r"^moderate:(all|blocked):[0-9]{1,9}:[0-9]{1,16}:[01]$"))
async def ask_moderation(call: types.CallbackQuery, state: FSMContext):
    _, mode, page, uid, flag = call.data.split(":")
    if not is_admin(call.from_user.id) or is_admin(int(uid)):
        return await call.answer("Действие недоступно", show_alert=True)
    user = await db.get_user(int(uid))
    if not user or user["is_banned"] == int(flag):
        return await call.answer("Данные изменились. Открой список заново.", show_alert=True)
    nonce = token_hex(8)
    await state.set_data(dict(nonce=nonce, uid=int(uid), flag=int(flag), mode=mode, page=page))
    await state.set_state(Moderation.confirm)
    verb = "Заблокировать" if flag == "1" else "Разблокировать"
    b = InlineKeyboardBuilder()
    b.row(_button(f"Да, {verb.lower()}", f"mod_ok:{nonce}"))
    b.row(_button("Отмена", f"person:{mode}:{page}:{uid}"))
    await _show(call, f"<b>{verb} пользователя?</b>\n\n{escape(_name(user))} · <code>{uid}</code>", b.as_markup())


@router.callback_query(F.data.startswith("mod_ok:"))
async def confirm_moderation(call: types.CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if (not is_admin(call.from_user.id) or await state.get_state() != Moderation.confirm.state
            or data.get("nonce") != call.data.split(":", 1)[1] or is_admin(data["uid"])):
        return await call.answer("Подтверждение устарело", show_alert=True)
    await state.clear()
    uid, flag = data["uid"], data["flag"]
    changed = await db.ban_user(uid, flag)
    user = await db.get_user(uid)
    if not user:
        return await call.answer("Пользователь не найден", show_alert=True)
    await _show_person(call, user, data["mode"], data["page"], "Готово" if changed else "Уже обработано")
    if changed:
        status = "заблокирован" if flag else "разблокирован"
        await logs.notify(bot, "ADMIN", f"Пользователь <code>{uid}</code> {status}.")
