import os
import tempfile
import unittest
from argparse import Namespace

from cgv_client import Showtime
import time
from cgv_config import save_config, DEFAULTS, read_status
from cgv_watch import check_once, effective_args, format_alert, idle_wait, load_state, parse_interval, pending_patterns, scrub, should_poll, split_message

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
        return check_once(args or make_args(), state, notify, fetch=lambda *_: body, state_path=self.state_path,
                          status_path=os.path.join(self.tmp.name, "status.json"))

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


class ConfigDrivenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = os.path.join(self.tmp.name, "cfg.json")

    def test_alert_key_includes_movie_id(self):
        state = {"alerted": []}
        check_once(make_args(), state, Recorder(), fetch=lambda *_: read("cgv_20261220.html"))
        self.assertEqual(state["alerted"], ["26029800|20261220|CGV Vincom Royal City"])

    def test_other_movie_alerts_again(self):
        state = {"alerted": []}
        body = read("cgv_20261220.html")
        notify = Recorder()
        check_once(make_args(), state, notify, fetch=lambda *_: body)
        other = make_args()
        other.movie_id = "26025200"
        self.assertEqual(check_once(other, state, notify, fetch=lambda *_: body), "alerted")
        self.assertEqual(len(notify.texts), 2)

    def test_status_written(self):
        st = os.path.join(self.tmp.name, "status.json")
        check_once(make_args(), {"alerted": []}, Recorder(), fetch=lambda *_: read("cgv_20261220.html"), status_path=st)
        self.assertEqual(read_status(st)["result"], "alerted")
        self.assertEqual(read_status(st)["cinemas"], 2)
        check_once(make_args(), {"alerted": []}, Recorder(), fetch=lambda *_: read("cgv_blocked.html"), status_path=st)
        self.assertEqual(read_status(st)["result"], "blocked")

    def test_effective_args_reads_config(self):
        save_config(self.cfg, dict(DEFAULTS, date="20261225", cinemas=["A", "B"], interval_s=1800))
        a = effective_args(self.cfg, DEFAULTS)
        self.assertEqual((a.date, a.cinema, a.interval_s, a.movie_id), ("20261225", ["A", "B"], 1800, "26029800"))

    def test_effective_args_survives_corrupt_file(self):
        with open(self.cfg, "w") as f:
            f.write("garbage")
        self.assertEqual(effective_args(self.cfg, DEFAULTS).cinema, DEFAULTS["cinemas"])

    def test_should_poll(self):
        args = make_args()
        done = {"alerted": ["26029800|20261220|CGV Vincom Royal City"]}
        self.assertTrue(should_poll(args, {"alerted": []}, False))
        self.assertFalse(should_poll(args, done, False))
        self.assertTrue(should_poll(args, done, True))

    def test_idle_wait_times_out_without_change(self):
        save_config(self.cfg, DEFAULTS)
        start = time.time()
        self.assertFalse(idle_wait(0.2, self.cfg, tick=0.05))
        self.assertGreaterEqual(time.time() - start, 0.19)

    def test_idle_wait_wakes_on_config_change(self):
        save_config(self.cfg, DEFAULTS)
        os.utime(self.cfg, (1, 1))
        calls = {"n": 0}

        def fake_sleep(_):
            calls["n"] += 1
            if calls["n"] == 2:
                save_config(self.cfg, dict(DEFAULTS, interval_s=1800))

        self.assertTrue(idle_wait(60, self.cfg, tick=1, sleep=fake_sleep))
        self.assertLess(calls["n"], 5)


class AlertTextTests(unittest.TestCase):
    def test_alert_text_has_time_and_link(self):
        shows = [Showtime("11:50", "Rạp GOLDCLASS", "2D Phụ Đề Việt",
                          "https://www.cgv.vn/default/cinemas/booking/tickets/site/054/seq/15514286/dy/20261220")]
        text = format_alert("20261220", "CGV Vincom Royal City", shows)
        for needle in ("Vincom Royal City", "11:50", "GOLDCLASS", "20/12/2026", "/site/054/seq/15514286"):
            self.assertIn(needle, text)


class TelegramLimitTests(unittest.TestCase):
    """Regression: 17/12 Royal City had 44 showtimes -> 5307-char alert -> Telegram 400 on every poll."""

    def big_showtimes(self):
        rooms = [("Rạp GOLDCLASS", "2D Phụ Đề Việt"), ("Rạp 3D", "3D Phụ Đề Việt"), ("Rạp LAMOUR", "3D Phụ Đề Việt"),
                 ("Rạp SCREENX", "SCREENX-2D Phụ Đề Việt"), ("Rạp 2D", "2D Phụ Đề Việt")]
        out = []
        for i in range(44):
            room, fmt = rooms[i % len(rooms)]
            out.append(Showtime(f"{8 + i % 15:02d}:{(i * 7) % 60:02d}", room, fmt,
                                f"https://www.cgv.vn/default/cinemas/booking/tickets/site/054/seq/{15539100 + i}/dy/20261221"))
        return out

    def test_alert_for_many_showtimes_fits_one_message(self):
        shows = self.big_showtimes()
        text = format_alert("20261221", "CGV Vincom Royal City", shows, "AVENGERS: NGÀY TẬN THẾ 2026")
        self.assertLessEqual(len(text), 4096)
        for s in shows:
            self.assertIn(s.time, text)
        self.assertIn(shows[0].url, text)

    def test_alert_groups_by_room_and_format(self):
        shows = self.big_showtimes()
        text = format_alert("20261221", "CGV Vincom Royal City", shows)
        self.assertEqual(text.count("GOLDCLASS"), 1)

    def test_split_message_keeps_lines_and_limit(self):
        text = "\n".join(f"line {i} " + "x" * 50 for i in range(300))
        parts = split_message(text, limit=1000)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 1000 for p in parts))
        self.assertEqual("\n".join(parts), text)

    def test_split_message_short_text_untouched(self):
        self.assertEqual(split_message("abc", 4000), ["abc"])

    def test_scrub_hides_bot_token(self):
        err = "400 Client Error: Bad Request for url: https://api.telegram.org/bot1935630517:AAH_SLCc-elmcdvDS/sendMessage"
        out = scrub(err)
        self.assertNotIn("AAH_SLCc", out)
        self.assertNotIn("1935630517", out)
        self.assertIn("sendMessage", out)


if __name__ == "__main__":
    unittest.main()
