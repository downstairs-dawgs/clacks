import json
import unittest
from datetime import datetime as real_datetime
from datetime import timedelta, timezone
from unittest.mock import MagicMock, patch

from slack_sdk.errors import SlackApiError
from slack_sdk.web.slack_response import SlackResponse

from slack_clacks.exceptions import ClacksRateLimited
from slack_clacks.messaging.cli import (
    generate_schedule_parser,
    generate_send_parser,
)
from slack_clacks.messaging.operations import (
    call_with_backoff,
    message_payload,
    open_dm_channel,
    parse_schedule_time,
    parse_timestamp,
    resolve_channel_id,
    resolve_message_timestamp,
    resolve_user_id,
    schedule_message,
    send_message,
)

BLOCKS = [{"type": "rich_text", "elements": []}]


class TestMessagePayload(unittest.TestCase):
    def test_markdown_is_default(self):
        self.assertEqual(message_payload("- a"), {"markdown_text": "- a"})

    def test_text(self):
        self.assertEqual(message_payload("*a*", "text"), {"text": "*a*"})

    def test_blocks_list(self):
        self.assertEqual(
            message_payload(json.dumps(BLOCKS), "blocks"), {"blocks": BLOCKS}
        )

    def test_blocks_builder_object(self):
        payload = message_payload(json.dumps({"blocks": BLOCKS}), "blocks")
        self.assertEqual(payload, {"blocks": BLOCKS})

    def test_blocks_fallback_sent_as_text(self):
        payload = message_payload(json.dumps(BLOCKS), "blocks", fallback="hi")
        self.assertEqual(payload, {"blocks": BLOCKS, "text": "hi"})

    def test_blocks_invalid_json(self):
        with self.assertRaises(ValueError) as ctx:
            message_payload("- a", "blocks")
        self.assertIn("Invalid Block Kit JSON", str(ctx.exception))

    def test_blocks_must_be_non_empty_list_of_objects(self):
        for value in ("[]", "{}", '"block"', "[1]", '{"blocks": {}}'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                message_payload(value, "blocks")

    def test_fallback_rejected_without_blocks(self):
        for message_format in ("markdown", "text"):
            with self.subTest(format=message_format), self.assertRaises(ValueError):
                message_payload("a", message_format, fallback="a")

    def test_unknown_format(self):
        with self.assertRaises(ValueError):
            message_payload("a", "html")


class TestSendAndSchedule(unittest.TestCase):
    def test_send_defaults_to_markdown_text(self):
        client = MagicMock()
        send_message(client, "D1", "- a", thread_ts="1.2")
        client.chat_postMessage.assert_called_once_with(
            channel="D1", thread_ts="1.2", markdown_text="- a"
        )

    def test_send_blocks(self):
        client = MagicMock()
        send_message(
            client, "D1", json.dumps(BLOCKS), message_format="blocks", fallback="f"
        )
        client.chat_postMessage.assert_called_once_with(
            channel="D1", thread_ts=None, blocks=BLOCKS, text="f"
        )

    def test_schedule_text(self):
        client = MagicMock()
        schedule_message(client, "D1", "*a*", 1773500000, message_format="text")
        client.chat_scheduleMessage.assert_called_once_with(
            channel="D1", post_at=1773500000, thread_ts=None, text="*a*"
        )


class TestFormatArguments(unittest.TestCase):
    def test_default_and_choices(self):
        for parser, extra in (
            (generate_send_parser(), []),
            (generate_schedule_parser(), ["--at", "in 1 hour"]),
        ):
            with self.subTest(parser=parser.description):
                args = parser.parse_args(["-c", "C1", "-m", "a", *extra])
                self.assertEqual(args.format, "markdown")
                self.assertIsNone(args.fallback)
                args = parser.parse_args(["-c", "C1", "-m", "a", "-f", "text", *extra])
                self.assertEqual(args.format, "text")
                with (
                    patch("sys.stderr"),
                    self.assertRaises(SystemExit),
                ):
                    parser.parse_args(["-c", "C1", "-m", "a", "-f", "html", *extra])


class TestResolveMessageTimestamp(unittest.TestCase):
    def test_raw_timestamp(self):
        result = resolve_message_timestamp("1767795445.338939")
        self.assertEqual(result, "1767795445.338939")

    def test_message_link(self):
        link = "https://workspace.slack.com/archives/C08740LGAE6/p1767795445338939"
        result = resolve_message_timestamp(link)
        self.assertEqual(result, "1767795445.338939")

    def test_message_link_different_workspace(self):
        link = "https://mycompany.slack.com/archives/C12345678/p1234567890123456"
        result = resolve_message_timestamp(link)
        self.assertEqual(result, "1234567890.123456")

    def test_message_link_with_query_params(self):
        link = "https://workspace.slack.com/archives/C08740LGAE6/p1767795445338939?thread_ts=1767795445.338939&cid=C08740LGAE6"
        result = resolve_message_timestamp(link)
        self.assertEqual(result, "1767795445.338939")

    def test_message_link_with_fragment(self):
        link = "https://workspace.slack.com/archives/C08740LGAE6/p1767795445338939#something"
        result = resolve_message_timestamp(link)
        self.assertEqual(result, "1767795445.338939")

    def test_invalid_link_no_timestamp(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_message_timestamp(
                "https://workspace.slack.com/archives/C08740LGAE6"
            )
        self.assertIn("Invalid Slack message link", str(ctx.exception))

    def test_invalid_link_bad_format(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_message_timestamp(
                "https://workspace.slack.com/archives/C08740LGAE6/notvalid"
            )
        self.assertIn("Invalid Slack message link", str(ctx.exception))

    def test_invalid_timestamp_no_decimal(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_message_timestamp("1767795445338939")
        self.assertIn("missing decimal", str(ctx.exception))

    def test_invalid_timestamp_garbage_no_decimal(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_message_timestamp("not-a-timestamp")
        self.assertIn("missing decimal", str(ctx.exception))

    def test_invalid_timestamp_garbage_not_a_number(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_message_timestamp("not.a.timestamp")
        self.assertIn("Invalid message identifier", str(ctx.exception))

    def test_short_timestamp_in_link(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_message_timestamp(
                "https://workspace.slack.com/archives/C123/p12345"
            )
        self.assertIn("Invalid timestamp in link", str(ctx.exception))


class TestParseTimestamp(unittest.TestCase):
    # Slack message links (delegates to resolve_message_timestamp)
    def test_slack_link(self):
        link = "https://workspace.slack.com/archives/C08740LGAE6/p1767795445338939"
        result = parse_timestamp(link)
        self.assertEqual(result, "1767795445.338939")

    # Raw timestamps
    def test_raw_timestamp_with_decimal(self):
        result = parse_timestamp("1770088169.782279")
        self.assertEqual(result, "1770088169.782279")

    def test_raw_timestamp_integer(self):
        result = parse_timestamp("1770088169")
        self.assertEqual(result, "1770088169")

    def test_raw_timestamp_with_whitespace(self):
        result = parse_timestamp("  1770088169.782279  ")
        self.assertEqual(result, "1770088169.782279")

    # ISO 8601 datetimes
    def test_iso_datetime_naive(self):
        result = parse_timestamp("2024-01-15T10:00:00")
        # Naive assumed UTC
        self.assertEqual(result, str(1705312800.0))

    def test_iso_datetime_with_timezone(self):
        result = parse_timestamp("2024-01-15T10:00:00+00:00")
        self.assertEqual(result, str(1705312800.0))

    def test_iso_date_only(self):
        result = parse_timestamp("2024-01-15")
        # Should parse as midnight UTC
        self.assertEqual(result, str(1705276800.0))

    # Relative times (mock time.time())
    @patch("slack_clacks.messaging.operations.time")
    def test_relative_seconds(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_timestamp("30 seconds ago")
        self.assertEqual(result, str(1000000.0 - 30))

    @patch("slack_clacks.messaging.operations.time")
    def test_relative_minutes(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_timestamp("5 minutes ago")
        self.assertEqual(result, str(1000000.0 - 300))

    @patch("slack_clacks.messaging.operations.time")
    def test_relative_hours(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_timestamp("1 hour ago")
        self.assertEqual(result, str(1000000.0 - 3600))

    @patch("slack_clacks.messaging.operations.time")
    def test_relative_days(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_timestamp("3 days ago")
        self.assertEqual(result, str(1000000.0 - 259200))

    @patch("slack_clacks.messaging.operations.time")
    def test_relative_weeks(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_timestamp("2 weeks ago")
        self.assertEqual(result, str(1000000.0 - 1209600))

    @patch("slack_clacks.messaging.operations.time")
    def test_relative_singular_unit(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_timestamp("1 minute ago")
        self.assertEqual(result, str(1000000.0 - 60))

    # Error cases
    def test_empty_string(self):
        with self.assertRaises(ValueError) as ctx:
            parse_timestamp("")
        self.assertIn("Empty", str(ctx.exception))

    def test_whitespace_only(self):
        with self.assertRaises(ValueError) as ctx:
            parse_timestamp("   ")
        self.assertIn("Empty", str(ctx.exception))

    def test_invalid_format(self):
        with self.assertRaises(ValueError) as ctx:
            parse_timestamp("not-a-timestamp-at-all")
        self.assertIn("Unrecognized", str(ctx.exception))

    def test_missing_ago(self):
        with self.assertRaises(ValueError) as ctx:
            parse_timestamp("5 minutes")
        self.assertIn("Unrecognized", str(ctx.exception))

    def test_bad_unit(self):
        with self.assertRaises(ValueError) as ctx:
            parse_timestamp("5 fortnights ago")
        self.assertIn("Unrecognized", str(ctx.exception))


class TestParseScheduleTime(unittest.TestCase):
    # --- Raw Unix timestamp ---
    @patch("slack_clacks.messaging.operations.time")
    def test_unix_timestamp(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_schedule_time("2000000")
        self.assertEqual(result, 2000000)

    @patch("slack_clacks.messaging.operations.time")
    def test_unix_timestamp_in_past_raises(self, mock_time):
        mock_time.time.return_value = 2000000.0
        with self.assertRaises(ValueError) as ctx:
            parse_schedule_time("1000000")
        self.assertIn("past", str(ctx.exception))

    @patch("slack_clacks.messaging.operations.time")
    def test_unix_timestamp_equal_to_now_raises(self, mock_time):
        mock_time.time.return_value = 1000000.0
        with self.assertRaises(ValueError) as ctx:
            parse_schedule_time("1000000")
        self.assertIn("past", str(ctx.exception))

    # --- Relative future ---
    @patch("slack_clacks.messaging.operations.time")
    def test_relative_minutes(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_schedule_time("in 30 minutes")
        self.assertEqual(result, 1001800)

    @patch("slack_clacks.messaging.operations.time")
    def test_relative_hours(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_schedule_time("in 2 hours")
        self.assertEqual(result, 1007200)

    @patch("slack_clacks.messaging.operations.time")
    def test_relative_days(self, mock_time):
        mock_time.time.return_value = 1000000.0
        result = parse_schedule_time("in 1 day")
        self.assertEqual(result, 1086400)

    # --- ISO 8601 ---
    @patch("slack_clacks.messaging.operations.time")
    def test_iso_with_timezone(self, mock_time):
        mock_time.time.return_value = 0.0
        result = parse_schedule_time("2026-03-12T21:00:00+01:00")
        self.assertEqual(result, 1773345600)

    @patch("slack_clacks.messaging.operations.time")
    def test_iso_naive_assumes_utc(self, mock_time):
        mock_time.time.return_value = 0.0
        result = parse_schedule_time("2026-03-12T21:00:00")
        self.assertEqual(result, 1773349200)

    @patch("slack_clacks.messaging.operations.time")
    def test_iso_in_past_raises(self, mock_time):
        mock_time.time.return_value = 2000000000.0
        with self.assertRaises(ValueError) as ctx:
            parse_schedule_time("2020-01-01T00:00:00+00:00")
        self.assertIn("past", str(ctx.exception))

    # --- Time of day with timezone (deterministic) ---
    @patch("slack_clacks.messaging.operations.datetime")
    def test_cet_fixed_offset(self, mock_dt):
        # 2026-03-12 10:00 CET (UTC+1) -> now is 09:00 UTC
        # Schedule for 21:00 CET -> 20:00 UTC same day
        cet = timezone(timedelta(hours=1))
        fake_now = real_datetime(2026, 3, 12, 10, 0, 0, tzinfo=cet)
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *a, **kw: real_datetime(*a, **kw)
        mock_dt.fromisoformat = real_datetime.fromisoformat

        result = parse_schedule_time("9pm CET")
        # 2026-03-12 21:00 CET = 2026-03-12 20:00 UTC
        expected = int(real_datetime(2026, 3, 12, 21, 0, 0, tzinfo=cet).timestamp())
        self.assertEqual(result, expected)

    @patch("slack_clacks.messaging.operations.datetime")
    def test_24h_format_utc(self, mock_dt):
        utc = timezone.utc
        fake_now = real_datetime(2026, 3, 12, 10, 0, 0, tzinfo=utc)
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *a, **kw: real_datetime(*a, **kw)
        mock_dt.fromisoformat = real_datetime.fromisoformat

        result = parse_schedule_time("21:00 UTC")
        expected = int(real_datetime(2026, 3, 12, 21, 0, 0, tzinfo=utc).timestamp())
        self.assertEqual(result, expected)

    @patch("slack_clacks.messaging.operations.datetime")
    def test_rollover_to_next_day(self, mock_dt):
        utc = timezone.utc
        # It's 23:00 UTC, schedule for 9am UTC -> should be tomorrow
        fake_now = real_datetime(2026, 3, 12, 23, 0, 0, tzinfo=utc)
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *a, **kw: real_datetime(*a, **kw)
        mock_dt.fromisoformat = real_datetime.fromisoformat

        result = parse_schedule_time("9am UTC")
        expected = int(real_datetime(2026, 3, 13, 9, 0, 0, tzinfo=utc).timestamp())
        self.assertEqual(result, expected)

    @patch("slack_clacks.messaging.operations.datetime")
    def test_noon_pm(self, mock_dt):
        utc = timezone.utc
        fake_now = real_datetime(2026, 3, 12, 10, 0, 0, tzinfo=utc)
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *a, **kw: real_datetime(*a, **kw)
        mock_dt.fromisoformat = real_datetime.fromisoformat

        result = parse_schedule_time("12pm UTC")
        # 12pm = noon = hour 12
        expected = int(real_datetime(2026, 3, 12, 12, 0, 0, tzinfo=utc).timestamp())
        self.assertEqual(result, expected)

    @patch("slack_clacks.messaging.operations.datetime")
    def test_midnight_am(self, mock_dt):
        utc = timezone.utc
        fake_now = real_datetime(2026, 3, 12, 10, 0, 0, tzinfo=utc)
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *a, **kw: real_datetime(*a, **kw)
        mock_dt.fromisoformat = real_datetime.fromisoformat

        result = parse_schedule_time("12am UTC")
        # 12am = midnight = hour 0, rolls to next day
        expected = int(real_datetime(2026, 3, 13, 0, 0, 0, tzinfo=utc).timestamp())
        self.assertEqual(result, expected)

    def test_invalid_hour_12h_zero(self):
        with self.assertRaises(ValueError) as ctx:
            parse_schedule_time("0pm UTC")
        self.assertIn("Invalid hour", str(ctx.exception))

    def test_invalid_hour_24h(self):
        with self.assertRaises(ValueError) as ctx:
            parse_schedule_time("25:00 UTC")
        self.assertIn("Invalid hour", str(ctx.exception))

    def test_invalid_minute(self):
        with self.assertRaises(ValueError) as ctx:
            parse_schedule_time("9:60pm UTC")
        self.assertIn("Invalid minute", str(ctx.exception))

    def test_unknown_timezone(self):
        with self.assertRaises(ValueError) as ctx:
            parse_schedule_time("9pm XYZTZ")
        self.assertIn("Unknown timezone", str(ctx.exception))

    def test_iana_timezone_directly(self):
        result = parse_schedule_time("9pm America/New_York")
        self.assertIsInstance(result, int)

    # --- Error cases ---
    def test_empty_string(self):
        with self.assertRaises(ValueError) as ctx:
            parse_schedule_time("")
        self.assertIn("Empty", str(ctx.exception))

    def test_unrecognized_format(self):
        with self.assertRaises(ValueError) as ctx:
            parse_schedule_time("next tuesday")
        self.assertIn("Unrecognized", str(ctx.exception))


class TestCallWithBackoff(unittest.TestCase):
    def test_retries_on_rate_limit(self):
        """Should retry with backoff when rate limited."""
        mock_response = MagicMock()
        mock_response.get.return_value = "ratelimited"
        mock_response.headers = {"Retry-After": "0"}

        call_count = 0

        def mock_func(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise SlackApiError("rate limited", mock_response)
            return {"messages": []}

        result = call_with_backoff(mock_func, max_retries=5, base_delay=0.01)
        self.assertEqual(call_count, 3)
        self.assertEqual(result, {"messages": []})

    def test_raises_after_max_retries(self):
        """Should raise after max retries exhausted."""
        mock_response = MagicMock()
        mock_response.get.return_value = "ratelimited"
        mock_response.headers = {"Retry-After": "0"}

        def mock_func(**kwargs):
            raise SlackApiError("rate limited", mock_response)

        with self.assertRaises(SlackApiError):
            call_with_backoff(mock_func, max_retries=2, base_delay=0.01)


class TestResolveChannelIdRateLimit(unittest.TestCase):
    def test_rate_limited_lookup_propagates_slack_api_error(self):
        """A 429 during name resolution must not become channel-not-found."""
        response = SlackResponse(
            client=None,
            http_verb="POST",
            api_url="https://slack.com/api/conversations.list",
            req_args={},
            data={"ok": False, "error": "ratelimited"},
            headers={"Retry-After": "30"},
            status_code=429,
        )
        error = SlackApiError("The request to the Slack API failed.", response)

        client = MagicMock()
        client.conversations_list.side_effect = error

        with self.assertRaises(SlackApiError) as ctx:
            resolve_channel_id(client, "general")

        self.assertIs(ctx.exception, error)


def rate_limited_slack_error(api_url: str) -> SlackApiError:
    """A real SlackApiError shaped like a live-captured 429."""
    response = SlackResponse(
        client=None,
        http_verb="POST",
        api_url=api_url,
        req_args={},
        data={"ok": False, "error": "ratelimited"},
        headers={"Retry-After": "30"},
        status_code=429,
    )
    return SlackApiError("The request to the Slack API failed.", response)


class TestCallWithBackoffTypedRateLimit(unittest.TestCase):
    @patch("slack_clacks.messaging.operations.time.sleep")
    def test_typed_rate_limit_retries_then_succeeds(self, mock_sleep):
        """A ClacksRateLimited from a real 429 is retried like a raw error."""
        error = ClacksRateLimited.from_slack_error(
            rate_limited_slack_error("https://slack.com/api/conversations.history")
        )
        self.assertIsNotNone(error)

        call_count = 0

        def mock_func(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise error
            return {"messages": []}

        result = call_with_backoff(mock_func, max_retries=5, base_delay=0.01)
        self.assertEqual(call_count, 3)
        self.assertEqual(result, {"messages": []})
        # The server's Retry-After hint, not exponential backoff, sets the delay.
        mock_sleep.assert_called_with(30.0)

    @patch("slack_clacks.messaging.operations.time.sleep")
    def test_typed_rate_limit_raises_after_max_retries(self, mock_sleep):
        """The typed exception propagates once retries are exhausted."""
        error = ClacksRateLimited.from_slack_error(
            rate_limited_slack_error("https://slack.com/api/conversations.history")
        )
        self.assertIsNotNone(error)

        def mock_func(**kwargs):
            raise error

        with self.assertRaises(ClacksRateLimited) as ctx:
            call_with_backoff(mock_func, max_retries=2, base_delay=0.01)

        self.assertIs(ctx.exception, error)


class TestResolveChannelIdTypedRateLimit(unittest.TestCase):
    def test_typed_rate_limit_propagates(self):
        """A ClacksRateLimited from the client (production path) propagates."""
        error = ClacksRateLimited.from_slack_error(
            rate_limited_slack_error("https://slack.com/api/conversations.list")
        )
        client = MagicMock()
        client.conversations_list.side_effect = error

        with self.assertRaises(ClacksRateLimited) as ctx:
            resolve_channel_id(client, "general")

        self.assertIs(ctx.exception, error)


class TestResolveUserIdRateLimit(unittest.TestCase):
    def test_rate_limited_lookup_propagates_slack_api_error(self):
        """A 429 during name resolution must not become user-not-found."""
        error = rate_limited_slack_error("https://slack.com/api/users.list")
        client = MagicMock()
        client.users_list.side_effect = error

        with self.assertRaises(SlackApiError) as ctx:
            resolve_user_id(client, "@nosuchuser")

        self.assertIs(ctx.exception, error)


class TestOpenDmChannelRateLimit(unittest.TestCase):
    def test_rate_limited_open_propagates_slack_api_error(self):
        """A 429 opening a DM must raise, not silently return None."""
        error = rate_limited_slack_error("https://slack.com/api/conversations.open")
        client = MagicMock()
        client.conversations_open.side_effect = error

        with self.assertRaises(SlackApiError) as ctx:
            open_dm_channel(client, "U123456")

        self.assertIs(ctx.exception, error)

    def test_non_rate_limit_error_still_returns_none(self):
        """Ordinary API failures keep the None contract."""
        response = SlackResponse(
            client=None,
            http_verb="POST",
            api_url="https://slack.com/api/conversations.open",
            req_args={},
            data={"ok": False, "error": "user_not_found"},
            headers={},
            status_code=200,
        )
        client = MagicMock()
        client.conversations_open.side_effect = SlackApiError(
            "The request to the Slack API failed.", response
        )

        self.assertIsNone(open_dm_channel(client, "U123456"))


if __name__ == "__main__":
    unittest.main()
