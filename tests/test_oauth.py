import io
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from slack_clacks.auth import cli, constants, oauth
from slack_clacks.auth.constants import MODE_CLACKS, MODE_CLACKS_LITE, REDIRECT_URI

STATE = "test-state"
CODE = "test-private-code"


class TestManualLoginCLI(unittest.TestCase):
    def test_manual_is_opt_in_and_forwarded(self):
        parser = cli.generate_cli()
        self.assertIs(parser.parse_args(["login"]).manual, False)
        args = parser.parse_args(["login", "--manual", "--mode", MODE_CLACKS_LITE])
        self.assertIs(args.manual, True)
        with (
            patch.object(cli, "ensure_db_updated"),
            patch.object(cli, "start_oauth_flow", side_effect=EOFError) as flow,
            self.assertRaises(EOFError),
        ):
            cli.handle_login(args)
        flow.assert_called_once_with(
            config_dir=None, mode=MODE_CLACKS_LITE, manual=True
        )

    def test_cookie_mode_rejects_manual_before_prompting(self):
        args = cli.generate_cli().parse_args(["login", "--manual", "--mode", "cookie"])
        with (
            patch.object(cli, "ensure_db_updated"),
            patch("getpass.getpass", side_effect=AssertionError("unexpected prompt")),
            self.assertRaises(ValueError),
        ):
            cli.handle_login(args)


class TestManualOAuthFlow(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(oauth.secrets, "token_urlsafe", return_value=STATE)
        )
        self.prompt = self.enterContext(patch("getpass.getpass"))
        self.exchange = self.enterContext(
            patch.object(oauth, "WebClient")
        ).return_value.oauth_v2_access
        for target, name in (
            (oauth, "ensure_cert_exists"),
            (oauth.http.server, "HTTPServer"),
            (oauth.webbrowser, "open"),
        ):
            self.enterContext(
                patch.object(target, name, side_effect=AssertionError(name))
            )
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))

    def test_manual_exchange_uses_advertised_redirect_and_app(self):
        self.prompt.return_value = f"{REDIRECT_URI}?state={STATE}&code={CODE}"
        self.exchange.return_value = {
            "authed_user": {"access_token": "test-token", "id": "U1"},
            "team": {"id": "T1"},
        }
        for mode, client, secret, scopes in (
            (
                MODE_CLACKS,
                constants.CLIENT_ID,
                constants.CLIENT_SECRET,
                constants.DEFAULT_USER_SCOPES,
            ),
            (
                MODE_CLACKS_LITE,
                constants.LITE_CLIENT_ID,
                constants.LITE_CLIENT_SECRET,
                constants.LITE_USER_SCOPES,
            ),
        ):
            with self.subTest(mode=mode):
                pos = self.stderr.tell()
                result = oauth.start_oauth_flow(mode=mode, manual=True)
                links = re.findall(
                    r"https://slack\.com/oauth/v2/authorize\?\S+",
                    self.stderr.getvalue()[pos:],
                )
                self.assertEqual(len(links), 1)
                params = parse_qs(urlsplit(links[0]).query)
                self.assertEqual(params["state"], [STATE])
                self.assertEqual(params["redirect_uri"], [REDIRECT_URI])
                self.assertEqual(params["client_id"], [client])
                self.assertEqual(params["user_scope"], [",".join(scopes)])
                self.prompt.assert_called_once()
                self.exchange.assert_called_once_with(
                    client_id=client,
                    client_secret=secret,
                    code=CODE,
                    redirect_uri=REDIRECT_URI,
                )
                self.assertEqual(
                    result,
                    {
                        "access_token": "test-token",
                        "user_id": "U1",
                        "workspace_id": "T1",
                        "app_type": mode,
                    },
                )
                self.prompt.reset_mock()
                self.exchange.reset_mock()
        self.assertNotIn("slack.com/oauth", self.stdout.getvalue())
        self.assertNotIn(CODE, self.stdout.getvalue() + self.stderr.getvalue())

    def test_invalid_paste_is_rejected_without_exchange_or_echo(self):
        valid = f"{REDIRECT_URI}?state={STATE}&code={CODE}"
        for pasted in (
            CODE,
            valid.replace("https:", "http:"),
            valid.replace("127.0.0.1", "example.invalid"),
            valid.replace(f":{constants.OAUTH_PORT}", ":8443"),
            valid.replace("/callback", "/other"),
            f"{REDIRECT_URI}?code={CODE}",
            valid.replace(STATE, "wrong-state"),
            valid + "&state=extra",
            f"{REDIRECT_URI}?state={STATE}",
            f"{REDIRECT_URI}?state={STATE}&code=",
            valid + "&code=",
            valid + "&code=extra",
            f"{REDIRECT_URI}?state={STATE}&error=access_denied",
            valid + "&error=access_denied",
        ):
            with self.subTest(pasted=pasted):
                self.prompt.return_value = pasted
                with self.assertRaises(ValueError) as ctx:
                    oauth.start_oauth_flow(manual=True)
                diagnostic = (
                    str(ctx.exception) + self.stderr.getvalue() + self.stdout.getvalue()
                )
                self.assertNotIn(CODE, diagnostic)
                self.assertNotIn(pasted, diagnostic)
                self.exchange.assert_not_called()
