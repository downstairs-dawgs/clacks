import json
import logging
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

from slack_clacks.auth.client import ClacksWebClient
from slack_clacks.exceptions import ClacksRateLimited
from slack_clacks.outbox.operations import (
    create_item,
    delete_item,
    get_item,
    list_items,
    update_item,
)


def blocks(text="café & 50%+"):
    return [
        {
            "type": "rich_text",
            "elements": [
                {
                    "type": "rich_text_section",
                    "elements": [
                        {"type": "text", "text": text, "style": {"bold": True}}
                    ],
                }
            ],
        }
    ]


def draft(id="Dr123", **changes):
    return {
        "id": id,
        "client_msg_id": "8624c631-959d-40ca-a675-94488cbb8028",
        "is_sent": False,
        "is_deleted": False,
        "is_from_composer": True,
        "last_updated_ts": "1776538579.203325",
        "date_scheduled": 0,
        "blocks": blocks(),
        "file_ids": ["F123"],
        "attachments": [{"blocks": [{"type": "table", "rows": []}]}],
        "destinations": [
            {
                "channel_id": "D123",
                "user_ids": ["U123"],
                "thread_ts": "123.456",
                "broadcast": True,
            }
        ],
        **changes,
    }


def page(*rows, more=False):
    return {"ok": True, "drafts": list(rows), "has_more": more}


