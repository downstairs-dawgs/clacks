# Native Slack outbox: self-DM prototype

This source-checkout experiment edits the **real Slack composer** in a
signed-in browser. It does not store local drafts. It only handles uniquely
marked, single-line, plain-text messages in the active clacks user's self-DM.
It is not an installed clacks command, a general drafts list, or a supported
Slack API. The DOM selectors and English UI labels can change.

## Setup

Use a dedicated test Chrome with a loopback CDP endpoint and sign in to Slack
as the same user as the active clacks context. Do not expose the endpoint on
the network; it controls that browser. No token or cookie export is needed.
Playwright is optional and is only needed for the CDP runner.

From the repo root:

```sh
marker=clacks-test-$(openssl rand -hex 4)
probe() {
  uv run --with playwright python prototypes/slack-ui/self_dm.py --marker "$marker" "$@"
}
cdp=http://127.0.0.1:9222
probe target
```

Open the returned URL in exactly one test tab. The probe checks the active
identity with `auth.test` and resolves the DM using `conversations.open` with
that user; it doesn't use a guessed ID or sync the rolodex. If using an already
connected browser tool instead of CDP, `draft-js` and `scheduled-js` print the
corresponding function with the same arguments (omit `--cdp`). Evaluate it in
the verified self-DM tab.

## Native round trip

1. **Draft.** Start with an empty composer and no attachments:

   ```sh
   probe draft create --cdp "$cdp" --message "$marker: v1"
   probe draft show --cdp "$cdp"
   ```

   In a second Slack client, open **Drafts & sent → Drafts**, edit `v1` to
   `v2`, and leave it unsent. Run `draft show` again. To edit from the probe,
   use `draft edit --expected "$marker: v2" --message "$marker: v3"`; to discard,
   use `draft clear --expected "$marker: v2"` (both take `--cdp`). Mutations
   reject unmarked or changed text. Don't edit the composer concurrently.

2. **Schedule.** To continue the test with `v2`, use the actual **Schedule for
   later → Monday at 9:00 AM** preset. This is a test of that specific preset,
   not a general local-time parser:

   ```sh
   probe draft schedule-monday --cdp "$cdp" --expected "$marker: v2" --zone Europe/London
   ```

   Substitute the test browser's actual IANA zone. The command rejects a
   browser-zone mismatch; independently check the delivery time in Slack.
   In the verified run, 9 AM in London appeared as **1 AM Pacific** in December.
   If that preset isn't offered, don't substitute another silently.

3. **Inspect and reschedule.** Start each command in the verified self-DM: the
   probe follows its **See all scheduled messages** banner to the Scheduled
   tab. It only inspects rendered rows, not the entire workspace. Reopen the
   self-DM URL between commands. Use the marked row ID returned by `show`,
   not a public API scheduled message ID.

   ```sh
   probe scheduled show --cdp "$cdp"
   probe scheduled reschedule --cdp "$cdp" --id "$row_id" --expected "$marker: v2" \
     --at "$when" --zone Europe/London --zone-label 'Dublin, Edinburgh, Lisbon, London'
   ```

   Set `when` to a **future, offset-qualified ISO datetime** on the item's
   existing date in the picker's zone. For example, 09:00 at `-08:00` is
   17:00 in London in December. Supply the IANA zone and copy the corresponding
   **Time zone** label from Slack's picker. The probe refuses times within 24
   hours of an offset transition. It changes the time, not the date. Check the
   result in the second client.

4. **Delete.** Reopen the verified self-DM, then:

   ```sh
   probe scheduled delete --cdp "$cdp" --id "$row_id" --expected "$marker: v2"
   ```

   This selects **Delete message → Delete**, not **Send** or **Save as Draft**.
   Verify the item is gone. If the probe refuses cleanup or Slack's UI has
   changed, delete the marked item manually before its delivery time.

## Public API control (optional)

```sh
probe api-schedule             # schedules seven days out; save the returned ID
probe api-list
probe api-cancel --id "$api_id"
probe api-list                 # should now be empty
```

In the live self-DM test, the API listed the scheduled item but the user did
**not** see it in Scheduled. The browser-created draft synced both ways; the
user saw the native scheduled item, confirmed its edited time in Pacific time,
and confirmed deletion. The API control was canceled separately. These checks
were performed against Slack's UI with human verification, not by treating an
API success as evidence of UI visibility.

## Offline checks

`uv run python -m unittest discover -s tests` includes the identity, CLI, and
API-control guards. To run the optional DOM fixture against an installed Chrome:

```sh
CLACKS_BROWSER_CHANNEL=chrome uv run --no-project --with playwright prototypes/slack-ui/test_browser.py -v
```

It uses a fresh browser profile and intercepted pages, not a Slack session.
