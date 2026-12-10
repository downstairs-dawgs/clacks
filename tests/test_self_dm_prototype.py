"""Offline safety checks for the source-checkout experiment; no Slack session."""

import contextlib
import importlib.util
import io
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SCRIPT = Path(__file__).resolve().parents[1] / "prototypes/slack-ui/self_dm.py"
spec = importlib.util.spec_from_file_location("self_dm_probe", SCRIPT)
assert spec and spec.loader
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

MARKER = "clacks-test-1234abcd"


def args(*argv):
    return probe.arguments(["--marker", MARKER, *argv])


class SelfDMProbeTests(unittest.TestCase):
    def test_identity_mismatch_never_opens_dm(self):
        with (
            patch.object(probe, "get_session"),
            patch.object(probe, "resolve_context") as context,
            patch.object(probe, "create_client") as make,
        ):
            context.return_value.workspace_id = "T1"
            context.return_value.user_id = "U1"
            make.return_value.auth_test.return_value = {
                "team_id": "T1",
                "user_id": "U2",
            }
            with self.assertRaisesRegex(SystemExit, "identity"):
                probe.self_dm()
            make.return_value.conversations_open.assert_not_called()

    def test_reschedule_requires_exact_text_id_zone_and_offset(self):
        required = [
            "--id",
            "item",
            "--expected",
            MARKER + ": v2",
            "--zone",
            "Europe/London",
            "--zone-label",
            "Dublin, Edinburgh, Lisbon, London",
            "--at",
            "2099-12-14T09:00:00-08:00",
        ]
        self.assertEqual(
            args("scheduled-js", "reschedule", *required).action, "reschedule"
        )
        for i, v in [
            (1, ""),
            (3, "unmarked"),
            (5, ""),
            (7, ""),
            (9, "2099-12-14T09:00"),
        ]:
            bad = required.copy()
            bad[i] = v
            with self.subTest(i=i), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    args("scheduled-js", "reschedule", *bad)

    def test_cdp_is_local_and_explicit(self):
        self.assertEqual(probe.loopback_cdp("http://[::1]:9222"), "http://[::1]:9222")
        for url in (
            "http://example.com:9222",
            "http://localhost",
            "http://x@localhost:9222",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                probe.loopback_cdp(url)

    def test_control_cancel_filters_dm_marker_and_id_across_pages(self):
        client = MagicMock()
        first = {
            "scheduled_messages": [
                {"id": "wrong-dm", "channel_id": "D2", "text": MARKER + ": ok"},
                {"id": "wrong-marker", "channel_id": "D1", "text": "personal"},
            ],
            "response_metadata": {"next_cursor": "more"},
        }
        last = {
            "scheduled_messages": [
                {"id": "test", "channel_id": "D1", "text": MARKER + ": ok"}
            ]
        }
        with patch.object(probe, "self_dm", return_value=(client, "T1", "D1")):
            for other in ("wrong-dm", "wrong-marker"):
                client.chat_scheduledMessages_list.side_effect = [first, last]
                with self.assertRaises(SystemExit):
                    probe.run(args("api-cancel", "--id", other))
                client.chat_deleteScheduledMessage.assert_not_called()
            client.chat_scheduledMessages_list.side_effect = [first, last]
            probe.run(args("api-cancel", "--id", "test"))
        client.chat_scheduledMessages_list.assert_called_with(
            channel="D1", cursor="more"
        )
        client.chat_deleteScheduledMessage.assert_called_once_with(
            channel="D1", scheduled_message_id="test"
        )
