import os
import unittest

from cgv_client import Showtime, classify_response, match_wishlist, parse_schedule

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def read(name: str) -> str:
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


class ClassifyTests(unittest.TestCase):
    def test_classify_blocked(self):
        self.assertEqual(classify_response(read("cgv_blocked.html")), "blocked")

    def test_classify_empty(self):
        self.assertEqual(classify_response(""), "empty")
        self.assertEqual(classify_response(read("cgv_empty.html")), "empty")

    def test_classify_ok(self):
        self.assertEqual(classify_response(read("cgv_20261220.html")), "ok")


class ParseTests(unittest.TestCase):
    def test_parse_finds_royal_city_goldclass(self):
        cinemas = parse_schedule(read("cgv_20261220.html"))
        self.assertIn("CGV Vincom Royal City", cinemas)
        first = cinemas["CGV Vincom Royal City"][0]
        self.assertEqual(first.time, "11:50")
        self.assertEqual(first.room, "Rạp GOLDCLASS")
        self.assertTrue(first.url.endswith("/site/054/seq/15514286/dy/20261220"))

    def test_parse_no_royal_city_on_21(self):
        cinemas = parse_schedule(read("cgv_20261221.html"))
        self.assertTrue(cinemas)
        self.assertFalse([n for n in cinemas if "Royal" in n])

    def test_parse_merges_formats(self):
        cinemas = parse_schedule(read("cgv_20261220.html"))
        shows = cinemas["CGV Hùng Vương Plaza"]
        self.assertEqual({s.fmt for s in shows}, {"2D Phụ Đề Việt", "3D Phụ Đề Việt"})
        self.assertEqual(len([n for n in cinemas if n == "CGV Hùng Vương Plaza"]), 1)


class MatchTests(unittest.TestCase):
    def test_match_wishlist_case_insensitive(self):
        cinemas = parse_schedule(read("cgv_20261220.html"))
        self.assertEqual(list(match_wishlist(cinemas, ["vincom royal city"])), ["CGV Vincom Royal City"])
        self.assertEqual(match_wishlist(cinemas, ["xyz"]), {})


if __name__ == "__main__":
    unittest.main()
