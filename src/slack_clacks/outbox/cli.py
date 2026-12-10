"""Manage Slack's native Drafts & sent outbox, not chat.scheduleMessage."""

import argparse
import json
import re
import sys
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from slack_sdk.errors import SlackApiError

from slack_clacks.auth.client import create_client
from slack_clacks.auth.constants import MODE_COOKIE
from slack_clacks.configuration.cli import add_context_argument
from slack_clacks.configuration.database import (
    ensure_db_updated,
    get_session,
    resolve_context,
)
from slack_clacks.exceptions import ClacksRateLimited
from slack_clacks.messaging.cli import resolve_target_channel
from slack_clacks.messaging.operations import parse_blocks, resolve_channel_id
from slack_clacks.outbox.operations import (
    create_item,
    delete_item,
    get_item,
    list_items,
    update_item,
)
from slack_clacks.outbox.timing import delivery_zone, parse_delivery


def composer_blocks(message: str, fmt: str) -> list[dict[str, Any]]:
    """Drafts must have actual rich_text content to survive composer round trips."""
    if fmt == "text" and message.strip():
        return [
            {
                "type": "rich_text",
                "elements": [
                    {
                        "type": "rich_text_section",
                        "elements": [{"type": "text", "text": message}],
                    }
                ],
            }
        ]
    if fmt == "blocks":
        blocks = parse_blocks(message)
        if all(
            b.get("type") == "rich_text"
            and isinstance(b.get("elements"), list)
            and b["elements"]
            for b in blocks
        ):
            return blocks
        raise ValueError(
            "The native Slack composer accepts nonempty rich_text blocks only"
        )
    raise ValueError("A draft needs nonempty message text")


def handle_outbox(args: argparse.Namespace) -> None:
    # Open the output destination before a mutation so an invalid path cannot
    # turn a successful Slack write into a missing receipt.
    with (
        args.outfile.open("a", encoding="utf-8")
        if args.outfile
        else nullcontext(sys.stdout)
    ) as fp:
        try:
            result = _execute(args)
        except ValueError as error:
            raise SystemExit(str(error)) from None
        except SlackApiError as error:
            if ClacksRateLimited.from_slack_error(error) is not None:
                raise
            raise SystemExit(f"Slack rejected {args.kind} {args.action}") from None
        print(json.dumps(result, ensure_ascii=False), file=fp)


def _execute(args: argparse.Namespace) -> dict:
    kind, action = args.kind, args.action
    blocks = (
        composer_blocks(args.message, args.format or "text")
        if args.message is not None
        else None
    )
    if args.format and blocks is None:
        raise ValueError("--format requires --message")
    if action == "edit" and blocks is None and args.at is None:
        raise ValueError("Specify --message and/or --at to edit the item")
    if args.tz and args.at is None:
        raise ValueError("--tz requires --at")
    if args.thread and not re.fullmatch(r"\d+\.\d+", args.thread):
        raise ValueError("--thread must be a Slack thread timestamp")

    ensure_db_updated(config_dir=args.config_dir)
    with get_session(args.config_dir) as session:
        ctx = resolve_context(session, args.context)
        if ctx.app_type != MODE_COOKIE:
            raise ValueError(
                f"clacks {kind} requires a cookie-mode context; '{ctx.name}' uses "
                f"{ctx.app_type}. Use -C with an existing cookie context, or configure "
                "one with clacks auth login --mode cookie -c NAME."
            )
        at = (
            parse_delivery(args.at, args.tz, default_zone=ctx.timezone)
            if args.at is not None
            else None
        )
        # Resolve the display zone before issuing a write; an invalid config
        # must not turn a successful scheduled edit into an apparent failure.
        zone_name = args.tz or ctx.timezone
        display_zone = delivery_zone(zone_name) if zone_name else None
        client = create_client(ctx.access_token, ctx.app_type)
        # A lost write response is ambiguous; inspect the outbox before retrying.
        client.retry_handlers = []
        if action == "list":
            result = list_items(client, kind)
            if args.channel:
                channel = resolve_channel_id(client, args.channel, session, ctx.name)
                result["items"] = [
                    item
                    for item in result["items"]
                    if any(d.get("channel_id") == channel for d in item["destinations"])
                ]
            return result
        if action == "delete":
            return delete_item(client, kind, args.id, if_updated=args.if_updated)
        if action == "show":
            item = get_item(client, kind, args.id)
        elif action == "create":
            assert blocks is not None
            if args.self_dm:
                args.user = ctx.user_id
            channel = resolve_target_channel(client, args, session, ctx.name)
            item = create_item(
                client, channel, blocks, thread_ts=args.thread, post_at=at
            )
        else:  # edit, or schedule an existing draft in place
            item = update_item(
                client,
                kind,
                args.id,
                blocks=blocks,
                post_at=at,
                if_updated=args.if_updated,
            )

        receipt: dict[str, Any] = {"ok": True, "item": item}
        if scheduled_at := int(item.get("date_scheduled") or 0):
            instant = datetime.fromtimestamp(scheduled_at, UTC)
            receipt["delivery_utc"] = instant.isoformat()
            if display_zone is not None:
                receipt["delivery_local"] = instant.astimezone(display_zone).isoformat()
                receipt["timezone"] = zone_name
        return receipt


