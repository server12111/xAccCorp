"""Офлайн-проверки конфиденциальности и уведомлений. Реальный Telegram не используется."""
import sqlite3
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher, Router
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app import backups, config, db, logs, texts, variables
from app.handlers import admin, privacy_router, start


class PrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        path = str(root / "shop.db")
        for changes in (
            patch.multiple(config, DATA_DIR=root, DB_PATH=path, LOG_CHAT_ID=-123,
                           LOG_TOPIC_ID=17, ADMIN_IDS=[101], BACKUP_KEEP=2),
            patch.multiple(db, DB_PATH=path, PROJECT_ROOT=root),
            patch.object(logs, "_err_seen", {}),
        ):
            changes.start()
            self.addCleanup(changes.stop)
        logs.reset_log_state()
        self.addCleanup(logs.reset_log_state)
        await db.init_db()
        self.bot = AsyncMock()
        self.state = AsyncMock()
        self.message = SimpleNamespace(
            from_user=SimpleNamespace(id=101, username="example"),
            text="Личное сообщение <тест> & данные", answer=AsyncMock(),
        )

    async def test_backup_stays_local_and_rotation_keeps_unrelated_files(self):
        await db.set_setting("private", "secret-marker")
        folder = config.DATA_DIR / "backups"
        folder.mkdir()
        other = folder / "shop-personal.db"
        other.touch()
        for _ in range(3):
            self.assertTrue(await backups.send_backup(self.bot))
        self.bot.send_document.assert_not_called()
        self.assertNotIn("secret-marker", str(self.bot.mock_calls))
        self.assertTrue(other.exists())
        copies = list(folder.glob("shop-2*.db"))
        self.assertEqual(len(copies), 2)
        for path in copies:
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            conn.close()

    async def test_failed_snapshot_preserves_previous_copy(self):
        path = await backups.make_backup()
        with patch.object(db, "backup_to", side_effect=OSError):
            with self.assertRaises(OSError):
                await backups.make_backup()
        self.assertTrue(path.exists())
        self.assertFalse(list(path.parent.glob("*.partial")))

    async def test_no_guessed_chat_or_personal_log_destination(self):
        self.bot.send_message.side_effect = RuntimeError()
        with self.assertLogs(logs.log, level="WARNING"):
            self.assertFalse(await logs.notify(self.bot, "SYSTEM", "test"))
        self.assertEqual({c.args[0] for c in self.bot.send_message.await_args_list}, {-123})
        self.assertIsNotNone(await variables.set_var("LOG_CHAT_ID", "123", bot=self.bot))
        self.bot.get_chat.assert_not_called()
        config.LOG_CHAT_ID = 123
        self.bot.reset_mock()
        self.assertFalse(await logs.notify(self.bot, "SYSTEM", "test"))
        self.bot.send_message.assert_not_called()

    async def test_error_has_no_context_or_secret(self):
        for _ in range(2):
            await logs.notify_error(self.bot, ValueError("secret-marker"), "private-context")
        self.bot.send_message.assert_awaited_once()
        self.assertNotIn("secret-marker", str(self.bot.mock_calls))
        self.assertNotIn("private-context", str(self.bot.mock_calls))
        self.assertIn("ValueError", self.bot.send_message.await_args.args[1])

    async def test_no_topic_retries_when_disabled(self):
        with patch.object(logs.asyncio, "sleep", new_callable=AsyncMock) as delay:
            await logs.ensure_all_topics(self.bot)
            config.LOG_CHAT_ID = 0
            config.LOG_TOPIC_ID = None
            await logs.ensure_all_topics(self.bot)
            delay.assert_not_called()

    async def test_support_text_only_sent_privately(self):
        await start.support_ticket_send(self.message, self.state, self.bot)
        private, group = self.bot.send_message.await_args_list
        self.assertEqual(private.args[0], 101)
        self.assertIn("&lt;тест&gt; &amp;", private.args[1])
        self.assertIn("reply_markup", private.kwargs)
        self.assertEqual(group.args[0], -123)
        self.assertNotIn("Личное сообщение", group.args[1])
        self.assertNotIn("reply_markup", group.kwargs)

    async def test_no_admin_no_false_confirmation(self):
        config.ADMIN_IDS = []
        await start.support_ticket_send(self.message, self.state, self.bot)
        self.assertIn("не удалось", self.message.answer.await_args.args[0])

    async def test_private_reply_cannot_be_sent_to_group(self):
        self.message.text = "/reply -123 PRIVATE"
        await admin.cmd_reply_ticket(self.message, self.bot)
        self.bot.send_message.assert_not_called()

    async def test_invalid_support_input_is_not_forwarded(self):
        for body in ("/unknown", "a" * 3501):
            self.message.text = body
            await start.support_ticket_send(self.message, self.state, self.bot)
        self.bot.send_message.assert_not_called()
        self.assertIsNone(await db.get_ticket(1))

    async def test_support_failure_does_not_close_ticket(self):
        tid = await db.create_ticket(202, "Вопрос")
        self.state.get_data.return_value = {"ticket_id": tid, "ticket_user": 202}
        self.bot.send_message.side_effect = RuntimeError()
        await admin.process_ticket_reply(self.message, self.state, self.bot)
        self.assertEqual((await db.get_ticket(tid))["status"], "open")
        self.assertIn("осталось открытым", self.message.answer.await_args.args[0])
        self.bot.send_message.side_effect = None
        await admin.process_ticket_reply(self.message, self.state, self.bot)
        self.assertEqual((await db.get_ticket(tid))["status"], "answered")
        self.assertNotIn("Личное сообщение", self.bot.send_message.await_args.args[1])

    async def test_group_callbacks_and_commands_never_reach_personal_handlers(self):
        dp = Dispatcher()
        dp.include_router(deepcopy(privacy_router))
        downstream = Router()
        seen = []

        @downstream.message()
        @downstream.callback_query()
        async def record(event):
            seen.append(event)

        dp.include_router(downstream)
        bot = Bot("123456:TEST")
        self.addAsyncCleanup(bot.session.close)
        user = User(id=101, is_bot=False, first_name="A")
        state = dp.fsm.get_context(bot=bot, chat_id=user.id, user_id=user.id)
        await state.set_state(admin.BroadcastState.text)
        await state.update_data(target=202)
        with patch.object(bot.session, "make_request", new_callable=AsyncMock) as request:
            for i, chat in enumerate((Chat(id=-123, type="group"), Chat(id=101, type="private"))):
                msg = Message(message_id=1, date=1, chat=chat, from_user=user, text="/menu")
                cb = CallbackQuery(id=str(i), from_user=user, chat_instance="x", message=msg, data="profile")
                await dp.feed_update(bot, Update(update_id=i * 2, message=msg))
                await dp.feed_update(bot, Update(update_id=i * 2 + 1, callback_query=cb))
            request.assert_awaited_once()
            self.assertEqual([type(event) for event in seen], [Message, CallbackQuery])
            self.assertIsNone(await state.get_state())
            self.assertEqual(await state.get_data(), {})
            await state.set_state(start.SupportState.message)
            await dp.feed_update(bot, Update(update_id=5, message=msg.model_copy(update={"text": "/cancel"})))
            self.assertIsNone(await state.get_state())
            self.assertEqual(len(seen), 2)

    def test_html_in_name_is_plain_text(self):
        user = dict(id=1, first_name="A <B> & C", username=None, reg_date="today", balance=0)
        self.assertIn("A &lt;B&gt; &amp; C", texts.profile_text(user, 0, 0))


if __name__ == "__main__":
    unittest.main()