class TestNativeOutbox(unittest.TestCase):
    def setUp(self):
        self.logger = logging.getLogger("outbox-test")
        self.client = ClacksWebClient(
            token="xoxc-fixture",
            headers={"Cookie": "d=xoxd-fixture"},
            base_url="https://example.invalid/api/",
            logger=self.logger,
        )
        self.responses = []
        self.calls = []
        # Intercept the prepared urllib Request after the real SDK encoder,
        # before any DNS/socket I/O. No credentials, Slack connection or retries.
        self.enterContext(
            patch.object(
                self.client, "_perform_urllib_http_request_internal", self.wire
            )
        )
        self.enterContext(
            patch("slack_clacks.outbox.operations.time.time", return_value=100)
        )

    def wire(self, url, req):
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(urlsplit(req.full_url).query, "")
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers["content-type"], "application/x-www-form-urlencoded")
        self.assertEqual(headers["authorization"], "Bearer xoxc-fixture")
        self.assertEqual(headers["cookie"], "d=xoxd-fixture")
        fields = dict(parse_qsl(req.data.decode("ascii"), strict_parsing=True))
        self.assertEqual(fields.pop("token"), "xoxc-fixture")
        self.calls.append((urlsplit(url).path.removeprefix("/api/"), fields))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return {"body": json.dumps(result), "headers": {}, "status": 200}

    def test_reads_filter_active_raw_items_and_expose_backend_limit(self):
        active, scheduled = draft(), draft("DrQ", date_scheduled=200)
        p = page(
            active,
            scheduled,
            draft("DrS", is_sent=True),
            draft("DrD", is_deleted=True),
            draft("DrPast", date_scheduled=10),
            more=True,
        )
        self.responses.extend([p, p, p, p])
        for kind, item in [("drafts", active), ("scheduled", scheduled)]:
            self.assertEqual(
                list_items(self.client, kind),
                {
                    "ok": True,
                    "items": [item],
                    "has_more": True,
                },
            )
            self.assertEqual(get_item(self.client, kind, item["id"]), item)
        self.assertEqual(self.calls, [("drafts.list", {"limit": "100"})] * 4)

    def test_absence_on_full_or_truncated_page_is_not_a_not_found_promise(self):
        for more, message in [(True, "Slack has more"), (False, "not found")]:
            with self.subTest(more=more):
                self.responses.append(
                    page(*(draft(f"Dr{i}") for i in range(100)), more=more)
                )
                with self.assertRaisesRegex(ValueError, message):
                    delete_item(self.client, "drafts", "DrOther")
        self.assertEqual(len(self.calls), 2)

    def test_create_thread_draft_or_scheduled_passes_encoded_rich_text_and_uuid(self):
        for date in (None, 200):
            item = draft(date_scheduled=date or 0)
            self.responses.append({"ok": True, "draft": item})
            self.assertEqual(
                create_item(
                    self.client, "D123", blocks(), thread_ts="123.456", post_at=date
                ),
                item,
            )
            method, data = self.calls[-1]
            self.assertEqual(method, "drafts.create")
            uid = UUID(data["client_msg_id"])
            self.assertEqual(uid.version, 4)
            self.assertEqual(str(uid), data["client_msg_id"])
            self.assertEqual(json.loads(data["blocks"]), blocks())
            self.assertEqual(
                json.loads(data["destinations"]),
                [
                    {"channel_id": "D123", "thread_ts": "123.456"},
                ],
            )
            self.assertEqual(data["file_ids"], "[]")
            self.assertEqual(data["is_from_composer"], "true")
            self.assertEqual(data.get("date_scheduled"), "200" if date else None)

    def test_schedule_or_reschedule_preserves_entire_native_payload(self):
        for date, group in [(0, "drafts"), (150, "scheduled")]:
            item = draft(date_scheduled=date, is_from_composer=False)
            after = item | {"date_scheduled": 201, "last_updated_ts": "102.000001"}
            self.responses.extend([page(item), {"ok": True, "draft": after}])
            self.assertEqual(
                update_item(
                    self.client,
                    group,
                    item["id"],
                    post_at=201,
                    if_updated=item["last_updated_ts"],
                ),
                after,
            )
            method, data = self.calls[-1]
            self.assertEqual(method, "drafts.update")
            for key in ("blocks", "attachments", "file_ids"):
                self.assertEqual(json.loads(data[key]), item[key])
            self.assertEqual(
                json.loads(data["destinations"]),
                [{"channel_id": "D123", "thread_ts": "123.456", "broadcast": True}],
            )
            self.assertEqual(data["client_last_updated_ts"], "1776538579.2033250")
            self.assertEqual(data["client_msg_id"], item["client_msg_id"])
            self.assertEqual(data["is_from_composer"], "false")
            self.assertEqual(data["date_scheduled"], "201")
            self.assertEqual(data["draft_id"], item["id"])

    def test_edit_text_preserves_schedule_and_unopened_mpdm(self):
        item = draft(date_scheduled=202, destinations=[{"user_ids": ["U1", "U2"]}])
        after = item | {"blocks": blocks("edited")}
        self.responses.extend([page(item), {"ok": True, "draft": after}])
        self.assertEqual(
            update_item(self.client, "scheduled", "Dr123", blocks=after["blocks"]),
            after,
        )
        data = self.calls[-1][1]
        self.assertEqual(json.loads(data["blocks"]), after["blocks"])
        self.assertEqual(data["date_scheduled"], "202")
        self.assertEqual(json.loads(data["destinations"]), item["destinations"])

    def test_reschedule_attachment_only_table(self):
        item = draft(blocks=[], file_ids=[])
        self.responses.extend(
            [page(item), {"ok": True, "draft": item | {"date_scheduled": 200}}]
        )
        update_item(self.client, "drafts", "Dr123", post_at=200)
        self.assertEqual(self.calls[-1][1]["blocks"], "[]")
        self.assertEqual(
            json.loads(self.calls[-1][1]["attachments"]), item["attachments"]
        )

    def test_time_only_edits_preserve_native_contents_without_reinterpreting(self):
        for overrides in (
            {"blocks": [], "attachments": [], "file_ids": ["F1"]},
            {
                "blocks": [
                    {"type": "rich_text", "elements": [{"type": "future_variant"}]}
                ]
            },
        ):
            item = draft(**overrides)
            self.responses.extend(
                [page(item), {"ok": True, "draft": item | {"date_scheduled": 200}}]
            )
            update_item(self.client, "drafts", "Dr123", post_at=200)
            fields = self.calls[-1][1]
            self.assertEqual(json.loads(fields["blocks"]), item["blocks"])
            self.assertEqual(json.loads(fields["file_ids"]), item["file_ids"])

    def test_delete_only_target_with_fresh_revision(self):
        item = draft(last_updated_ts="23.001", date_scheduled=200)
        self.responses.extend([page(item), {"ok": True}])
        self.assertEqual(
            delete_item(self.client, "scheduled", "Dr123", if_updated="23.0010000"),
            {"ok": True, "deleted": True, "id": "Dr123"},
        )
        self.assertEqual(
            self.calls,
            [
                ("drafts.list", {"limit": "100"}),
                (
                    "drafts.delete",
                    {"draft_id": "Dr123", "client_last_updated_ts": "23.0010000"},
                ),
            ],
        )

    def test_fail_closed_on_ambiguous_missing_or_inactive_target(self):
        bad = [
            page(draft(), draft()),
            page(draft(is_deleted=True)),
            page(draft(is_sent=True)),
            page(draft(date_scheduled=105)),
            page(draft(date_scheduled=90)),
            page(draft(is_sent="false")),
            page(draft(date_scheduled=None)),
            page(draft(last_updated_ts="1.23456789")),
            page(draft(last_updated_ts=123)),
            page(draft(is_deleted=None)),
            page(more=True),
            page(),
            {"ok": True, "has_more": False},
            {"ok": True, "drafts": [draft()]},
            {"ok": True, "drafts": [draft()], "has_more": "false"},
        ]
        for response in bad:
            with self.subTest(response=response):
                self.responses.append(response)
                with self.assertRaises(ValueError):
                    delete_item(self.client, "drafts", "Dr123")
        self.assertEqual(self.calls, [("drafts.list", {"limit": "100"})] * len(bad))

    def test_incomplete_updates_never_drop_fields(self):
        for field in (
            "file_ids",
            "blocks",
            "destinations",
            "client_msg_id",
            "last_updated_ts",
            "is_from_composer",
            "is_sent",
            "date_scheduled",
        ):
            with self.subTest(field=field):
                item = draft()
                del item[field]
                self.responses.append(page(item))
                with self.assertRaises(ValueError):
                    update_item(self.client, "drafts", "Dr123", post_at=300)
        self.assertTrue(all(m == "drafts.list" for m, _ in self.calls))

    def test_reject_changed_revision_and_backend_conflicts_without_retry_or_replace(
        self,
    ):
        for action, method in [
            (
                lambda **kw: update_item(
                    self.client, "drafts", "Dr123", post_at=200, **kw
                ),
                "drafts.update",
            ),
            (
                lambda **kw: delete_item(self.client, "drafts", "Dr123", **kw),
                "drafts.delete",
            ),
        ]:
            with self.subTest(method=method):
                self.calls.clear()
                self.responses.extend(
                    [page(draft()), page(draft()), {"ok": False, "error": "conflict"}]
                )
                with self.assertRaisesRegex(ValueError, "revision changed"):
                    action(if_updated="1.23")
                with self.assertRaisesRegex(ValueError, "conflict"):
                    action()
                self.assertEqual(
                    [m for m, _ in self.calls], ["drafts.list", "drafts.list", method]
                )

    def test_tombstone_or_existing_draft_never_recreated(self):
        self.responses.extend(
            [
                {"ok": False, "error": "attached_draft_exists"},
                page(draft()),
                {"ok": False, "error": "draft_update_invalid"},
            ]
        )
        with self.assertRaisesRegex(ValueError, "attached_draft_exists"):
            create_item(self.client, "D123", blocks())
        with self.assertRaisesRegex(ValueError, "draft_update_invalid"):
            update_item(self.client, "drafts", "Dr123", blocks=blocks())
        self.assertEqual(
            [m for m, _ in self.calls],
            ["drafts.create", "drafts.list", "drafts.update"],
        )

    def test_rejects_invalid_local_input_and_auth_before_transport(self):
        for args in [
            lambda: list_items(self.client, "wrong"),
            lambda: update_item(self.client, "drafts", "Dr123"),
            lambda: create_item(self.client, "D1", [{"type": "section"}]),
            lambda: create_item(
                self.client, "D1", [{"type": "rich_text", "elements": []}]
            ),
            lambda: create_item(self.client, "D1", [], post_at=200),
            lambda: create_item(self.client, "D1", blocks(), post_at=0),
        ]:
            with self.assertRaises(ValueError):
                args()
        for token, cookie in [
            ("xoxb-public", "d=unused"),
            ("xoxc-fixture", "not_d=oops"),
        ]:
            self.client.token = token
            self.client.headers["Cookie"] = cookie
            with self.assertRaisesRegex(ValueError, "cookie-authenticated"):
                list_items(self.client, "drafts")
        self.assertEqual(self.calls, [])

    def test_refuses_content_that_would_disappear_or_merge_in_slack(self):
        mixed = blocks("intro")
        mixed[0]["elements"].append(
            {"type": "rich_text_quote", "elements": [{"type": "text", "text": "quote"}]}
        )
        for bad in [blocks(" "), mixed, blocks() + [{"type": "divider"}]]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                create_item(self.client, "D1", bad)
        self.assertEqual(self.calls, [])

    def test_incomplete_or_invalid_destination_refused_before_edit(self):
        for destinations in [
            [],
            [{}],
            [{"channel_id": "D123", "thread_ts": 123}],
            [{"channel_id": "D123", "broadcast": True}],
        ]:
            self.responses.append(page(draft(destinations=destinations)))
            with self.assertRaises(ValueError):
                update_item(self.client, "drafts", "Dr123", post_at=300)
        self.assertTrue(all(m == "drafts.list" for m, _ in self.calls))

    def test_no_replay_after_lost_write_response(self):
        self.responses.append(ConnectionResetError("xoxc-fixture"))
        with self.assertRaisesRegex(
            ValueError,
            "^drafts.create: no confirmation; inspect outbox before retrying$",
        ):
            create_item(self.client, "D123", blocks())
        self.assertEqual([m for m, _ in self.calls], ["drafts.create"])

    def test_malformed_write_acknowledgment_does_not_retry(self):
        for ack in [
            {"ok": True},
            {"ok": True, "draft": draft("DrDifferent")},
            {"ok": True, "draft": draft(date_scheduled=1000)},
        ]:
            self.responses.extend([page(draft()), ack])
            with self.assertRaisesRegex(ValueError, "inspect outbox"):
                update_item(self.client, "drafts", "Dr123", blocks=blocks())
        self.assertEqual(
            [m for m, _ in self.calls], ["drafts.list", "drafts.update"] * 3
        )

    def test_errors_and_debug_logs_do_not_disclose_session_credentials(self):
        self.responses.append(
            {"ok": False, "error": "xoxc-fixture", "debug": "d=xoxd-fixture"}
        )
        with (
            self.assertNoLogs(self.logger, level=logging.DEBUG),
            self.assertRaisesRegex(
                ValueError, "^drafts.list: unexpected Slack response$"
            ),
        ):
            list_items(self.client, "drafts")

    def test_sdk_rate_limit_is_preserved(self):
        self.responses.append({"ok": False, "error": "ratelimited"})
        with self.assertRaises(ClacksRateLimited):
            list_items(self.client, "scheduled")
