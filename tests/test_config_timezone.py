import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from slack_clacks.cli import generate_cli
from slack_clacks.configuration.database import (
    add_context,
    ensure_db_updated,
    get_session,
    set_current_context,
)


class TestConfigTimezone(unittest.TestCase):
    def setUp(self):
        self.config_dir = self.enterContext(tempfile.TemporaryDirectory())
        ensure_db_updated(self.config_dir)
        with get_session(self.config_dir) as session:
            for name in ("work", "personal"):
                add_context(session, name, f"token-{name}", "U1", "T1", "cookie")
            set_current_context(session, "work")
        self.parser = generate_cli()

    def cli(self, *argv):
        outfile = Path(self.config_dir) / "result.json"
        outfile.unlink(missing_ok=True)
        args = self.parser.parse_args([*argv, "-o", str(outfile)])
        with args.outfile:
            args.func(args)
        return json.loads(outfile.read_text())

    def config(self, *argv):
        return self.cli("config", *argv, "-D", self.config_dir)

    def test_show_set_override_and_clear(self):
        self.assertEqual(self.config("timezone"), {"context": "work", "timezone": None})
        work = {"context": "work", "timezone": "America/Los_Angeles"}
        personal = {"context": "personal", "timezone": "Europe/London"}
        self.assertEqual(self.config("timezone", work["timezone"]), work)
        self.assertEqual(self.config("timezone"), work)
        self.assertEqual(
            self.config("timezone", "-C", "personal", personal["timezone"]), personal
        )
        self.assertEqual(self.config("timezone", "-C", "personal"), personal)
        self.assertEqual(self.config("timezone"), work)
        self.assertEqual(
            self.config("timezone", "--clear"), {"context": "work", "timezone": None}
        )
        self.assertIsNone(self.config("timezone")["timezone"])
        self.assertEqual(self.config("timezone", "-C", "personal"), personal)

    def test_reauth_preserves_default_and_config_info_is_non_secret(self):
        self.config("timezone", "UTC")
        with patch(
            "slack_clacks.auth.cli.start_oauth_flow",
            return_value={
                "access_token": "new-token",
                "user_id": "U2",
                "workspace_id": "T2",
                "app_type": "clacks",
            },
        ):
            self.cli(
                "auth", "-D", self.config_dir, "login", "-c", "work", "--overwrite"
            )
        info = self.config("info")
        self.assertEqual(info["current_context"], "work")
        self.assertEqual(info["timezone"], "UTC")
        self.assertEqual(info["user_id"], "U2")
        self.assertNotIn("new-token", json.dumps(info))

    def test_invalid_zone_or_conflicting_arguments_leave_default_alone(self):
        self.config("timezone", "UTC")
        for argv, message in [
            (["Mars/Olympus_Mons"], "IANA timezone"),
            (["+08:00"], "IANA timezone"),
            (["localtime"], "IANA timezone"),
            (["Asia/Tokyo", "--clear"], "not allowed"),
            (["--clear", "Asia/Tokyo"], "not allowed"),
        ]:
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as exc:
                    self.config("timezone", *argv)
                self.assertEqual(exc.exception.code, 2)
                self.assertIn(message, errors.getvalue())
        self.assertEqual(self.config("timezone")["timezone"], "UTC")

    def test_unknown_or_missing_context(self):
        with self.assertRaisesRegex(SystemExit, "Context 'missing' does not exist"):
            self.config("timezone", "UTC", "-C", "missing")
        self.assertIsNone(self.config("timezone")["timezone"])

        self.config_dir = self.enterContext(tempfile.TemporaryDirectory())
        with self.assertRaisesRegex(SystemExit, "No active authentication context"):
            self.config("timezone")


if __name__ == "__main__":
    unittest.main()