def generate_outbox_parser(kind: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"clacks {kind}",
        description=f"Manage native {kind} in Slack's Drafts & sent (cookie context)",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    verbs = {
        "list": "List active items",
        "show": "Inspect an item by native ID",
        "create": "Create an item in Slack",
        "edit": "Update an item in place",
        "delete": "Delete an item without sending it or saving another draft",
    }
    if kind == "drafts":
        verbs["schedule"] = "Schedule this existing draft in place"
    for verb, help_text in verbs.items():
        p = actions.add_parser(verb, help=help_text, description=help_text)
        p.set_defaults(
            kind=kind,
            func=handle_outbox,
            message=None,
            format=None,
            at=None,
            tz=None,
            thread=None,
        )
        add_context_argument(p)
        p.add_argument("-D", "--config-dir", type=Path)
        p.add_argument(
            "-o", "--outfile", type=Path, help="Append JSON result to a file"
        )
        if verb == "list":
            p.add_argument(
                "-c", "--channel", help="Filter by channel name, alias, or ID"
            )
        if verb in {"show", "edit", "delete", "schedule"}:
            p.add_argument("id", help="Native ID returned by list/create")
        if verb in {"edit", "delete", "schedule"}:
            p.add_argument(
                "--if-updated",
                metavar="REVISION",
                help="Require this exact last_updated_ts from show/list",
            )
        if verb == "create":
            target = p.add_mutually_exclusive_group(required=True)
            target.add_argument("-c", "--channel", help="Channel name, alias, or ID")
            target.add_argument("-u", "--user", help="DM recipient name, alias, or ID")
            target.add_argument(
                "--self", action="store_true", dest="self_dm", help="Target your own DM"
            )
            p.add_argument("-t", "--thread", help="Parent message timestamp")
        if verb in {"create", "edit"}:
            p.add_argument(
                "-m",
                "--message",
                required=verb == "create" or kind == "drafts",
                help="New message content (replaces the body when editing)",
            )
            p.add_argument(
                "-f",
                "--format",
                choices=["text", "blocks"],
                help="Literal text (default) or Slack rich_text blocks JSON",
            )
        if verb == "schedule" or (kind == "scheduled" and verb in {"create", "edit"}):
            p.add_argument(
                "--at",
                required=verb != "edit",
                help="Future instant, relative delay, or wall time with zone",
            )
            p.add_argument(
                "--tz", help="IANA zone for a wall time, e.g. America/Los_Angeles"
            )
    return parser
