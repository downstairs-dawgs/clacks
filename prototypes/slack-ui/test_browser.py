"""Offline DOM fixture, not a Slack sync test. Run from the repository root:

    CLACKS_BROWSER_CHANNEL=chrome uv run --no-project --with playwright \
        prototypes/slack-ui/test_browser.py

Or install bundled Chromium with `uv run --no-project --with playwright playwright
install chromium` and omit CLACKS_BROWSER_CHANNEL.
"""

import os
import unittest
from pathlib import Path

from playwright.sync_api import Error, sync_playwright

FN = Path(__file__).with_name("draft.js").read_text(encoding="utf-8")
TEAM, CHANNEL = "TFIXTURE", "DFIXTURE"
URL = f"https://app.slack.com/client/{TEAM}/{CHANNEL}"
ZONE = "America/Los_Angeles"
MARKER = "clacks-test-abcdef01"
V1, V2 = f"{MARKER}: v1", f"{MARKER}: v2"
HTML = """<!doctype html><title>Fixture (you)</title>
<div data-qa="message_input_container">
  <div data-qa="message_input">
    <div class="ql-editor" contenteditable="true"></div>
  </div>
  <button data-qa="texty_send_options_button" aria-label="Schedule for later"
          onclick="this.nextElementSibling.hidden = false">Schedule for later</button>
  <button hidden role="menuitem" data-qa="p-schedule_send_menu__scheduling_option"
          onclick="this.dataset.selected = 'yes'">Monday at 9:00 AM</button>
</div>"""


class OfflineComposer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel=os.getenv("CLACKS_BROWSER_CHANNEL"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        ctx = self.browser.new_context(
            timezone_id=ZONE, offline=True, service_workers="block"
        )
        self.addCleanup(ctx.close)
        ctx.route(
            "**/*", lambda route: route.fulfill(content_type="text/html", body=HTML)
        )
        self.page = ctx.new_page()
        self.page.goto(URL)
        self.editor = self.page.locator(".ql-editor")

    def act(self, action, **params):
        return self.page.evaluate(
            FN, dict(team=TEAM, channel=CHANNEL, marker=MARKER, action=action, **params)
        )

    def test_draft_lifecycle(self):
        self.act("create", expected="", message=V1)
        self.assertEqual(self.act("show")["text"], V1)
        self.act("edit", expected=V1, message=V2)
        self.assertEqual(self.editor.inner_text(), V2)
        with self.assertRaisesRegex(Error, "Composer changed"):
            self.act("clear", expected=V1)
        self.assertEqual(self.act("show")["text"], V2)
        self.act("clear", expected=V2)
        self.assertEqual(self.editor.text_content(), "")  # Chromium may leave a <br>.
        self.assertIsNone(self.act("show")["text"])

    def test_attachment(self):
        self.page.locator('[data-qa="message_input_container"]').evaluate(
            "el => el.insertAdjacentHTML('beforeend', '<i data-qa=file_preview></i>')"
        )
        with self.assertRaisesRegex(Error, "plain-text composer"):
            self.act("create", expected="", message=V1)
        self.assertEqual(self.editor.inner_text(), "")

    def test_wrong_url(self):
        for url in (URL + "OTHER", URL.replace("app.slack.com", "example.invalid")):
            with self.subTest(url=url):
                self.page.goto(url)
                with self.assertRaisesRegex(Error, "Not in the verified self-DM"):
                    self.act("create", expected="", message=V1)
                self.assertEqual(self.editor.inner_text(), "")

    def open_schedule_fixture(self):
        """Keep both a personal row and a marked row; never contact Slack."""
        self.editor.evaluate("e => e.setAttribute('aria-label', 'Message to Tester')")
        self.page.evaluate(
            (Path(__file__).parent / "fixtures/scheduled.js").read_text(
                encoding="utf-8"
            ),
            V2,
        )

    def scheduled(self, action, **params):
        fn = Path(__file__).with_name("scheduled.js").read_text(encoding="utf-8")
        return self.page.evaluate(
            fn, dict(team=TEAM, channel=CHANNEL, marker=MARKER, action=action, **params)
        )

    def test_scheduled_show_and_scoped_delete(self):
        self.open_schedule_fixture()
        self.assertEqual(self.scheduled("show")["id"], "testrow")
        self.page.goto(URL)
        self.open_schedule_fixture()
        self.scheduled("delete", id="testrow", expected=V2)
        keys = self.page.locator("[data-item-key]").evaluate_all(
            "rows => rows.map(row => row.dataset.itemKey)"
        )
        self.assertEqual(keys, ["personal"])

    def test_scheduled_reschedule(self):
        self.open_schedule_fixture()
        item = self.scheduled(
            "reschedule",
            id="testrow",
            expected=V2,
            at="2099-12-14T17:00:00-08:00",
            zone=ZONE,
            zoneLabel="Pacific Time (US & Canada)",
        )
        self.assertEqual(
            item, {"id": "testrow", "text": V2, "delivery": "Send Dec 14 at 5:00 PM"}
        )

    def test_scheduled_refuses_changed_row(self):
        self.open_schedule_fixture()
        with self.assertRaises(Error):
            self.scheduled("delete", id="personal", expected=V2)
        self.assertEqual(self.page.locator("[data-item-key]").count(), 2)
        self.assertEqual(self.page.get_by_role("menuitem").count(), 0)

    def test_schedule_only_in_explicit_browser_zone(self):
        self.act("create", expected="", message=V1)
        option = self.page.get_by_role("menuitem", include_hidden=True)
        for params in ({}, {"zone": "Europe/London"}):
            with self.subTest(params=params):
                with self.assertRaisesRegex(Error, "browser time zone"):
                    self.act("schedule-monday", expected=V1, **params)
                self.assertTrue(option.is_hidden())
                self.assertIsNone(option.get_attribute("data-selected"))
        self.act("schedule-monday", expected=V1, zone=ZONE)
        self.assertEqual(option.get_attribute("data-selected"), "yes")


if __name__ == "__main__":
    unittest.main()
