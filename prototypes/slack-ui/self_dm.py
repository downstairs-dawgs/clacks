"""Exercise Slack's native outbox in the active clacks user's self-DM only."""

import argparse
import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from slack_clacks.auth.client import create_client
from slack_clacks.configuration.database import get_session, resolve_context

HERE = Path(__file__).parent
DRAFT_ACTIONS = ("create", "show", "edit", "clear", "schedule-monday")
SCHEDULED_ACTIONS = ("show", "reschedule", "delete")


def loopback_cdp(value: str) -> str:
    url = urlsplit(value)
    if not (
        url.scheme == "http"
        and url.hostname in {"127.0.0.1", "localhost", "::1"}
        and url.port
        and url.username is None
        and url.password is None
        and url.path in {"", "/"}
        and not url.query
        and not url.fragment
    ):
        raise ValueError(
            "Use a loopback test Chrome endpoint, e.g. http://127.0.0.1:9222"
        )
    return value


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--marker", required=True, help="Unique clacks-test-XXXXXXXX marker"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("target", help="Print the verified self-DM URL")
    sub.add_parser("api-schedule", help="Control: schedule via public API, not the UI")
    sub.add_parser("api-list", help="Control: list same-token, marked API items only")
    sub.add_parser("api-cancel").add_argument("--id", required=True)
    for kind, actions in (("draft", DRAFT_ACTIONS), ("scheduled", SCHEDULED_ACTIONS)):
        for suffix in ("", "-js"):
            p = sub.add_parser(
                kind + suffix,
                help=(
                    "Act in a test Chrome via CDP"
                    if not suffix
                    else "Emit the same function for an already-connected browser tool"
                ),
            )
            if not suffix:
                p.add_argument("--cdp", required=True, type=loopback_cdp)
            p.add_argument("action", choices=actions)
            p.add_argument("--expected", default="", help="Exact previous test text")
            if kind == "draft":
                p.add_argument("--message", default="")
            else:
                p.add_argument("--id", help="Native row ID from scheduled show")
                p.add_argument(
                    "--at", help="ISO 8601 datetime with offset, same UI date"
                )
                p.add_argument(
                    "--zone-label", help="Exact time zone label in Slack's picker"
                )
            p.add_argument("--zone", help="Explicit IANA zone of Slack's scheduling UI")
    a = parser.parse_args(argv)
    if not re.fullmatch(r"clacks-test-[a-f0-9]{8}", a.marker):
        parser.error("Use clacks-test- followed by eight lowercase hex digits")
    if not hasattr(a, "action"):
        return a
    prefix = a.marker + ": "
    if a.action in {"create", "edit"} and (
        not a.message.startswith(prefix)
        or len(a.message.splitlines()) != 1
        or "\n" in a.message
        or "\r" in a.message
    ):
        parser.error("--message must be one line starting with the marker and ': '")
    if a.action == "create" and a.expected:
        parser.error("create requires an empty composer")
    if a.action not in {"show", "create"} and not a.expected.startswith(prefix):
        parser.error("Supply the full marked text with --expected")
    if a.action in {"delete", "reschedule"} and not a.id:
        parser.error("--id from scheduled show is required")
    if a.action in {"reschedule", "schedule-monday"}:
        try:
            ZoneInfo(a.zone or "")
        except (ValueError, ZoneInfoNotFoundError):
            parser.error("Specify the Slack UI's IANA zone with --zone")
    if a.action == "reschedule":
        try:
            when = datetime.fromisoformat(a.at or "")
            if when.tzinfo is None or when.timestamp() <= time.time():
                raise ValueError
        except ValueError:
            parser.error(
                "--at must be a future ISO 8601 datetime with an explicit offset"
            )
        if when.second or when.microsecond or not a.zone_label:
            parser.error("Use whole minutes and supply Slack's exact --zone-label")
        a.at = when.isoformat()
    return a


def self_dm():
    with get_session(None) as session:
        ctx = resolve_context(session, None)
        client = create_client(ctx.access_token, ctx.app_type)
        identity = client.auth_test()
        if (identity["team_id"], identity["user_id"]) != (
            ctx.workspace_id,
            ctx.user_id,
        ):
            raise SystemExit("Context identity mismatch")
        dm = client.conversations_open(users=identity["user_id"])["channel"]["id"]
        if not re.fullmatch(r"D[A-Z0-9]+", dm):
            raise SystemExit("Expected a direct message")
        return client, identity["team_id"], dm


def api_items(client, channel, marker):
    cursor = None
    while True:
        page = client.chat_scheduledMessages_list(channel=channel, cursor=cursor)
        for item in page["scheduled_messages"]:
            if item["channel_id"] == channel and item.get("text", "").startswith(
                marker + ": "
            ):
                yield item
        cursor = (page.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return


def run(a):
    client, team, dm = self_dm()
    target = f"https://app.slack.com/client/{team}/{dm}"
    if a.command == "target":
        return {"url": target}
    if a.command.startswith("api-"):
        items = list(api_items(client, dm, a.marker))
        if a.command == "api-list":
            return {"scheduled": items}
        if a.command == "api-schedule":
            if items:
                raise SystemExit("A scheduled item already has this marker")
            r = client.chat_scheduleMessage(
                channel=dm,
                text=f"{a.marker}: scheduled self-DM test",
                post_at=int(time.time()) + 7 * 86400,
            )
            return {"id": r["scheduled_message_id"]}
        if not any(i["id"] == a.id for i in items):
            raise SystemExit("ID is not a listed test item; refusing cancellation")
        return {
            "ok": client.chat_deleteScheduledMessage(
                channel=dm, scheduled_message_id=a.id
            )["ok"]
        }

    params = {
        "team": team,
        "channel": dm,
        "action": a.action,
        "marker": a.marker,
        "expected": a.expected,
        "message": getattr(a, "message", ""),
        "id": getattr(a, "id", None),
        "at": getattr(a, "at", None),
        "zone": a.zone,
        "zoneLabel": getattr(a, "zone_label", None),
    }
    kind = a.command.removesuffix("-js")
    fn = (HERE / f"{kind}.js").read_text(encoding="utf-8")
    if a.command.endswith("-js"):
        return f"() => ({fn})({json.dumps(params)})"
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("Run with uv run --with playwright") from None
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(a.cdp)
        pages = [
            pg
            for context in browser.contexts
            for pg in context.pages
            if pg.url == target
        ]
        if len(pages) != 1:
            raise SystemExit("Open exactly one verified self-DM tab: " + target)
        return pages[0].evaluate(fn, params)


if __name__ == "__main__":
    result = run(arguments())
    print(result if isinstance(result, str) else json.dumps(result))
