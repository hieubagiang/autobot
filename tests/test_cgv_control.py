import os
import tempfile
import unittest
from datetime import date

import cgv_control
from cgv_client import parse_movie_page, parse_movie_url, parse_now_showing
from cgv_config import DEFAULTS, load_config, save_config
from cgv_control import Paths, handle, resolve_seat_url, select_movie
from cgv_dump import is_booking_url

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
TODAY = date(2026, 12, 11)


def read(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


class FakeNet:
    def __init__(self, schedules=None):
        self.calls = []
        self.schedules = schedules if schedules is not None else {
            "20261221": read("cgv_20261221.html"),
            "20261220": read("cgv_20261220.html"),
        }

    session = "none"

    def session_status(self, path):
        self.calls.append(("session",))
        return self.session

    def movie_page(self, url):
        self.calls.append(("movie_page", url))
        return read("cgv_movie_page.html")

    def now_showing(self):
        self.calls.append(("now_showing",))
        return read("cgv_now_showing.html")

    def schedule(self, movie_id, day):
        self.calls.append(("schedule", movie_id, day))
        return self.schedules.get(day, read("cgv_empty.html"))


class ClientParsingTests(unittest.TestCase):
    def test_parse_movie_url(self):
        self.assertEqual(parse_movie_url("https://www.cgv.vn/default/avengers-doomsday.html?x=1"),
                         "https://www.cgv.vn/default/avengers-doomsday.html")
        for bad in ("https://evil.com/default/a.html", "http://www.cgv.vn/default/a.html",
                    "https://www.cgv.vn.evil.com/default/a.html", "https://www.cgv.vn/default/movies/now-showing.html",
                    "avengers", ""):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_movie_url(bad))

    def test_parse_movie_page(self):
        self.assertEqual(parse_movie_page(read("cgv_movie_page.html")), ("26029800", "AVENGERS: NGÀY TẬN THẾ 2026"))
        self.assertIsNone(parse_movie_page("<html><title>x | CGV</title></html>"))

    def test_parse_now_showing_skips_entries_without_id(self):
        html = read("cgv_now_showing.html") + (
            '<li class="film-lists item"><h2 class="product-name"><a href="x" title="CHUA MO">CHUA MO</a></h2></li>'
        )
        self.assertEqual(parse_now_showing(html), [("26025200", "MẸ MÌN: GIAO KÈO VỚI QUỶ"), ("26028100", "TRẠI GIAM HẠNH PHÚC")])


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        self.paths = Paths(os.path.join(d, "cfg.json"), os.path.join(d, "st.json"), os.path.join(d, "state.json"))
        self.net = FakeNet()

    def run_cmd(self, rest, net=None):
        return handle(rest, self.paths, net or self.net, TODAY)

    def cfg(self):
        return load_config(self.paths.config)

    def test_status_shows_config(self):
        text, markup = self.run_cmd("")
        for needle in ("AVENGERS", "26029800", "21/12/2026", "Vincom Royal City", "1 phút"):
            self.assertIn(needle, text)
        self.assertEqual(self.net.calls, [("session",)])  # only the cheap session check; no schedule/page fetches

    def test_status_shows_session_line(self):
        for state, needle in (("none", "chưa đăng nhập"), ("ok", "còn hiệu lực"), ("expired", "hết hạn"), ("error", "không kiểm tra")):
            with self.subTest(state=state):
                self.net.session = state
                self.assertIn(needle, self.run_cmd("")[0])
                self.assertIn("/cgv login", self.run_cmd("")[0])

    def test_is_booking_url(self):
        self.assertTrue(is_booking_url("https://www.cgv.vn/default/cinemas/booking/tickets/site/054/seq/15514286/dy/20261220"))
        for bad in ("https://evil.com/default/cinemas/booking/tickets/x", "http://www.cgv.vn/default/cinemas/booking/tickets/x",
                    "https://www.cgv.vn/default/customer/account/", ""):
            with self.subTest(bad=bad):
                self.assertFalse(is_booking_url(bad))

    def test_seat_url_default_is_first_wishlist_showtime(self):
        save_config(self.paths.config, dict(DEFAULTS, date="20261220"))
        url, err = resolve_seat_url("", self.paths, self.net)
        self.assertIsNone(err)
        self.assertTrue(url.endswith("/site/054/seq/15514286/dy/20261220"))

    def test_seat_url_explicit_valid_and_foreign(self):
        good = "https://www.cgv.vn/default/cinemas/booking/tickets/site/054/seq/1/dy/20261220"
        self.assertEqual(resolve_seat_url(good, self.paths, self.net), (good, None))
        url, err = resolve_seat_url("https://evil.com/x", self.paths, self.net)
        self.assertIsNone(url)
        self.assertIn("❌", err)
        self.assertEqual(self.net.calls, [])

    def test_seat_url_no_wishlist_cinema_on_date(self):
        url, err = resolve_seat_url("", self.paths, self.net)  # 21/12 fixture has no Royal City
        self.assertIsNone(url)
        self.assertIn("❌", err)

    def test_poll_saved_and_rejected(self):
        self.assertIn("30 phút", self.run_cmd("poll 30m")[0])
        self.assertEqual(self.cfg()["interval_s"], 1800)
        text, _ = self.run_cmd("poll 5")
        self.assertIn("❌", text)
        self.assertEqual(self.cfg()["interval_s"], 1800)

    def test_movie_list_has_buttons(self):
        text, markup = self.run_cmd("movie")
        data = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        self.assertEqual(data, ["cgvmovie:26025200", "cgvmovie:26028100"])

    def test_movie_link_shows_title_and_confirm(self):
        text, markup = self.run_cmd("movie https://www.cgv.vn/default/avengers-doomsday.html")
        self.assertIn("AVENGERS: NGÀY TẬN THẾ 2026", text)
        self.assertEqual(markup["inline_keyboard"][0][0]["callback_data"], "cgvmovie:26029800")

    def test_movie_link_rejects_foreign_host_without_request(self):
        text, markup = self.run_cmd("movie https://evil.com/default/x.html")
        self.assertIn("❌", text)
        self.assertIsNone(markup)
        self.assertEqual(self.net.calls, [])

    def test_select_movie_from_callback(self):
        self.run_cmd("movie https://www.cgv.vn/default/avengers-doomsday.html")  # fills title cache
        text = select_movie("26029800", self.paths, self.net)
        self.assertIn("AVENGERS", text)
        self.assertEqual(self.cfg()["movie_id"], "26029800")
        text = select_movie("26028100", self.paths, self.net)
        self.assertEqual(self.cfg()["movie_title"], "TRẠI GIAM HẠNH PHÚC")

    def test_date_saved_and_rejected(self):
        self.assertIn("22/12/2026", self.run_cmd("date 22/12")[0])
        self.assertEqual(self.cfg()["date"], "20261222")
        self.assertIn("❌", self.run_cmd("date 31/02")[0])
        self.assertEqual(self.cfg()["date"], "20261222")

    def test_cinema_list_marks_wishlist(self):
        text, _ = self.run_cmd("cinema")
        self.assertIn("✅ CGV Vincom Royal City", text)
        self.assertIn("CGV Hùng Vương Plaza", text)

    def test_cinema_add_known_and_remove(self):
        self.assertIn("✅", self.run_cmd("cinema add Hùng Vương")[0])
        self.assertEqual(self.cfg()["cinemas"], ["Vincom Royal City", "Hùng Vương"])
        self.assertIn("Hùng Vương", self.run_cmd("cinema remove hùng vương")[0])
        self.assertEqual(self.cfg()["cinemas"], ["Vincom Royal City"])

    def test_cinema_add_unknown_rejected_with_suggestion(self):
        text, _ = self.run_cmd("cinema add Vincom Nowhere")
        self.assertIn("❌", text)
        self.assertEqual(self.cfg()["cinemas"], ["Vincom Royal City"])
        self.assertIn("Royal City", text)  # suggested via shared word "Vincom"

    def test_cinema_add_accepted_when_no_schedule_exists(self):
        text, _ = self.run_cmd("cinema add Landmark 81", net=FakeNet(schedules={}))
        self.assertIn("Chưa có lịch", text)
        self.assertIn("Landmark 81", self.cfg()["cinemas"])

    def test_cannot_empty_wishlist(self):
        text, _ = self.run_cmd("cinema remove Royal City")
        self.assertIn("❌", text)
        self.assertEqual(self.cfg()["cinemas"], ["Vincom Royal City"])

    def test_unknown_subcommand_shows_help(self):
        self.assertIn("/cgv poll", self.run_cmd("wat")[0])


if __name__ == "__main__":
    unittest.main()
