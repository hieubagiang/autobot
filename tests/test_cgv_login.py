import json
import os
import queue
import tempfile
import unittest
from unittest import mock

from cgv_login import LoginFlow, LoginManager, LoginResult, classify_error
from cgv_session import check_session


class FakeDriver:
    def __init__(self, results, fail_open=None):
        self.results = list(results)
        self.closed = False
        self.saved = None
        self.submitted = []
        self.refreshed = 0
        self.fail_open = fail_open
        self.opened_with = None

    def open_login(self, email, password):
        if self.fail_open:
            raise RuntimeError(self.fail_open)
        self.opened_with = (email, password)
        return b"PNG0"

    def refresh_captcha(self):
        self.refreshed += 1
        return b"PNG-R%d" % self.refreshed

    def submit(self, text):
        self.submitted.append(text)
        return self.results.pop(0)

    def save_state(self, path):
        self.saved = path

    def close(self):
        self.closed = True


def run_flow(driver, commands, **kw):
    events = []
    answers = queue.Queue()
    for c in commands:
        answers.put(c)
    flow = LoginFlow(lambda: driver, "me@example.com", "s3cret-pw", lambda kind, **d: events.append((kind, d)),
                     answers, "state.json", idle_timeout=kw.pop("idle_timeout", 0.05), **kw)
    flow.run()
    return events


def kinds(events):
    return [k for k, _ in events]


class LoginFlowTests(unittest.TestCase):
    def test_success_saves_state_and_closes(self):
        d = FakeDriver([LoginResult("ok")])
        ev = run_flow(d, [("answer", "AB12")])
        self.assertEqual(kinds(ev), ["captcha", "success"])
        self.assertEqual(d.saved, "state.json")
        self.assertEqual(d.submitted, ["AB12"])
        self.assertEqual(d.opened_with, ("me@example.com", "s3cret-pw"))
        self.assertTrue(d.closed)

    def test_bad_captcha_twice_then_ok(self):
        d = FakeDriver([LoginResult("bad_captcha", png=b"N1"), LoginResult("bad_captcha", png=b"N2"), LoginResult("ok")])
        ev = run_flow(d, [("answer", "a"), ("answer", "b"), ("answer", "c")])
        self.assertEqual(kinds(ev), ["captcha", "captcha", "captcha", "success"])
        self.assertEqual(ev[1][1]["attempt"], 2)
        self.assertEqual(ev[1][1]["png"], b"N1")
        self.assertIn("sai", ev[1][1]["note"].lower())

    def test_three_bad_captchas_fail(self):
        d = FakeDriver([LoginResult("bad_captcha", png=b"x")] * 3)
        ev = run_flow(d, [("answer", "a")] * 3)
        self.assertEqual(kinds(ev)[-1], "failed")
        self.assertIsNone(d.saved)
        self.assertTrue(d.closed)

    def test_refresh_emits_new_captcha(self):
        d = FakeDriver([LoginResult("ok")])
        ev = run_flow(d, [("refresh",), ("answer", "z")])
        self.assertEqual(kinds(ev), ["captcha", "captcha", "success"])
        self.assertEqual(ev[1][1]["png"], b"PNG-R1")

    def test_cancel_closes_browser(self):
        d = FakeDriver([])
        ev = run_flow(d, [("cancel",)])
        self.assertEqual(kinds(ev), ["captcha", "cancelled"])
        self.assertTrue(d.closed)

    def test_idle_timeout_closes_browser(self):
        d = FakeDriver([])
        ev = run_flow(d, [])
        self.assertEqual(kinds(ev), ["captcha", "timeout"])
        self.assertTrue(d.closed)

    def test_credentials_failure_reported_without_password(self):
        d = FakeDriver([LoginResult("failed", detail="Sai mật khẩu s3cret-pw")])
        ev = run_flow(d, [("answer", "a")])
        self.assertEqual(kinds(ev)[-1], "failed")
        self.assertNotIn("s3cret-pw", json.dumps(ev[-1][1], default=str))

    def test_driver_exception_becomes_scrubbed_error(self):
        d = FakeDriver([], fail_open="boom with s3cret-pw inside")
        ev = run_flow(d, [])
        self.assertEqual(kinds(ev), ["error"])
        self.assertNotIn("s3cret-pw", ev[0][1]["detail"])


