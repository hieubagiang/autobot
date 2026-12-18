import json
import os
import tempfile
import unittest
from unittest import mock

from cgv_import_session import build_storage_state, import_cookies, parse_cookie_input


class ParseTests(unittest.TestCase):
    def test_raw_cookie_header_value(self):
        self.assertEqual(parse_cookie_input("frontend=abc; TS01=x=y==; _ga=GA1.1.2"),
                         {"frontend": "abc", "TS01": "x=y==", "_ga": "GA1.1.2"})

    def test_cookie_header_line_with_prefix(self):
        self.assertEqual(parse_cookie_input("Cookie: a=1; b=2\n"), {"a": "1", "b": "2"})

    def test_curl_with_dash_b(self):
        curl = "curl 'https://www.cgv.vn/x' \\\n  -H 'Accept: */*' \\\n  -b 'frontend=abc; TS6a=def' \\\n  -H 'DNT: 1'"
        self.assertEqual(parse_cookie_input(curl), {"frontend": "abc", "TS6a": "def"})

    def test_curl_with_cookie_header_and_ansi_quote(self):
        curl = "curl 'https://www.cgv.vn/x' -H $'cookie: frontend=abc; k=v' -H 'DNT: 1'"
        self.assertEqual(parse_cookie_input(curl), {"frontend": "abc", "k": "v"})

    def test_curl_without_cookies_is_empty_not_garbage(self):
        self.assertEqual(parse_cookie_input("curl 'https://www.cgv.vn/x' -H 'Accept: */*'"), {})

    def test_empty(self):
        self.assertEqual(parse_cookie_input("   \n"), {})


class BuildTests(unittest.TestCase):
    def test_storage_state_shape_for_playwright(self):
        st = build_storage_state({"frontend": "abc"})
        self.assertEqual(st["origins"], [])
        c = st["cookies"][0]
        self.assertEqual((c["name"], c["value"], c["domain"], c["path"]), ("frontend", "abc", "www.cgv.vn", "/"))
        for key in ("expires", "httpOnly", "secure", "sameSite"):
            self.assertIn(key, c)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "session.json")

    def test_writes_private_file_and_reports_check(self):
        with mock.patch("cgv_import_session.check_session", return_value="ok"):
            msg = import_cookies("frontend=abc; x=1", self.path)
        self.assertIn("còn hiệu lực", msg)
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        self.assertEqual(json.load(open(self.path))["cookies"][0]["name"], "frontend")
        self.assertNotIn("abc", msg)  # values are never printed

    def test_expired_message_explains_possible_ip_binding(self):
        with mock.patch("cgv_import_session.check_session", return_value="expired"):
            msg = import_cookies("frontend=abc", self.path)
        self.assertIn("IP", msg)

    def test_no_cookies_refused_and_nothing_written(self):
        msg = import_cookies("curl 'https://x' -H 'A: b'", self.path)
        self.assertIn("❌", msg)
        self.assertFalse(os.path.exists(self.path))

    def test_missing_frontend_cookie_warns(self):
        with mock.patch("cgv_import_session.check_session", return_value="expired"):
            msg = import_cookies("a=1; b=2", self.path)
        self.assertIn("frontend", msg)


if __name__ == "__main__":
    unittest.main()
