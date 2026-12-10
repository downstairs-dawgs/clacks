"""Slack's native composer outbox. Undocumented wire contract:
https://github.com/tammersaleh/slack-cli/blob/ab04c76/docs/draft-messages.md
"""

import json
import logging
import re
import time
from copy import copy
from typing import Any
from uuid import uuid4

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError, SlackRequestError

from slack_clacks.exceptions import ClacksRateLimited

type Item = dict[str, Any]

_LIMIT = 100  # drafts.list has a limit and has_more, but no known cursor.
_QUIET = logging.Logger(__name__, level=logging.CRITICAL + 1)


def _post(client: WebClient, method: str, **fields: str) -> Item:
    token = client.token
    cookie = next((v for k, v in client.headers.items() if k.lower() == "cookie"), "")
    if (
        not token
        or not token.startswith("xoxc-")
        or not re.search(r"(?:^|;\s*)d=[^;\s]+", cookie)
    ):
        raise ValueError(
            "Slack's native outbox requires a cookie-authenticated context"
        )

    # The SDK's DEBUG logs expose Cookie and body_params.token. Isolate this
    # call's logger, and never automatically replay an ambiguously failed write.
    transport = copy(client)
    transport._logger = _QUIET
    transport.retry_handlers = []
    try:
        data = transport.api_call(
            method, http_verb="POST", data={"token": token, **fields}
        ).data
    except SlackApiError as exc:
        limited = ClacksRateLimited.from_slack_error(exc)
        if limited is not None:
            raise limited from None
        # Don't dump SlackResponse/request arguments or an unexpected HTML body.
        response = exc.response.data
        code = response.get("error") if isinstance(response, dict) else None
        if not isinstance(code, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", code):
            code = "unexpected Slack response"
        raise ValueError(f"{method}: {code}") from None
    except (OSError, SlackRequestError):
        if method == "drafts.list":
            raise ValueError("Could not fetch Slack's native outbox") from None
        raise ValueError(
            f"{method}: no confirmation; inspect outbox before retrying"
        ) from None
    if not isinstance(data, dict) or data.get("ok") is not True:
        raise ValueError(
            f"Invalid {method} response; inspect the outbox before retrying"
        )
    return data


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"Missing or invalid {name}")
    return value


def _objects(value: Any, name: str) -> list[Item]:
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ValueError(f"Missing or invalid {name}")
    return value


def _page(client: WebClient, kind: str) -> tuple[dict[str, Item], bool]:
    if kind not in ("drafts", "scheduled"):
        raise ValueError("kind must be drafts or scheduled")
    # Don't use is_active: the unfiltered form is the known ID lookup that
    # includes scheduled items. Filter tombstones and sent items ourselves.
    data = _post(client, "drafts.list", limit=str(_LIMIT))
    more = data.get("has_more")
    if not isinstance(more, bool):
        raise ValueError("Invalid drafts.list response: missing or invalid has_more")
    records: dict[str, Item] = {}
    for item in _objects(data.get("drafts"), "drafts"):
        id = _text(item.get("id"), "draft ID")
        if id in records:
            raise ValueError("Ambiguous drafts.list response: duplicate draft ID")
        records[id] = item
    return records, more


def _kind(item: Item) -> str:
    for field in ("is_deleted", "is_sent"):
        if item.get(field) is True:
            return field.removeprefix("is_")
    if item.get("is_deleted") is not False or item.get("is_sent") is not False:
        raise ValueError("Cannot establish whether draft was sent or deleted")
    date = item.get("date_scheduled")
    if type(date) is not int or date < 0:
        raise ValueError("Missing or invalid date_scheduled")
    if date == 0:
        return "drafts"
    return "scheduled" if date > time.time() else "past its scheduled time"


def list_items(client: WebClient, kind: str) -> Item:
    records, more = _page(client, kind)
    items = [item for item in records.values() if _kind(item) == kind]
    return {"ok": True, "items": items, "has_more": more}


def get_item(client: WebClient, kind: str, id: str) -> Item:
    _text(id, "draft ID")
    records, more = _page(client, kind)
    if id not in records:
        if more:
            raise ValueError(f"ID not in first {_LIMIT} drafts; Slack has more results")
        raise ValueError("Draft ID not found")
    item = records[id]
    actual = _kind(item)
    if actual != kind:
        raise ValueError(f"Item is {actual}, not an active item in {kind}")
    return item


def _revision(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]{1,7}", value):
        raise ValueError("Missing or invalid draft revision (last_updated_ts)")
    seconds, fraction = value.split(".")
    return seconds + "." + fraction.ljust(7, "0")


def _guard(item: Item, if_updated: str | None) -> dict[str, str]:
    rev = _revision(item.get("last_updated_ts"))
    if if_updated is not None and _revision(if_updated) != rev:
        raise ValueError("Draft revision changed; read the latest item before editing")
    return {"draft_id": item["id"], "client_last_updated_ts": rev}


def _future_time(value: int) -> str:
    if type(value) is not int or value <= time.time():
        raise ValueError("post_at must be future Unix seconds")
    return str(value)


