"""Instant mode must not try to hold a seat while the date is still closed for sale."""

import unittest
from unittest import mock

import xeca_auto_book
from xeca_auto_book import NoSeatsAvailableError, SaleNotOpenError, find_best_available_bus

DIRECTION = {"from_province_id": 1, "to_province_id": 2}
DATE = 20270203
NOT_OPEN_MSG = "Công ty chưa mở bán vé trong ngày này, mọi hành vi đặt/bán vé đều vi phạm quy định của công ty."
HOLIDAY_BANNER = "Vé thuộc dịp lễ. Thời gian thanh toán trong vòng 60 phút"


def rule(msg, stage_id=-1):
    return {"bus_stage_id": stage_id, "from_date": 20270118, "to_date": 20300101,
            "not_allow_book": 1, "not_allow_sell": 1, "book_msg": msg}


class FakeClient:
    """Three departures; `rules_by_id` decides what each one's detail call reports."""

    def __init__(self, rules_by_id):
        self.rules_by_id = rules_by_id
        self.detail_calls = []

    def get_bus_times(self, *_):
        return [{"id": i, "bus_hop_id": i, "bus_stage_id": i, "empty_seat": 5,
                 "start_time": f"2{4 - i}:00", "bus_type_name": "Xe giường nằm"} for i in (1, 2, 3)]

    def get_detail_bus_time(self, *, bus_time_id, **_):
        self.detail_calls.append(bus_time_id)
        return {"seatMap": {"bus": bus_time_id}, "busStageSpecialRules": self.rules_by_id.get(bus_time_id, [])}


def free_seat(seat_map, quantity, allow_middle=False):
    return [{"seatDisplayName": "E3"}]


@mock.patch.object(xeca_auto_book, "select_seats", free_seat)
class InstantGateTest(unittest.TestCase):
    def find(self, client, **kwargs):
        return find_best_available_bus(client, DATE, DIRECTION, **kwargs)

    def test_closed_date_is_not_held(self):
        client = FakeClient({i: [rule(NOT_OPEN_MSG)] for i in (1, 2, 3)})
        with self.assertRaises(SaleNotOpenError):
            self.find(client, require_sale_open=True)

    def test_date_wide_block_costs_one_detail_call(self):
        client = FakeClient({i: [rule(NOT_OPEN_MSG)] for i in (1, 2, 3)})
        with self.assertRaises(SaleNotOpenError):
            self.find(client, require_sale_open=True)
        self.assertEqual(client.detail_calls, [1])

    def test_opened_date_is_held(self):
        bus_time, seats = self.find(FakeClient({}), require_sale_open=True)
        self.assertEqual((bus_time["id"], seats[0]["seatDisplayName"]), (1, "E3"))

    def test_holiday_banner_does_not_block(self):
        # 2026-08-10: not_allow_book=1 was only a payment-deadline notice, booking worked.
        client = FakeClient({i: [rule(HOLIDAY_BANNER)] for i in (1, 2, 3)})
        self.assertEqual(self.find(client, require_sale_open=True)[0]["id"], 1)

    def test_banner_listed_first_does_not_hide_a_real_block(self):
        client = FakeClient({i: [rule(HOLIDAY_BANNER), rule(NOT_OPEN_MSG)] for i in (1, 2, 3)})
        with self.assertRaises(SaleNotOpenError):
            self.find(client, require_sale_open=True)

    def test_block_on_one_route_stage_skips_only_that_departure(self):
        client = FakeClient({1: [rule(NOT_OPEN_MSG, stage_id=1)]})
        self.assertEqual(self.find(client, require_sale_open=True)[0]["id"], 2)

    def test_without_the_flag_behaviour_is_unchanged(self):
        client = FakeClient({i: [rule(NOT_OPEN_MSG)] for i in (1, 2, 3)})
        self.assertEqual(self.find(client)[0]["id"], 1)

    def test_open_but_full_is_still_reported_as_no_seats(self):
        with mock.patch.object(xeca_auto_book, "select_seats", lambda *a, **k: []):
            with self.assertRaises(NoSeatsAvailableError):
                self.find(FakeClient({}), require_sale_open=True)


if __name__ == "__main__":
    unittest.main()
