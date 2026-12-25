# wild-harness

A code editor for FPGA projects with an AI assistant that works through chat *websites*. Many
sites give you an AI chat but no way to let it work on your files. wild-harness shows the site
in its own window, passes messages back and forth, and gives the AI tools: read, search and
edit project files, run commands, and call MCP servers.

- **Code editor** tab: project files, highlighting for VHDL, Verilog, SystemVerilog, Tcl,
  ModelSim `.do`, constraints (XDC, SDC, QSF, UCF and others), Python, C, C++, JSON, XML, YAML,
  INI, Makefiles and memory files. Proposed changes appear here as red and green lines.
- **Browser** tab: the chat website, with its message box, send button and reply text outlined.
- **Assistant** panel: what you ask, what the AI does, and what needs your approval.

## Before you use a site

- **Check its terms.** Some sites forbid automated use, and breaking the terms can get your
  access suspended. Duck.ai's terms (checked 25 December 2026) prohibit "automated querying",
  so there the harness fills in the message box and **you press Ask**. Whether that is enough to
  satisfy the terms is for you to judge. For a work site, check your employer's policy.
- **What the AI reads goes to the website.** It can read the project folder without asking.
  Files that often hold secrets (`.env`, keys, credentials) need your approval first.
- Qwen's website terms (checked 25 December 2026) forbid "using bots to access the Service" and
  output by "automated or programmatic means". Its models can be run on your own computer instead,
  as described below.
- wild-harness does not get around CAPTCHAs, rate limits or bot checks. It stops and hands
  over to you.

## Install and start

Needs Python 3.11 or later.

```
git clone https://github.com/xTheBearx/wild-harness
cd wild-harness
python -m venv .venv
.venv\Scripts\activate          (Windows)
source .venv/bin/activate       (macOS, Linux)
pip install -e .
wild-harness
```

Choose a project folder and a website at the top, then describe what you want in the Assistant
panel. Enter sends; Shift+Enter starts a new line.

## Approvals

The AI may read, list and search project files freely. Every edit, command and MCP call waits
for **Allow** or **Decline**. To steer it instead, type what it should do and press Send.
"Allow all edits this session" and "Allow this tool this session" last until you change project
or close the program. Commands always ask.

File tools cannot leave the project folder or change `.git`. Commands and MCP servers you
approve can do anything you can, so read them first.

## Chats and tabs

**New chat** (or **+**) opens the website in a new browser tab, and × closes one. Each tab has its
own conversation in the Assistant panel. Tabs cannot be changed while the AI is working. In a
separate Edge window, New chat opens a new tab in that window.

## Adding a website

Press **Add website...** and give its address (`https://`, or `http://localhost` for a chat page
on your own computer). Sign in on the Browser tab if needed. The strip above the page shows
which parts were found:

1. The message box is usually found at once. That is enough to send a first request.
2. Many sites show their send button only after something is typed; it is found then.
3. The reply text is found when the AI answers the first message. A tool call in the answer
   also shows where replies are, even if an earlier guess was wrong.
4. If a part is missing or wrong, press **Pick** and click it on the page. For the reply text you
   click the latest reply, then your own latest message, so the two can be told apart.

By default you press the site's send button yourself. **Settings** can turn on "Press send for me"
for sites that allow it. If replies are cut off because the AI pauses to think, raise "Reply is
done after", or set the "Still-writing selector" to something the page shows only while writing.

## Using a model on your own computer

This needs no account, and nothing leaves your computer. [llama.cpp](https://github.com/ggml-org/llama.cpp)
runs a model and gives it a chat page:

```
llama-server -hf bartowski/Qwen2.5-Coder-7B-Instruct-GGUF:Q4_K_M -c 16384
```

Then add `http://localhost:8080` as a website, and turn on "Press send for me" in Settings.
This page was tested with Qwen2.5-Coder 1.5B and 3B. Models that small handle simple files but
sometimes get file names wrong, so use the largest one your computer runs well.

## Signing in

wild-harness never sees or stores passwords, PINs or codes. Each website has its own browser
profile, separate from your everyday browser.

| Method | Browser tab | Open in Edge instead |
| --- | --- | --- |
| Password and code | Yes | Yes |
| Smart card, client certificate | Asks which certificate to use | Yes |
| USB security key | Asks for PIN and touch | Yes |
| Windows Hello | Uncertain | Yes |
| Windows account (Kerberos/NTLM) | Set "Windows sign-in hosts" in Settings, then restart | Same |
| Windows account (Microsoft Entra) | Not automatic | Yes |

**Open in Edge instead** uses a separate Edge (or Chrome) window for that site; everything else
works the same. While that window is open, other programs on your computer could connect to it.
None of these sign-in methods has been tried on a real site yet.

**Treat the folder `.wild-harness` in your home folder like a password**: it holds your
signed-in sessions.

## MCP servers

Enter them under **Settings > MCP servers**, in the format other MCP clients use:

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

`${NAME}` is replaced by an environment variable. Messages from local servers are written to
`.wild-harness/logs`. Servers that need a browser (OAuth) sign-in are not supported yet.

## Editor keys

Ctrl+S save, Ctrl+Shift+S save all, Ctrl+F find, F3 and Shift+F3 next and previous, Ctrl+/
comment, Tab and Shift+Tab indent the selection, Ctrl+W close. Right-click the file list for a
new file or folder. Line endings and encoding are kept as they were.

## Limits

- Small chat models sometimes get the tool format wrong. The harness reports the mistake so
  the AI can retry. Choose the strongest model the site offers.
- Replies may pause while the window is minimised, because browsers stop drawing then.
- Sites that draw only the visible part of long code blocks will not work well.

## Development

```
pip install -e ".[dev]"
ruff check . && pytest
```

The window tests use a fake chat site included in `tests/` and need no display. Set
`WILD_HARNESS_BROWSER` to the path of Edge, Chrome or Chromium to include the separate window.
