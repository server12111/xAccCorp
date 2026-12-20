"""Проверка кнопок через диспетчер aiogram без подключения к Telegram."""
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app import config, db, keyboards
from app.handlers import routers
from app.utils import edit_or_answer


def buttons(markup):
    return [button for row in markup.inline_keyboard for button in row]


class NavigationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for change in (
            patch.multiple(config, ADMIN_IDS=[100], LOG_CHAT_ID=0),
            patch.multiple(db, DB_PATH=str(root / "test.db"), PROJECT_ROOT=root),
        ):
            change.start()
            self.addCleanup(change.stop)
        await db.init_db()
        await db.add_user(100, "admin", "Admin")
        await db.add_user(200, None, "Тест & <проверка>")
        self.dp = Dispatcher()
        self.dp.include_routers(*deepcopy(routers))
        self.bot = Bot(token="123456:TEST")
        self.addAsyncCleanup(self.bot.session.close)
        mock = patch.object(self.bot.session, "make_request", new_callable=AsyncMock)
        self.request = mock.start()
        self.addCleanup(mock.stop)
        self.request.return_value = True
        self.count = 0

    async def feed(self, uid, *, data=None, text=None):
        self.request.reset_mock()
        self.count += 1
        user = User(id=uid, first_name="Test", is_bot=False)
        msg = Message(message_id=self.count, date=1, chat=Chat(id=uid, type="private"),
                      from_user=user, text=text or "Меню")
        if data is None:
            update = Update(update_id=self.count, message=msg)
        else:
            self.assertLessEqual(len(data.encode()), 64)
            callback = CallbackQuery(id=str(self.count), from_user=user, chat_instance="x",
                                     message=msg, data=data)
            update = Update(update_id=self.count, callback_query=callback)
        await self.dp.feed_update(self.bot, update)
        self.sent = [c.args[1] for c in self.request.await_args_list]
        if data is not None:
            replies = [m for m in self.sent if isinstance(m, AnswerCallbackQuery)]
            self.assertEqual(len(replies), 1, (data, self.sent))
        return next((m for m in reversed(self.sent)
                     if isinstance(m, (SendMessage, EditMessageText)) and m.chat_id == uid), None)

    def button(self, view, label):
        return next(b.callback_data for b in buttons(view.reply_markup) if label in b.text)

    async def test_moderation_confirmation_and_old_buttons(self):
        people = await self.feed(100, data="adm:users")
        card = await self.feed(100, data=self.button(people, "200"))
        self.assertIn("&lt;проверка&gt;", card.text)
        action = self.button(card, "Заблокировать")
        confirmation = await self.feed(100, data=action)
        stale = self.button(confirmation, "Да,")
        await self.feed(100, data=self.button(confirmation, "Отмена"))
        await self.feed(100, data=stale)
        self.assertFalse((await db.get_user(200))["is_banned"])
        confirmation = await self.feed(100, data=action)
        confirm = self.button(confirmation, "Да,")
        await self.feed(100, data=stale)
        updated = await self.feed(100, data=confirm)
        self.assertTrue((await db.get_user(200))["is_banned"])
        self.assertIsNone(await self.feed(200, data="support"))
        confirmation = await self.feed(100, data=self.button(updated, "Разблокировать"))
        await self.feed(100, data=self.button(confirmation, "Да,"))
        await self.feed(100, data=confirm)
        self.assertFalse((await db.get_user(200))["is_banned"])

    async def test_ticket_inbox_and_private_reply(self):
        support = await self.feed(200, data="support")
        prompt = await self.feed(200, data=self.button(support, "Новое обращение"))
        self.assertEqual(self.button(prompt, "Отменить ввод"), "support")
        await self.feed(200, text="Вопрос <ABC>")
        inbox = await self.feed(100, data="tickets:open:0")
        detail = await self.feed(100, data=self.button(inbox, "#1"))
        self.assertIn("&lt;ABC&gt;", detail.text)
        await self.feed(100, data=self.button(detail, "Ответить"))
        result = await self.feed(100, text="Ответ")
        self.assertEqual(self.button(result, "Назад"), "tickets:open:0")
        self.assertTrue(any(isinstance(m, SendMessage) and m.chat_id == 200 for m in self.sent))
        mine = await self.feed(200, data="tickets:mine:0")
        self.assertIn("Есть ответ", next(b.text for b in buttons(mine.reply_markup) if "#1" in b.text))
        self.assertIsNone(await self.feed(100, data="adm_reply:1"))

    async def test_cancellation_and_expired_button(self):
        prompt = await self.feed(200, data="support_ticket")
        await self.feed(200, data=self.button(prompt, "Отменить ввод"))
        await self.feed(200, text="Не отправлять")
        self.assertIsNone(await db.get_ticket(1))
        expired = await self.feed(200, data="unknown:old")
        self.assertEqual(self.button(expired, "Главное меню"), "main")

    async def test_pages_and_access(self):
        for i in range(9):
            await db.add_user(300 + i, None, "Имя")
            await db.create_ticket(200, "Личное")
        page = await self.feed(100, data="people:all:0")
        next_page = await self.feed(100, data=self.button(page, "›"))
        self.assertIn("people:all:0", [b.callback_data for b in buttons(next_page.reply_markup)])
        page = await self.feed(200, data="tickets:mine:999")
        detail = await self.feed(200, data=self.button(page, "#1"))
        self.assertEqual(self.button(detail, "Назад"), "tickets:mine:1")
        for data in ("adm:users", "people:all:0", "moderate:all:0:200:1",
                     "tickets:open:0", "ticket:mine:0:1", "ticket:open:0:1"):
            self.assertIsNone(await self.feed(300, data=data))
            self.assertNotIn("Личное", str(self.sent))

    async def test_identical_screen_is_not_duplicated(self):
        message = AsyncMock()
        message.photo = None
        message.edit_text.side_effect = TelegramBadRequest(
            method=EditMessageText(text="Test"), message="Bad Request: message is not modified"
        )
        await edit_or_answer(AsyncMock(message=message), "Test", keyboards.back_menu())
        message.answer.assert_not_awaited()

    async def test_feedback_buttons_and_stale_rating(self):
        record = {"id": 7, "product_id": 1, "user_id": 200, "status": "completed"}
        with patch.object(db, "get_order", return_value=record):
            rating = await self.feed(200, data="review:7")
            self.assertIsNone(await self.feed(200, data="review_rate:8:4"))
            comment = await self.feed(200, data=self.button(rating, "5"))
            self.assertIsNone(await self.feed(200, data="review_skip:8"))
            self.assertFalse(await db.review_exists(7))
            submit = self.button(comment, "без комментария")
            await self.feed(200, data=submit)
            await self.feed(200, data=submit)
            rows, _, _, total = await db.reviews_page(0)
            self.assertEqual(total, 1)
            self.assertEqual((rows[0]["rating"], rows[0]["comment"], rows[0]["user_id"]), (5, "", 200))

    async def test_long_reviews_fit_and_escape_markup(self):
        for n in range(6):
            await db.add_review(200, n, 1, 4, "<а>" + "я" * 997)
        first = await self.feed(100, data="adm:reviews")
        second = await self.feed(100, data=self.button(first, "›"))
        for view in (first, second):
            self.assertIn("&lt;а&gt;", view.text)
            self.assertLess(len(view.text), 4096)


if __name__ == "__main__":
    unittest.main()
