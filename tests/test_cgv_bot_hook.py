"""Hook test for /cgv in the xeca bot. The bot module needs Python >= 3.10 (PEP 604 annotations at def time)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

from cgv_config import load_config

try:
    import xeca_telegram_bot as bot_mod
except TypeError:  # local Python 3.9
    bot_mod = None

from tests.test_cgv_control import FakeNet


@unittest.skipIf(bot_mod is None, "xeca_telegram_bot needs Python >= 3.10")
class BotHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        self.bot = bot_mod.Bot("TOKEN", "42", os.path.join(d, "xeca.json"), ".env")
        self.bot.cgv_paths = bot_mod.cgv_control.Paths(os.path.join(d, "c.json"), os.path.join(d, "s.json"),
                                                       os.path.join(d, "st.json"))
        self.bot.cgv_net = FakeNet()
        self.sent = []
        self.bot.send = lambda text, parse_mode=None, reply_markup=None: self.sent.append((text, reply_markup))

    def test_dispatch_cgv_poll(self):
        reply = self.bot.dispatch("/cgv poll 30m")
        self.assertIn("30 phút", reply)
        self.assertEqual(load_config(self.bot.cgv_paths.config)["interval_s"], 1800)

    def test_dispatch_cgv_movie_sends_buttons(self):
        self.assertEqual(self.bot.dispatch("/cgv movie"), "")
        self.assertEqual(self.sent[0][1]["inline_keyboard"][0][0]["callback_data"], "cgvmovie:26025200")

    def test_callback_selects_movie_for_authorised_chat_only(self):
        with mock.patch.object(bot_mod.requests, "post"):
            self.bot.handle_callback_query({"id": "1", "from": {"id": 999}, "data": "cgvmovie:26028100"})
            self.assertEqual(load_config(self.bot.cgv_paths.config)["movie_id"], "26029800")  # unchanged
            self.bot.handle_callback_query({"id": "2", "from": {"id": 42}, "data": "cgvmovie:26028100"})
        self.assertEqual(load_config(self.bot.cgv_paths.config)["movie_id"], "26028100")

    def test_help_and_menu_mention_cgv(self):
        self.assertIn("/cgv", self.bot.cmd_help())
        self.assertIn("cgv", [c["command"] for c in bot_mod.BOT_COMMANDS])


if __name__ == "__main__":
    unittest.main()
