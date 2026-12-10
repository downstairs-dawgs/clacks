import unittest
from datetime import datetime
from unittest.mock import patch

from slack_clacks.outbox.timing import parse_delivery


def epoch(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp())


LA = "America/Los_Angeles"
NOW = epoch("2026-12-10T12:00Z")


class TestParseDelivery(unittest.TestCase):
    def setUp(self):
        self.now = self.enterContext(
            patch("slack_clacks.outbox.timing.time", return_value=NOW)
        )

    def test_absolute_times_ignore_context_zone(self):
        expected = epoch("2026-12-14T17:00Z")
        for value in (
            str(expected),
            "2026-12-14T09:00:00-08:00",
            "2026-12-14 18:00:00+0100",
            "2026-12-14T17:00:00.500Z",
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_delivery(value, default_zone=LA), expected)

    def test_relative_units_are_elapsed_seconds(self):
        for value, diff in (
            ("in 1 second", 1),
            ("in 30 minutes", 1800),
            (" in 2 HOURS ", 7200),
            ("in 2 days", 172800),
            ("in 1 week", 604800),
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_delivery(value, default_zone=LA), NOW + diff)

    def test_range_is_future_through_120_days_inclusive(self):
        limit = NOW + 120 * 86400
        for value in (str(limit), "in 120 days"):
            with self.subTest(value=value):
                self.assertEqual(parse_delivery(value), limit)
        for value in (
            str(limit + 1),
            "in 121 days",
            "9" * 100,
            "2027-04-11T00:00:00+00:00",
        ):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "120"):
                parse_delivery(value)
        for value in (str(NOW - 1), str(NOW), "in 0 days", "2026-12-10T12:00:00Z"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "future"),
            ):
                parse_delivery(value)

    def test_wall_clock_zone_precedence(self):
        self.assertEqual(
            parse_delivery("2026-12-14T09:00", default_zone=LA),
            epoch("2026-12-14T17:00Z"),
        )
        self.assertEqual(
            parse_delivery("2026-12-14T09:00", "UTC", default_zone=LA),
            epoch("2026-12-14T09:00Z"),
        )
        for value, zone, default in (
            ("9am", LA, None),
            ("9:00", None, LA),
            ("9:00 AM", LA, "UTC"),
            ("09:00 America/Los_Angeles", None, "UTC"),
            ("9am America/Los_Angeles", LA, None),
        ):
            with self.subTest(value=value, zone=zone):
                self.assertEqual(
                    parse_delivery(value, zone, default_zone=default),
                    epoch("2026-12-10T17:00Z"),
                )
        for value in ("9am", "09:00", "2026-12-14T09:00"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "--tz"):
                parse_delivery(value)

    def test_time_only_uses_next_clock_in_target_zone(self):
        # 16:30 in Los Angeles on Dec 9, not Dec 10.
        self.now.return_value = epoch("2026-12-10T00:30Z")
        for value, expected in (
            ("5pm America/Los_Angeles", "2026-12-10T01:00Z"),
            ("16:30 America/Los_Angeles", "2026-12-11T00:30Z"),
            ("12pm UTC", "2026-12-10T12:00Z"),
            ("12am UTC", "2026-12-11T00:00Z"),
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_delivery(value), epoch(expected))

    def test_refuse_conflicting_or_irrelevant_explicit_zone(self):
        for value in (str(NOW + 1), "in 2 hours", "2026-12-14T17:00Z", "9am UTC"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "--tz"):
                parse_delivery(value, LA)

    def test_zone_names_are_strict(self):
        for zone in (
            "",
            "utc",
            "PST",
            "EST",
            "localtime",
            "america/los_angeles",
            "America/Nowhere",
            "../America/Los_Angeles",
            "+03:00",
        ):
            with (
                self.subTest(zone=zone),
                self.assertRaisesRegex(ValueError, "timezone"),
            ):
                parse_delivery("9am", zone, default_zone="UTC")

    def test_invalid_or_underspecified_input(self):
        for value in (
            "",
            "1.9e9",
            "1900000000.1",
            "in 1 month",
            "in 1 ſecond",
            "in -5 minutes",
            "noon",
            "Monday at 9am",
            "14pm",
            "0am",
            "9:60",
            "24:00",
            "2026-12-14",
            "2026-12-32T09:00",
            "2026-12-14T09:00 America/Los_Angeles",
            "2026-12-14x09:00",
            "2026-12-14T09:00+08:60",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_delivery(value, default_zone=LA)

    def test_spring_forward(self):
        self.now.return_value = epoch("2026-03-08T09:45Z")  # 1:45am PST
        for value in ("2026-03-08T02:30", "2:30am"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "Nonexistent"),
            ):
                parse_delivery(value, LA)
        self.assertEqual(parse_delivery("3am", LA), epoch("2026-03-08T10:00Z"))
        # A gap that has already passed doesn't prevent scheduling tomorrow.
        self.now.return_value = epoch("2026-03-08T10:05Z")  # 3:05am PDT
        self.assertEqual(parse_delivery("2:30am", LA), epoch("2026-03-09T09:30Z"))

    def test_fall_back(self):
        self.now.return_value = epoch("2026-11-01T07:00Z")  # midnight PDT
        for value in ("2026-11-01T01:30", "1:30am"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "Ambiguous"),
            ):
                parse_delivery(value, LA)
        for offset, expected in (("-07:00", "08:30Z"), ("-08:00", "09:30Z")):
            self.assertEqual(
                parse_delivery("2026-11-01T01:30" + offset),
                epoch("2026-11-01T" + expected),
            )
        self.now.return_value = epoch("2026-11-01T08:45Z")  # first 1:45am
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            parse_delivery("1:30am", LA)
        self.now.return_value = epoch("2026-11-01T09:45Z")  # second 1:45am
        self.assertEqual(parse_delivery("1:30am", LA), epoch("2026-11-02T09:30Z"))
