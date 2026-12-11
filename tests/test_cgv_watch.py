import os
import tempfile
import unittest
from argparse import Namespace

from cgv_client import Showtime
from cgv_watch import check_once, format_alert, load_state, parse_interval, pending_patterns

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def read(name: str) -> str:
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def make_args(date="20261220", cinema=None):
    return Namespace(movie_id="26029800", date=date, cinema=cinema or ["Vincom Royal City"])


class Recorder:
    def __init__(self, fail=False):
        self.texts = []
        self.fail = fail

    def __call__(self, text):
        if self.fail:
            raise RuntimeError("telegram down")
        self.texts.append(text)


class IntervalTests(unittest.TestCase):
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


class CheckOnceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = os.path.join(self.tmp.name, "state.json")
        self.addCleanup(self.tmp.cleanup)

    def run_check(self, body, notify, state=None, args=None):
        state = load_state(self.state_path) if state is None else state
        return check_once(args or make_args(), state, notify, fetch=lambda *_: body, state_path=self.state_path)

    def test_alert_once_then_silent(self):
        notify = Recorder()
        self.assertEqual(self.run_check(read("cgv_20261220.html"), notify), "alerted")
        self.assertEqual(self.run_check(read("cgv_20261220.html"), notify), "none")
        self.assertEqual(len(notify.texts), 1)

    def test_blocked_is_not_open(self):
        notify = Recorder()
        self.assertEqual(self.run_check(read("cgv_blocked.html"), notify), "blocked")
        self.assertEqual(notify.texts, [])

    def test_empty_is_none(self):
        notify = Recorder()
        self.assertEqual(self.run_check(read("cgv_empty.html"), notify), "none")

    def test_wishlist_cinema_absent_is_none(self):
        notify = Recorder()
        self.assertEqual(self.run_check(read("cgv_20261221.html"), notify, args=make_args("20261221")), "none")
        self.assertEqual(notify.texts, [])

    def test_restart_does_not_realert(self):
        notify = Recorder()
        self.run_check(read("cgv_20261220.html"), notify)
        fresh_state = load_state(self.state_path)
        self.assertEqual(self.run_check(read("cgv_20261220.html"), notify, state=fresh_state), "none")
        self.assertEqual(len(notify.texts), 1)

    def test_notify_failure_not_marked(self):
        self.assertEqual(self.run_check(read("cgv_20261220.html"), Recorder(fail=True)), "error")
        self.assertEqual(load_state(self.state_path), {"alerted": []})
        notify = Recorder()
        self.assertEqual(self.run_check(read("cgv_20261220.html"), notify), "alerted")

    def test_fetch_exception_is_error(self):
        def boom(*_):
            raise OSError("network")
        state = load_state(self.state_path)
        self.assertEqual(check_once(make_args(), state, Recorder(), fetch=boom, state_path=self.state_path), "error")

    def test_pending_patterns(self):
        notify = Recorder()
        args = make_args(cinema=["Vincom Royal City", "Landmark 81"])
        self.run_check(read("cgv_20261220.html"), notify, args=args)
        self.assertEqual(pending_patterns(args, load_state(self.state_path)), ["Landmark 81"])

    def test_corrupt_state_file_resets(self):
        with open(self.state_path, "w") as f:
            f.write("{not json")
        self.assertEqual(load_state(self.state_path), {"alerted": []})


class AlertTextTests(unittest.TestCase):
    def test_alert_text_has_time_and_link(self):
        shows = [Showtime("11:50", "Rạp GOLDCLASS", "2D Phụ Đề Việt",
                          "https://www.cgv.vn/default/cinemas/booking/tickets/site/054/seq/15514286/dy/20261220")]
        text = format_alert("20261220", "CGV Vincom Royal City", shows)
        for needle in ("Vincom Royal City", "11:50", "GOLDCLASS", "20/12/2026", "/site/054/seq/15514286"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
