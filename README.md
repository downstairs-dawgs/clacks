# clacks
the default mode of degenerate communication.

## Installation

Choose your preferred method:

**With uv** (no installation required):
```bash
uvx --from slack-clacks clacks
```

**With uv** (permanent installation):
```bash
uv tool install slack-clacks
```

**With pip/pipx/poetry**:
```bash
pip install slack-clacks
# or: pipx install slack-clacks
```

Examples below use `clacks` directly. If using `uvx`, prefix commands with `uvx --from slack-clacks`.

## Updating

**With uvx**: Updates happen automatically (always runs latest version).

**With uv tool**:
```bash
uv tool upgrade slack-clacks
```

**With pip**:
```bash
pip install --upgrade slack-clacks
```

## Authentication

Authenticate via OAuth:
```bash
clacks auth login -c <context-name>
```

**Logging in over SSH?** Run this on the remote machine:
```bash
clacks auth login --manual -c <context-name>
```
Open the printed Slack link in your local browser and authorize clacks. When Slack
redirects to `https://127.0.0.1:51403/callback`, the page may fail to load; that's
expected. Copy the **full URL** from the address bar and paste it at the remote
terminal prompt. The URL contains a one-time code; don't share it. This works
with both OAuth modes and doesn't require port forwarding.

### Modes

clacks supports three authentication modes:

#### clacks mode (default)

Full workspace access via OAuth.

```bash
clacks auth login --mode clacks
```

Permissions: channels, groups, DMs, MPIMs, files, search

#### clacks-lite mode

Secure, DM-focused access via OAuth. Use for security-conscious environments where channel access isn't needed.

```bash
clacks auth login --mode clacks-lite
```

Permissions: DMs, MPIMs, reactions only

#### cookie mode

Browser session authentication. Use for quick testing or when OAuth is impractical.

```bash
clacks auth login --mode cookie
```

Extract xoxc token and d cookie from browser. No OAuth app needed. See [docs/cookie-auth.md](docs/cookie-auth.md) for extraction instructions.

**Warning**: Cookie mode is known to cause logout issues on Slack Enterprise workspaces and may trigger security warnings about your account.

### Scopes

Operations requiring unavailable scopes will fail with a clear error message and re-authentication instructions.

### Certificate

OAuth requires HTTPS. clacks includes a bundled self-signed certificate, so no setup is required.

To generate your own certificate:
```bash
clacks auth cert generate
```

### Account Management

View current authentication status:
```bash
clacks auth status
```

Revoke authentication:
```bash
clacks auth logout
```

## Configuration

Multiple authentication contexts supported. Initialize configuration:
```bash
clacks config init
```

List available contexts:
```bash
clacks config contexts
```

Switch between contexts:
```bash
clacks config switch -C <context-name>
```

View current configuration:
```bash
clacks config info
```

## Messaging

`clacks schedule` schedules delivery via the public Web API. It does not
manage the drafts and scheduled items you see in Slack's **Drafts & sent**.
For the browser-backed self-DM experiment, see the
[native outbox prototype](prototypes/slack-ui/README.md).

### Send

Send to channel:
```bash
clacks send -c "#general" -m "message text"
clacks send -c "C123456" -m "message text"
```

Send direct message:
```bash
clacks send -u "@username" -m "message text"
clacks send -u "U123456" -m "message text"
```

Reply to thread:
```bash
clacks send -c "#general" -m "reply text" -t "1234567890.123456"
```

`-f/--format` sets how `-m` is interpreted (`send` and `schedule`):
- `markdown` (default): standard Markdown, sent as Slack's `markdown_text`
  (up to 12,000 characters). Lists, headers, tables and code blocks render
  like a message typed in Slack.
- `text`: Slack mrkdwn (`*bold*`, `<https://example.com|label>`), sent as
  `text`. It has no list syntax.
- `blocks`: a Block Kit JSON list of blocks, or `{"blocks": [...]}`.
  `--fallback` sets the notification text.

```bash
clacks send -c "#general" -m "Release notes:
- **Fixed** login
- Faster search"
clacks send -c "#general" -f text -m "*Deploy* finished"
clacks send -c "#general" -f blocks --fallback "Deploy finished" -m "$(cat blocks.json)"
```

### Read

Read messages from channel:
```bash
clacks read -c "#general"
clacks read -c "#general" -l 50
```

Read direct messages:
```bash
clacks read -u "@username"
```

Read thread:
```bash
clacks read -c "#general" -t "1234567890.123456"
```

Read specific message:
```bash
clacks read -c "#general" -m "1234567890.123456"
```

### Recent

View recent messages across all conversations:
```bash
clacks recent
clacks recent -l 50
```

## File uploads

Upload documents, images, archives, or other files without converting their contents:
```bash
clacks files upload -c "#general" -f report.pdf
clacks files upload -c "#general" -f image.png
clacks files upload -c "#general" -f archive.zip
clacks files upload -f document -t application/pdf
```

Files use the media type inferred from the source filename. Unknown extensions
are uploaded as `application/octet-stream`. Override the type with `-t pdf` or
an explicit media type such as `-t application/pdf`. Known source files retain
syntax highlighting. Use `-f` for binary files; piped input is text.

## Rolodex

Manage aliases for users and channels. Aliases resolve to platform-specific IDs (e.g., Slack user IDs).

Sync from Slack API:
```bash
clacks rolodex sync
```

If Slack rate limits a page, sync waits for `Retry-After` (or uses exponential
backoff if no delay is given) and retries that page. If all five attempts for
one page are rate limited, sync exits with code 75 and leaves aliases unchanged.

Add alias manually:
```bash
clacks rolodex add <alias> -t <target-id> -T <target-type>
clacks rolodex add kartik -t U03QPJ2KMJ6 -T user
clacks rolodex add dev-channel -t C08740LGAE6 -T channel
```

List aliases:
```bash
clacks rolodex list
clacks rolodex list -T user
clacks rolodex list -p slack
```

Remove alias:
```bash
clacks rolodex remove <alias> -T <target-type>
```

Show valid target types for a platform:
```bash
clacks rolodex platforminfo -p slack
clacks rolodex platforminfo -p github
```

## Agent Skills

clacks supports the [Agent Skills](https://agentskills.io) open standard for AI coding assistants.

Codex quick install (global):
```bash
clacks skill --mode codex
# or: uvx --from slack-clacks clacks skill --mode codex
```

Reinstall/update an existing skill install:
```bash
clacks skill --mode codex --force
uvx --from slack-clacks clacks skill --mode codex --force
# for project-local installs, use the matching -project mode
uvx --from slack-clacks clacks skill --mode codex-project --force
```

If `clacks` warns that the installed skill is outdated, rerun the matching
install command with `--force`.

Print SKILL.md to stdout:
```bash
clacks skill
```

Install for Claude Code (global):
```bash
clacks skill --mode claude
```

Install for OpenAI Codex (global):
```bash
clacks skill --mode codex
```

Install for Cursor/Windsurf/Aider (global):
```bash
clacks skill --mode universal
```

Install for VS Code Copilot (project):
```bash
clacks skill --mode github
```

All modes support `-global` and `-project` suffixes (e.g., `claude-project`, `codex-global`).
Install writes a full skill bundle: `SKILL.md`, `agents/openai.yaml`,
`LICENSE.txt`, and `.clacks-skill-manifest.json`.

## Output

All commands output JSON to stdout. Redirect to file:
```bash
clacks auth status -o output.json
```

## Requirements

- Python >= 3.13
- Slack workspace admin approval for OAuth app installation