def _blocks(value: Any) -> str:
    blocks = _objects(value, "blocks")
    has_content = False
    previous_section = False
    for block in blocks:
        if block.get("type") != "rich_text":
            raise ValueError("Composer drafts require rich_text blocks")
        for element in _objects(block.get("elements"), "rich_text elements"):
            kind = element.get("type")
            if kind not in (
                "rich_text_section",
                "rich_text_list",
                "rich_text_quote",
                "rich_text_preformatted",
            ):
                raise ValueError("Unsupported rich_text element")
            if kind != "rich_text_section" and previous_section:
                raise ValueError(
                    "Slack absorbs a section into a following list, quote or code "
                    "block unless the section ends with a newline"
                )
            inlines = _objects(element.get("elements"), "rich_text content")
            previous_section = False
            for part in inlines:
                tag = _text(part.get("type"), "rich_text element type")
                if tag == "text":
                    text = part.get("text")
                    if not isinstance(text, str):
                        raise ValueError("Missing rich_text text")
                    if not text:
                        continue
                    has_content |= bool(text.strip())
                    previous_section = (
                        kind == "rich_text_section" and not text.endswith("\n")
                    )
                else:
                    has_content = True
                    previous_section = kind == "rich_text_section"
    if not has_content:
        raise ValueError("Composer drafts require nonempty rich_text content")
    return json.dumps(blocks)


def _written(data: Item, date: int, *, expected_id: str | None = None) -> Item:
    draft = data.get("draft")
    if (
        not isinstance(draft, dict)
        or not isinstance(draft.get("id"), str)
        or not draft["id"].strip()
        or (expected_id is not None and draft["id"] != expected_id)
        or draft.get("is_sent") is not False
        or draft.get("is_deleted") is not False
        or type(draft.get("date_scheduled")) is not int
        or draft["date_scheduled"] != date
    ):
        raise ValueError(
            "Slack did not confirm the write; inspect outbox before retrying"
        )
    return draft


def _thread(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", value):
        raise ValueError("Invalid destination thread timestamp")
    return value


def create_item(
    client: WebClient,
    channel: str,
    blocks: list[Item],
    *,
    thread_ts: str | None = None,
    post_at: int | None = None,
) -> Item:
    dest = {"channel_id": _text(channel, "channel ID")}
    if thread_ts is not None:
        dest["thread_ts"] = _thread(thread_ts)
    fields = {
        "blocks": _blocks(blocks),
        "destinations": json.dumps([dest]),
        "client_msg_id": str(uuid4()),
        "file_ids": "[]",
        "is_from_composer": "true",
    }
    if post_at is not None:
        fields["date_scheduled"] = _future_time(post_at)
    return _written(_post(client, "drafts.create", **fields), post_at or 0)


def _destinations(item: Item) -> str:
    dests = []
    for raw in _objects(item.get("destinations"), "destinations"):
        dest = raw.copy()
        if "channel_id" in dest and dest["channel_id"] not in (None, ""):
            _text(dest["channel_id"], "destination channel ID")
            # Slack returns both fields for DMs but rejects both on write.
            dest.pop("user_ids", None)
        else:
            dest.pop("channel_id", None)
            ids = dest.get("user_ids")
            if not isinstance(ids, list) or not ids:
                raise ValueError("Missing destination channel_id or user_ids")
            for user in ids:
                _text(user, "destination user ID")
        if dest.get("thread_ts") is not None and dest["thread_ts"] != "":
            if "channel_id" not in dest:
                raise ValueError("Cannot identify the conversation of a thread draft")
            _thread(dest["thread_ts"])
        if "broadcast" in dest and not isinstance(dest["broadcast"], bool):
            raise ValueError("Invalid destination broadcast flag")
        if dest.get("broadcast") and not dest.get("thread_ts"):
            raise ValueError("Cannot identify the thread of a broadcast reply")
        dests.append(dest)
    if not dests:
        raise ValueError("Cannot edit a draft without destinations")
    return json.dumps(dests)


def update_item(
    client: WebClient,
    kind: str,
    id: str,
    *,
    blocks: list[Item] | None = None,
    post_at: int | None = None,
    if_updated: str | None = None,
) -> Item:
    if blocks is None and post_at is None:
        raise ValueError("An update needs new blocks or a scheduled time")
    item = get_item(client, kind, id)
    fields = _guard(item, if_updated)
    files = item.get("file_ids")
    if not isinstance(files, list) or not all(isinstance(f, str) and f for f in files):
        raise ValueError("Missing or invalid file_ids")
    composer = item.get("is_from_composer")
    if not isinstance(composer, bool):
        raise ValueError("Missing or invalid is_from_composer")
    old_blocks = _objects(item.get("blocks"), "blocks")
    attachments = item.get("attachments")
    if attachments is not None:
        fields["attachments"] = json.dumps(_objects(attachments, "attachments"))

    # Preserve native content verbatim on a time-only edit, including newer
    # rich_text variants and drafts containing only files or attachments.
    if blocks is None:
        if not (old_blocks or attachments or files):
            raise ValueError("Cannot schedule an empty draft")
        wire_blocks = json.dumps(old_blocks)
    else:
        wire_blocks = _blocks(blocks)
    date = post_at if post_at is not None else item["date_scheduled"]
    scheduled = _future_time(date) if post_at is not None or date > 0 else "0"
    fields.update(
        blocks=wire_blocks,
        client_msg_id=_text(item.get("client_msg_id"), "client_msg_id"),
        destinations=_destinations(item),
        file_ids=json.dumps(files),
        is_from_composer=json.dumps(composer),
        date_scheduled=scheduled,
    )
    return _written(_post(client, "drafts.update", **fields), date, expected_id=id)


def delete_item(
    client: WebClient,
    kind: str,
    id: str,
    *,
    if_updated: str | None = None,
) -> Item:
    item = get_item(client, kind, id)
    _post(client, "drafts.delete", **_guard(item, if_updated))
    return {"ok": True, "id": id, "deleted": True}
