import json
import os
import tempfile
import unittest
from datetime import date
from unittest import mock

from cgv_config import (
    DEFAULTS,
    load_config,
    parse_cgv_date,
    parse_interval,
    cgv_credentials,
    read_status,
    save_config,
    update_config,
    write_status,
)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "cfg.json")

    def test_missing_file_gives_defaults(self):
        self.assertEqual(load_config(self.path), DEFAULTS)

    def test_fallback_used_when_missing(self):
        fb = dict(DEFAULTS, date="20261225")
        self.assertEqual(load_config(self.path, fb)["date"], "20261225")

    def test_corrupt_file_gives_fallback(self):
        with open(self.path, "w") as f:
            f.write("{nope")
        self.assertEqual(load_config(self.path), DEFAULTS)

    def test_invalid_field_types_fall_back_per_field(self):
        with open(self.path, "w") as f:
            json.dump({"movie_id": 123, "date": "20261222", "cinemas": [], "interval_s": 5}, f)
        cfg = load_config(self.path)
        self.assertEqual(cfg["date"], "20261222")
        self.assertEqual(cfg["movie_id"], DEFAULTS["movie_id"])
        self.assertEqual(cfg["cinemas"], DEFAULTS["cinemas"])
        self.assertEqual(cfg["interval_s"], DEFAULTS["interval_s"])

    def test_round_trip_and_update_keeps_other_fields(self):
        save_config(self.path, dict(DEFAULTS, cinemas=["Landmark 81"]))
        cfg = update_config(self.path, interval_s=1800)
        self.assertEqual(cfg["interval_s"], 1800)
        self.assertEqual(load_config(self.path)["cinemas"], ["Landmark 81"])

    def test_status_round_trip(self):
        p = os.path.join(self.tmp.name, "st.json")
        self.assertEqual(read_status(p), {})
        write_status(p, result="none", cinemas=51)
        self.assertEqual(read_status(p)["cinemas"], 51)
        self.assertIn("at", read_status(p))


class CredentialsTests(unittest.TestCase):
    """Regression 17/12: bot read CGV_* from os.environ loaded at startup, so a .env edited afterwards was ignored."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = os.path.join(self.tmp.name, ".env")

    def test_reads_file_fresh_each_call(self):
        with open(self.env, "w") as f:
            f.write("TELEGRAM_BOT_TOKEN=x\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cgv_credentials(self.env), (None, None))
            with open(self.env, "a") as f:
                f.write("CGV_EMAIL=me@example.com\nCGV_PASSWORD=pa=ss#w0rd\n")
            self.assertEqual(cgv_credentials(self.env), ("me@example.com", "pa=ss#w0rd"))

    def test_strips_quotes_and_ignores_comments(self):
        with open(self.env, "w") as f:
            f.write("# c\nCGV_EMAIL=\"me@example.com\"\nCGV_PASSWORD='pw'\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cgv_credentials(self.env), ("me@example.com", "pw"))

    def test_missing_file_falls_back_to_environment(self):
        with mock.patch.dict(os.environ, {"CGV_EMAIL": "e", "CGV_PASSWORD": "p"}, clear=True):
            self.assertEqual(cgv_credentials(os.path.join(self.tmp.name, "nope")), ("e", "p"))


class ParseTests(unittest.TestCase):
    def test_parse_interval_presets(self):
        self.assertEqual(parse_interval("1m"), 60)
        self.assertEqual(parse_interval("30m"), 1800)
        self.assertEqual(parse_interval("45"), 45)

    def test_parse_interval_rejects(self):
        for bad in ("0", "10s", "abc", "10", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as cm:
                    parse_interval(bad)
                self.assertIn("interval", str(cm.exception))

    def test_parse_cgv_date(self):
        today = date(2026, 12, 11)
        self.assertEqual(parse_cgv_date("22/12", today), "20261222")
        self.assertEqual(parse_cgv_date("22/12/2026", today), "20261222")
        self.assertEqual(parse_cgv_date("20261222", today), "20261222")
        self.assertEqual(parse_cgv_date("11/12", today), "20261211")
        self.assertEqual(parse_cgv_date("05/01", today), "20270105")
        for bad in ("31/02", "abc", "", "2026-12-22", "32/12/2026"):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_cgv_date(bad, today))


if __name__ == "__main__":
    unittest.main()
