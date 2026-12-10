"""Exercise the installed parsers, DB contexts and SDK wire format, offline."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

from slack_clacks import main
from slack_clacks.auth.client import ClacksWebClient
from slack_clacks.configuration.database import (
    add_context,
    ensure_db_updated,
    get_session,
    set_current_context,
)


class OutboxCLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        ensure_db_updated(self.temp.name)
        with get_session(self.temp.name) as s:
            add_context(s, "oauth", "test", "U1", "T1", "clacks")
            add_context(s, "native", "xoxc-test-session|cookie", "U1", "T1", "cookie")
            set_current_context(s, "oauth")
        self.rows: dict[str, dict] = {}
        self.calls: list[str] = []
        self.enterContext(patch("slack_clacks.warn_if_skill_install_is_outdated"))
        self.enterContext(
            patch.object(
                ClacksWebClient,
                "_perform_urllib_http_request_internal",
                side_effect=self.transport,
            )
        )

    def transport(self, url, req):
        # Mock the socket, not WebClient.api_call: exercise actual form encoding.
        method = url.removeprefix("https://slack.com/api/")
        self.calls.append(method)
        params = {k: v[0] for k, v in parse_qs(req.data.decode()).items()}
        if method == "conversations.open":
            self.assertEqual(params["users"], "U1")
            return self.reply(channel={"id": "D1"})
        self.assertEqual(req.get_header("Authorization"), "Bearer xoxc-test-session")
        self.assertEqual(req.get_header("Cookie"), "d=cookie")
        self.assertEqual(params["token"], "xoxc-test-session")
        if method == "drafts.list":
            return self.reply(drafts=list(self.rows.values()), has_more=False)
        if method == "drafts.create":
            row = {
                "id": "Dr1",
                "date_scheduled": 0,
                "is_sent": False,
                "is_deleted": False,
                "is_from_composer": False,
                "user_id": "U1",
                "team_id": "T1",
                "client_msg_id": params["client_msg_id"],
                "last_updated_ts": "100.123456",
            }
            self.rows["Dr1"] = row
        elif method in ("drafts.update", "drafts.delete"):
            row = self.rows[params["draft_id"]]
            self.assertEqual(
                params["client_last_updated_ts"], row["last_updated_ts"] + "0"
            )
            if method == "drafts.delete":
                del self.rows[row["id"]]
                return self.reply()
            row["last_updated_ts"] = (
                str(int(row["last_updated_ts"].split(".")[0]) + 1) + ".123456"
            )
        else:
            self.fail(f"Unexpected method: {method}")
        for field in ("blocks", "file_ids", "destinations"):
            row[field] = json.loads(params[field])
        if params.get("date_scheduled"):
            row["date_scheduled"] = int(params["date_scheduled"])
        return self.reply(draft=row)

    @staticmethod
    def reply(**body):
        return {"status": 200, "headers": {}, "body": json.dumps({"ok": True, **body})}

    def cli(self, *argv, ctx="native"):
        out = io.StringIO()
        with redirect_stdout(out):
            main([*argv, "-D", self.temp.name, "-C", ctx])
        return json.loads(out.getvalue())

    def test_draft_to_scheduled_lifecycle(self):
        draft = self.cli("drafts", "create", "--self", "-t", "123.456", "-m", "one")[
            "item"
        ]
        self.assertEqual(
            draft["destinations"], [{"channel_id": "D1", "thread_ts": "123.456"}]
        )
        self.assertEqual(self.cli("drafts", "list", "-c", "D1")["items"], [draft])
        self.assertEqual(self.cli("drafts", "show", "Dr1")["item"], draft)
        self.cli(
            "drafts",
            "edit",
            "Dr1",
            "-m",
            "two",
            "--if-updated",
            draft["last_updated_ts"],
        )
        # Model a UI edit after the previous read. A reschedule must retain it.
        row = self.rows["Dr1"]
        row["blocks"][0]["elements"][0]["elements"][0].update(
            text="three", style={"bold": True}
        )
        row["file_ids"] = ["F1"]
        row["last_updated_ts"] = "110.111111"
        with self.assertRaises(SystemExit):
            self.cli(
                "drafts",
                "schedule",
                "Dr1",
                "--at",
                "in 4 hours",
                "--if-updated",
                draft["last_updated_ts"],
            )
        self.assertEqual(self.calls[-1], "drafts.list")
        self.cli("drafts", "schedule", "Dr1", "--at", "in 4 hours")
        self.assertEqual(self.cli("drafts", "list")["items"], [])
        shown = self.cli("scheduled", "show", "Dr1")["item"]
        result = self.cli("scheduled", "edit", "Dr1", "--at", "in 6 hours")
        self.assertTrue(result["delivery_utc"].endswith("+00:00"))
        self.assertGreater(result["item"]["date_scheduled"], shown["date_scheduled"])
        for field in ("id", "file_ids", "destinations", "blocks", "client_msg_id"):
            self.assertEqual(result["item"][field], shown[field])
        self.assertEqual(self.cli("scheduled", "list")["items"], [result["item"]])
        self.cli("scheduled", "delete", "Dr1")
        self.assertEqual(self.cli("scheduled", "list")["items"], [])
        self.assertNotIn("chat.postMessage", self.calls)
        self.assertNotIn("chat.scheduleMessage", self.calls)

    def test_scheduled_create_and_text_only_edit(self):
        item = self.cli(
            "scheduled", "create", "-c", "C1", "-m", "planned", "--at", "in 1 day"
        )["item"]
        edited = self.cli("scheduled", "edit", item["id"], "-m", "new")["item"]
        self.assertEqual(edited["date_scheduled"], item["date_scheduled"])
        self.assertNotEqual(edited["blocks"], item["blocks"])

    def test_context_zone_is_used_for_wall_times(self):
        with get_session(self.temp.name) as s:
            from slack_clacks.configuration.database import resolve_context

            resolve_context(s, "native").timezone = "America/Los_Angeles"
        # Mon Dec 14 2026 09:00 Pacific is 17:00 UTC, regardless of host zone.
        with (
            patch("slack_clacks.outbox.timing.time", return_value=1796940000),
            patch("slack_clacks.outbox.operations.time.time", return_value=1796940000),
        ):
            result = self.cli(
                "scheduled",
                "create",
                "-c",
                "C1",
                "-m",
                "morning",
                "--at",
                "2026-12-14T09:00",
            )
        self.assertEqual(result["delivery_local"], "2026-12-14T09:00:00-08:00")
        self.assertEqual(result["delivery_utc"], "2026-12-14T17:00:00+00:00")

    def test_oauth_is_rejected_without_network_or_fallback(self):
        with self.assertRaisesRegex(SystemExit, "cookie-mode"):
            self.cli("drafts", "list", ctx="oauth")
        self.assertEqual(self.calls, [])

    def test_schedule_api_remains_available_for_oauth(self):
        output = Path(self.temp.name) / "receipt.json"
        with patch.object(ClacksWebClient, "chat_scheduleMessage") as api:
            api.return_value.data = {"ok": True, "scheduled_message_id": "Q1"}
            main(
                [
                    "schedule-api",
                    "-c",
                    "C1",
                    "-m",
                    "hello",
                    "--at",
                    "in 2 hours",
                    "-C",
                    "oauth",
                    "-D",
                    self.temp.name,
                    "-o",
                    str(output),
                ]
            )
        api.assert_called_once()
        self.assertEqual(api.call_args.kwargs["channel"], "C1")
        self.assertEqual(json.loads(output.read_text())["scheduled_message_id"], "Q1")
        self.assertEqual(self.calls, [])

    def test_invalid_edits_never_reach_slack(self):
        for cmd in (
            ["scheduled", "edit", "Dr1"],
            ["scheduled", "edit", "Dr1", "--at", "09:00"],
            ["drafts", "create", "--self", "-m", " "],
            [
                "drafts",
                "create",
                "--self",
                "-f",
                "blocks",
                "-m",
                '[{"type":"section"}]',
            ],
        ):
            with self.subTest(cmd=cmd), self.assertRaises(SystemExit):
                self.cli(*cmd)
        self.assertEqual(self.calls, [])
