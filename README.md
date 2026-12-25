# wild-harness

A terminal AI assistant that works through chat *websites*. Many sites give you an AI chat
but no way to let it work on your files. wild-harness opens the site in your own browser,
passes messages back and forth, and gives the AI tools: read, search and edit files, run
commands, and call MCP servers.

## Before you use a site

- **Check its terms.** Some sites forbid automated use, and breaking the terms can get your
  access suspended. Duck.ai's terms (checked 25 December 2026) prohibit "automated querying",
  so for that site the harness fills in the message box and **you press Ask**. Whether that is
  enough to satisfy the terms is for you to judge. For a work site, check your employer's policy.
- **What the AI reads goes to the website.** It can read the project folder without asking.
  Files that often hold secrets (`.env`, keys, credentials) need your approval first.
- wild-harness does not get around CAPTCHAs, rate limits or bot checks. It stops and hands
  over to you.

## Install

Needs Python 3.11 or later, and Microsoft Edge or Google Chrome.

```
git clone https://github.com/xTheBearx/wild-harness
cd wild-harness
python -m venv .venv
.venv\Scripts\activate          (Windows)
source .venv/bin/activate       (macOS, Linux)
pip install -e .
```

## Use

```
cd my-project
wild-harness chat duck
```

Type a request. Replies appear in the terminal, and every edit, command and MCP call is shown
for approval first. Answer `y`, `n`, `a` (allow edits, or that one MCP tool, for this session),
or type what the AI should do instead. Commands always ask.

`/new` starts a new conversation, `/read` picks up the latest reply on the page, `/exit` quits.
Ctrl+C stops the current turn.

## Signing in

Each site has its own browser profile in `~/.wild-harness/profiles`, separate from your
everyday browser. When a site wants a sign-in, do it in the browser window; the harness waits
for the message box to appear. It never sees or stores passwords, PINs or codes.

| Method | How it works |
| --- | --- |
| Password and code | Type them in the window as usual. |
| Security key, passkey, Windows Hello | The normal browser or Windows prompt appears. |
| Smart card, client certificate | The browser shows its certificate chooser and PIN prompt. |
| Windows account (Microsoft Entra) | Use Edge, which can pass on your Windows work account. |
| Windows account (Kerberos/NTLM) | Set `auth_servers`, for example `"*.corp.example"`. |

If a sign-in page objects to the harness being attached, run `wild-harness login SITE`. It opens
the same profile with nothing attached. Close the window when done, then start `chat`. This
only helps on sites that remember you after the browser closes.

**Treat `~/.wild-harness/profiles` like a password**: it holds your signed-in sessions. While a
chat is open, other programs running on your computer could connect to that browser window.

## Adding a site

```
wild-harness add work https://ai.corp.example/ --auth-servers "*.corp.example"
```

This opens the site and asks you to click its message box, send button and replies.

### Adding a site by hand

Or write `~/.wild-harness/sites/NAME.toml`. The first three settings are required:

```toml
url = "https://ai.corp.example/"
input = "textarea#prompt"            # message box
reply = "div.assistant-message"      # every AI reply, and nothing else
send = "button[aria-label='Send']"   # leave out to press Enter
submit = "manual"                    # "auto" lets the harness press send
busy = "button.stop"                 # shown only while a reply is being written
blocked = ".captcha"                 # shown when the site needs you
hosts = ["ai.corp.example"]          # messages are only typed on these hosts
frame = ""                           # host of the chat's iframe, if it uses one
max_chars = 12000                    # longest message the site accepts
min_delay = 2.0                      # seconds between automatic messages
stable_seconds = 3.0                 # a reply is finished after this long unchanged
reply_timeout = 180.0
browser = "auto"                     # auto, edge, chrome or a path
auth_servers = ""
```

Set `busy` if replies are cut off because the AI pauses while thinking. A file named
`duck.toml` can hold just the settings you want to change for the built-in site.

## MCP servers

List them in `~/.wild-harness/mcp.json`, in the format other MCP clients use. `${NAME}` is
replaced by an environment variable.

```json
{
  "mcpServers": {
    "files": { "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."] },
    "remote": {
      "url": "https://mcp.example.com/mcp",
      "headers": { "Authorization": "Bearer ${MCP_TOKEN}" }
    }
  }
}
```

Local servers write their messages to `~/.wild-harness/logs`. Servers that need a browser
(OAuth) sign-in are not supported yet.

## Limits

- Small chat models sometimes get the tool format wrong. The harness reports the mistake so
  the AI can retry. Choose the strongest model the site offers.
- File tools cannot leave the project folder or change `.git`. Commands and MCP servers you
  approve can do anything you can, so read them first.
- When a site changes its page, run `add` again or adjust its selectors.
- Sites that draw only the visible part of long code blocks will not work well.

## Development

```
pip install -e ".[dev]"
ruff check . && pytest
```

The browser tests run against a fake chat site included in `tests/`. Set
`WILD_HARNESS_BROWSER` to the path of Edge, Chrome or Chromium to run them.