class ClassifyErrorTests(unittest.TestCase):
    def test_wrong_captcha_message_seen_on_cgv(self):
        self.assertEqual(classify_error("Sai mã bảo mật."), "bad_captcha")  # observed live 17/12/2026
        self.assertEqual(classify_error("Vui lòng nhập ký tự bên dưới"), "bad_captcha")

    def test_other_errors_are_failures(self):
        self.assertEqual(classify_error("Email hoặc mật khẩu không đúng"), "failed")
        self.assertEqual(classify_error("Tài khoản bị khoá"), "failed")


class ManagerTests(unittest.TestCase):
    def make(self, creds=("a@b.c", "pw")):
        self.events = []
        self.driver = FakeDriver([LoginResult("ok")])
        return LoginManager(lambda kind, **d: self.events.append(kind), lambda: self.driver,
                            lambda: creds, "state.json", idle_timeout=2)

    def test_refuses_without_credentials(self):
        m = self.make(creds=(None, None))
        text = m.start()
        self.assertIn("CGV_EMAIL", text)
        self.assertFalse(m.running())
        self.assertIsNone(self.driver.opened_with)

    def test_second_start_does_not_start_second_browser(self):
        m = self.make()
        self.assertIn("🔐", m.start())
        text = m.start()
        self.assertIn("đang", text.lower())
        m.cancel()
        m.join(3)

    def test_waiting_only_while_awaiting_captcha(self):
        m = self.make()
        self.assertFalse(m.waiting())
        m.start()
        for _ in range(100):
            if m.waiting():
                break
            import time; time.sleep(0.02)
        self.assertTrue(m.waiting())
        m.answer("XY")
        m.join(3)
        self.assertFalse(m.waiting())
        self.assertIn("success", self.events)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "s.json")

    def write_state(self):
        with open(self.path, "w") as f:
            json.dump({"cookies": [{"name": "frontend", "value": "abc", "domain": "www.cgv.vn", "path": "/"}],
                       "origins": []}, f)

    def fake_http(self, status, location="", text=""):
        resp = mock.Mock(status_code=status, headers={"Location": location}, text=text)
        http = mock.Mock()
        http.get.return_value = resp
        return http

    def test_no_file_is_none(self):
        self.assertEqual(check_session(self.path, http=self.fake_http(200)), "none")

    def test_200_is_ok_and_sends_cookies(self):
        self.write_state()
        http = self.fake_http(200)
        self.assertEqual(check_session(self.path, http=http), "ok")
        self.assertEqual(http.get.call_args.kwargs["cookies"], {"frontend": "abc"})

    def test_200_waf_rejection_page_is_not_ok(self):
        self.write_state()
        page = "<html><head><title>Request Rejected</title></head><body>The requested URL was rejected.</body></html>"
        self.assertEqual(check_session(self.path, http=self.fake_http(200, text=page)), "error")

    def test_redirect_to_login_is_expired(self):
        self.write_state()
        self.assertEqual(check_session(self.path, http=self.fake_http(302, "https://www.cgv.vn/default/customer/account/login/")), "expired")

    def test_network_error_is_error(self):
        self.write_state()
        http = mock.Mock()
        http.get.side_effect = OSError("down")
        self.assertEqual(check_session(self.path, http=http), "error")

    def test_corrupt_state_is_none(self):
        with open(self.path, "w") as f:
            f.write("{bad")
        self.assertEqual(check_session(self.path, http=self.fake_http(200)), "none")


if __name__ == "__main__":
    unittest.main()
