import getpass
import http.server
import secrets
import ssl
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Dict, Optional

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from slack_clacks.auth.cert import ensure_cert_exists
from slack_clacks.auth.constants import (
    CLIENT_ID,
    CLIENT_SECRET,
    DEFAULT_USER_SCOPES,
    LITE_CLIENT_ID,
    LITE_CLIENT_SECRET,
    LITE_USER_SCOPES,
    MODE_CLACKS,
    MODE_CLACKS_LITE,
    OAUTH_PORT,
    REDIRECT_URI,
)
from slack_clacks.exceptions import ClacksRateLimited


def _callback_code(query: str, expected_state: str) -> str:
    params = urllib.parse.parse_qs(query, keep_blank_values=True)
    if params.get("state") != [expected_state]:
        raise ValueError("Callback state does not match this login attempt")
    if "error" in params:
        raise ValueError("Slack did not authorize this login")
    codes = params.get("code", [])
    if len(codes) != 1 or not codes[0].strip():
        raise ValueError("Expected one authorization code in the callback URL")
    return codes[0]


class OAuthCallbackHandler(http.server.BaseHTTPRequestHandler):
    authorization_code: Optional[str] = None
    error: Optional[str] = None
    expected_state: str

    def do_GET(self):
        parsed_path = urllib.parse.urlparse(self.path)
        if parsed_path.path == "/callback":
            try:
                OAuthCallbackHandler.authorization_code = _callback_code(
                    parsed_path.query, self.expected_state
                )
            except ValueError as e:
                OAuthCallbackHandler.error = str(e)
                self.send_response(400)
                message = b"Authentication failed. Return to the terminal for details."
            else:
                self.send_response(200)
                message = b"Authentication successful! You can close this window."
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(message)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass


def _prompt_for_callback(auth_url: str, state: str) -> str:
    print(
        f"Open this URL in your browser to authorize clacks:\n{auth_url}\n"
        f"After Slack redirects to {REDIRECT_URI}, copy the full URL from the "
        "address bar, even if the page fails to load.",
        file=sys.stderr,
    )
    pasted = getpass.getpass("Paste the callback URL here (input hidden): ").strip()
    try:
        callback = urllib.parse.urlsplit(pasted)
    except ValueError:
        raise ValueError("Invalid callback URL") from None
    if callback._replace(query="").geturl() != REDIRECT_URI:
        raise ValueError(f"Expected a callback URL for {REDIRECT_URI}")
    return _callback_code(callback.query, state)


def _local_callback(auth_url: str, state: str, config_dir: str | Path | None) -> str:
    OAuthCallbackHandler.authorization_code = None
    OAuthCallbackHandler.error = None
    OAuthCallbackHandler.expected_state = state

    cert_path, key_path = ensure_cert_exists(config_dir)

    print(f"Starting HTTPS server on port {OAUTH_PORT}...")
    print(f"Using certificate: {cert_path}")

    try:
        httpd = http.server.HTTPServer(("127.0.0.1", OAUTH_PORT), OAuthCallbackHandler)
        print(f"HTTP server bound to 127.0.0.1:{OAUTH_PORT}")

        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(certfile=cert_path, keyfile=key_path)
        print("SSL context created")

        httpd.socket = ssl_context.wrap_socket(httpd.socket, server_side=True)
        print("HTTPS server ready and listening")
    except Exception as e:
        print(f"Failed to start HTTPS server: {e}. Try clacks auth login --manual.")
        raise

    def run_server():
        httpd.serve_forever()

    server_thread = threading.Thread(target=run_server)
    server_thread.daemon = True
    server_thread.start()

    print("Opening browser for Slack authentication...")
    print(f"If the browser doesn't open, visit: {auth_url}")
    print("Using a browser on another machine? Restart login with --manual.")
    webbrowser.open(auth_url)

    timeout = 300
    for _ in range(timeout * 10):
        if OAuthCallbackHandler.authorization_code or OAuthCallbackHandler.error:
            break
        threading.Event().wait(0.1)

    httpd.shutdown()

    if OAuthCallbackHandler.error:
        raise Exception(f"OAuth error: {OAuthCallbackHandler.error}")

    if not OAuthCallbackHandler.authorization_code:
        raise Exception("OAuth timeout or no authorization code received")

    return OAuthCallbackHandler.authorization_code


def start_oauth_flow(
    scopes: Optional[list] = None,
    config_dir: str | Path | None = None,
    mode: str = MODE_CLACKS,
    *,
    manual: bool = False,
) -> Dict[str, str]:
    if scopes is None:
        scopes = LITE_USER_SCOPES if mode == MODE_CLACKS_LITE else DEFAULT_USER_SCOPES

    client_id = LITE_CLIENT_ID if mode == MODE_CLACKS_LITE else CLIENT_ID
    client_secret = LITE_CLIENT_SECRET if mode == MODE_CLACKS_LITE else CLIENT_SECRET

    scope_string = ",".join(scopes)
    state = secrets.token_urlsafe(32)

    auth_url = (
        f"https://slack.com/oauth/v2/authorize?"
        f"client_id={client_id}&"
        f"user_scope={urllib.parse.quote(scope_string)}&"
        f"redirect_uri={urllib.parse.quote(REDIRECT_URI)}&"
        f"state={urllib.parse.quote(state)}"
    )
    if manual:
        authorization_code = _prompt_for_callback(auth_url, state)
    else:
        authorization_code = _local_callback(auth_url, state, config_dir)

    client = WebClient()
    try:
        response = client.oauth_v2_access(
            client_id=client_id,
            client_secret=client_secret,
            code=authorization_code,
            redirect_uri=REDIRECT_URI,
        )

        return {
            "access_token": response["authed_user"]["access_token"],
            "user_id": response["authed_user"]["id"],
            "workspace_id": response["team"]["id"],
            "app_type": mode,
        }
    except SlackApiError as e:
        if ClacksRateLimited.from_slack_error(e) is not None:
            raise
        raise Exception(f"Failed to exchange authorization code: {e.response['error']}")
