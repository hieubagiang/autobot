"""Hook test for /cgv in the xeca bot. The bot module needs Python >= 3.10 (PEP 604 annotations at def time)."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

from cgv_config import load_config

try:
    import xeca_telegram_bot as bot_mod
except TypeError:  # local Python 3.9
    bot_mod = None

from cgv_login import LoginManager, LoginResult
from tests.test_cgv_control import FakeNet
from tests.test_cgv_login import FakeDriver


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
        self.photos = []
        self.bot.send = lambda text, parse_mode=None, reply_markup=None: self.sent.append((text, reply_markup))
        self.bot.send_photo = lambda png, caption, reply_markup=None: self.photos.append((png, caption, reply_markup))
        self.driver = FakeDriver([LoginResult("ok")])
        self.bot.cgv_login = LoginManager(self.bot.cgv_login_event, lambda: self.driver, lambda: ("a@b.c", "pw"),
                                          os.path.join(d, "session.json"), idle_timeout=3)

    def wait_for(self, cond, timeout=3):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.02)
        return False

    def msg(self, text, from_id=42):
        self.bot.handle_message({"from": {"id": from_id}, "text": text})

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

    def test_default_login_manager_rereads_env_file(self):
        env = os.path.join(self.tmp.name, "env")
        open(env, "w").write("X=1\n")
        bot = bot_mod.Bot("TOKEN", "42", os.path.join(self.tmp.name, "x.json"), env)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(bot.cgv_login._creds(), (None, None))
            open(env, "a").write("CGV_EMAIL=a@b.c\nCGV_PASSWORD=pw\n")  # edited after the bot started
            self.assertEqual(bot.cgv_login._creds(), ("a@b.c", "pw"))

    def test_login_without_credentials_explains(self):
        self.bot.cgv_login = LoginManager(self.bot.cgv_login_event, lambda: self.driver, lambda: (None, None), "s.json")
        self.assertIn("CGV_EMAIL", self.bot.dispatch("/cgv login"))

    def test_login_flow_sends_captcha_photo_and_typed_text_is_the_answer(self):
        self.assertIn("🔐", self.bot.dispatch("/cgv login"))
        self.assertTrue(self.wait_for(lambda: self.photos))
        png, caption, markup = self.photos[0]
        self.assertEqual(png, b"PNG0")
        self.assertIn("Captcha", caption)
        data = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        self.assertEqual(data, ["cgvlogin:refresh", "cgvlogin:cancel"])
        self.msg("XK92B")
        self.assertTrue(self.wait_for(lambda: any("✅" in s[0] for s in self.sent)))
        self.assertEqual(self.driver.submitted, ["XK92B"])
        self.assertTrue(self.driver.closed)

    def test_text_is_not_captcha_when_not_waiting_and_commands_pass_through(self):
        mgr = mock.Mock()
        mgr.waiting.return_value = False
        self.bot.cgv_login = mgr
        self.msg("hello")
        mgr.answer.assert_not_called()
        mgr.waiting.return_value = True
        self.msg("/cgv poll 30m")
        mgr.answer.assert_not_called()
        self.assertEqual(load_config(self.bot.cgv_paths.config)["interval_s"], 1800)

    def test_unauthorised_text_never_reaches_login(self):
        mgr = mock.Mock()
        mgr.waiting.return_value = True
        self.bot.cgv_login = mgr
        self.msg("AB12", from_id=999)
        mgr.answer.assert_not_called()

    def test_callbacks_refresh_and_cancel(self):
        mgr = mock.Mock()
        self.bot.cgv_login = mgr
        with mock.patch.object(bot_mod.requests, "post"):
            self.bot.handle_callback_query({"id": "1", "from": {"id": 42}, "data": "cgvlogin:refresh"})
            self.bot.handle_callback_query({"id": "2", "from": {"id": 42}, "data": "cgvlogin:cancel"})
            self.bot.handle_callback_query({"id": "3", "from": {"id": 999}, "data": "cgvlogin:cancel"})
        mgr.refresh.assert_called_once()
        mgr.cancel.assert_called_once()

    def test_slash_cancel_cancels_login(self):
        self.bot.dispatch("/cgv login")
        self.assertTrue(self.wait_for(lambda: self.bot.cgv_login.waiting()))
        self.assertEqual(self.bot.dispatch("/cancel"), "Đã huỷ.")
        self.bot.cgv_login.join(3)
        self.assertTrue(self.driver.closed)

    def test_seatdump_requires_session(self):
        self.bot.cgv_net.session = "expired"
        self.assertIn("/cgv login", self.bot.dispatch("/cgv seatdump"))

    def test_seatdump_runs_and_reports(self):
        self.bot.cgv_net.session = "ok"
        url = "https://www.cgv.vn/default/cinemas/booking/tickets/site/054/seq/15514286/dy/20261220"
        calls = []
        self.bot.cgv_dump_fn = lambda u, state, out: calls.append(u) or {
            "status": 200, "final_url": u, "login_redirect": False, "html_bytes": 1234, "seat_markers": 7, "xhr": 3,
            "dir": "data/cgv_dump/15514286"}
        self.assertIn("⏳", self.bot.dispatch("/cgv seatdump " + url))
        self.assertTrue(self.wait_for(lambda: any("15514286" in s[0] and "XHR" in s[0] for s in self.sent)))
        self.assertEqual(calls, [url])

    def test_help_and_menu_mention_cgv(self):
        self.assertIn("/cgv", self.bot.cmd_help())
        self.assertIn("cgv", [c["command"] for c in bot_mod.BOT_COMMANDS])


if __name__ == "__main__":
    unittest.main()
