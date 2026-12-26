# wild-harness

A code editor for FPGA projects with an AI assistant that works through chat *websites*. Many
sites give you an AI chat but no way to let it work on your files. wild-harness shows the site
in its own window, passes messages back and forth, and gives the AI tools: read, search and
edit project files, run commands, compile and simulate VHDL and Verilog, and call MCP servers.

- **Code** tabs, one for each open file: project files, highlighting for VHDL, Verilog,
  SystemVerilog, Tcl, ModelSim `.do`, constraints (XDC, SDC, QSF, UCF and others), Python, C, C++,
  JSON, XML, YAML, INI, Makefiles and memory files. Proposed changes appear here as red and green
  lines.
- **Browser** tabs, one for each chat: the website, with its message box, send button and reply
  text outlined.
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

Choose a project folder in the toolbar of the code tab and a website in the toolbar of the browser
tab, then describe what you want in the Assistant panel. Enter sends; Shift+Enter starts a new line.

## Sending files and code along

The AI can read project files itself, but each file it asks for takes another message. To save
that, send them with your request:

- **Type `@`** and choose a file, as in `Add a reset to @rtl/counter.vhd`. A file whose name you
  simply write, such as `counter.vhd`, goes along too if it fits in the message and only one file
  has that name.
- **Select code** and press Ctrl+L, or right-click and choose "Ask the assistant about these
  lines". Without a selection the whole file is meant.
- **Right-click a file** in the list and choose "Send along with the request".

What will be sent is shown above the box, with an × to leave it out. If a file is too long for one
message, the first part is sent and the AI is told to read the rest. Files that may hold secrets
are never sent without asking you.

## Undoing what the AI changed

When the AI is done, a **Files changed** card lists the files, each with an **Undo** button. You can
also press **Redo** afterwards. If a file has changed again since, you are asked first. The AI is told
about it with your next request. In the editor, Ctrl+Z also goes back past the AI's changes.

Undo covers files the AI edits or creates. It does not cover what commands or MCP servers change.
The cards are gone once the program is closed, so use Git or another version control for anything
important.

## Approvals

The AI may read, list, search and compile project files freely. Every edit, command, simulation
and MCP call waits for **Allow** or **Decline**. To steer it instead, type what it should do and
press Send.
"Allow all edits this session" and "Allow this tool this session" last until you change project
or close the program. Commands always ask.

File tools cannot leave the project folder or change `.git`. Commands and MCP servers you
approve can do anything you can, so read them first.

## Chats and tabs

Files and chats share one row of tabs. **+** adds a code window or a browser window with one of
your websites, × closes a tab, and tabs can be dragged into another order.

- **Code tabs** have the name of their file, with a * while it has unsaved changes. A file you open
  gets its own tab, or fills the empty code window you are in. All of them show the same project.
- **Browser tabs** each hold one chat with its own website and its own conversation in the
  Assistant panel. Choosing another website in a tab starts a new chat there. **New chat** opens
  the same website in another tab.

The Assistant works in the browser tab you used last, and shows its website at the top. While the
AI is working you can use the code tabs, but not the other chats. A website in a separate Edge
window has one browser tab here; New chat then opens a new tab in that Edge window.

Changing the project starts every chat afresh, as the old ones are about other files.

## Adding a website

Press **Add website...** and give its address (`https://`, or `http://localhost` for a chat page
on your own computer). Sign in on the browser tab if needed. The strip above the page shows
which parts were found:

1. The message box is usually found at once. That is enough to send a first request.
2. Many sites show their send button only after something is typed; it is found then.
3. The reply text is found when the AI answers the first message. A tool call in the answer
   also shows where replies are, even if an earlier guess was wrong.
4. If a part is missing or wrong, press **Pick** and click it on the page. For the reply text you
   click the latest reply, then your own latest message, so the two can be told apart.

If the saved place for replies turns out to hold your own messages, it is found again by itself.
A reply counts as finished once its text stops changing and the page shows no sign that the AI is
still writing, such as a stop button or "Generating response".

If the AI only says what it will do ("I'll check the file first") and stops there, it is asked once
to go ahead. On sites where you press send yourself, that message waits in the box for you.

**Cut-off answers:** when a site stops a long answer and shows a button such as "Continue
generating", the harness presses it if "Press send for me" is on, and asks you to press it
otherwise. It also asks you when the button only says "Continue", as that can mean other things.

**Side panels:** some sites put code in a panel next to the chat (canvas, artifacts). A tool call in
there is run like any other. If the panel holds only code, the AI is asked once to send it as a tool
call. If it keeps using the panel, turn that feature off on the website.

You can also use what the page offers for another answer, such as Duck.ai's **2nd Opinion**. If the
new answer uses a tool, the harness carries on from it. To stay with that AI, press **Continue With
This Answer** on the page before you press Ask; otherwise the result goes to the first AI.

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

wild-harness never sees or stores passwords, PINs or codes. **Open in**, on the browser tab,
sets where a website is used:

| Open in | What it is | Use it for |
| --- | --- | --- |
| This window | The built-in browser, with its own profile for each website | Websites with a password, or none |
| Separate Edge window | Edge (or Chrome) with its own profile for each website | **Smart cards and work accounts** |
| My everyday Edge | The browser you already use, through an extension | When the separate window is blocked |
| Copy and paste | You carry the messages; any browser | When everything else is blocked |

### Smart cards

When you add a website, tick **I sign in with a smart card or my Windows work account**. It then
opens in the separate Edge window. Insert the card, choose the certificate, and enter your PIN
when Windows asks. Take as long as you need.

If the card was not in, or you pressed Cancel, the browser remembers that and does not ask again.
Press **Reopen** (or **Retry card** in the built-in browser) to be asked again.

### What works where

| Method | This window | Separate Edge window | My everyday Edge |
| --- | --- | --- | --- |
| Smart card, client certificate | Yes | Yes | Yes |
| Password and code | Yes | Yes | Yes |
| USB security key | Asks for PIN and touch | Yes | Yes |
| Windows Hello | Uncertain | Yes | Yes |
| Windows account (Kerberos/NTLM) | Set "Windows sign-in hosts" in Settings, then restart | Same | As usual |
| Work account (Microsoft Entra) that needs a company PC | No | Yes, once that Edge profile is signed in | Yes |

Smart card sign-in was tested on Linux: with a software card in the two Edge ways (using Chromium),
and with certificate files in this window. On Windows, none of these has been
tried on a real site yet.

### If your company blocks it

Many companies turn off remote debugging, which the separate window needs; wild-harness says so if
that is the case. Then there are two other ways:

- **My everyday Edge** needs Microsoft's [Playwright Extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm).
  Press Allow in Edge each time it connects. The extension warns that this opens your whole browser
  to the program, with everything you are signed in to. wild-harness uses only the website's tab.
- **Copy and paste** needs nothing installed. Paste each message into the chat, then copy the reply
  with the website's copy button. A reply that uses a tool is picked up as soon as you copy it.

Ask your IT department before using this with a company website, and don't work around a block.

While the separate window is open, other programs on your computer could connect to it.

**Treat the folder `.wild-harness` in your home folder like a password**: it holds your
signed-in sessions.

## Compiling and simulating

The AI can check its own VHDL, Verilog and SystemVerilog with `hcomp`, the program of
[hdl-compile](https://github.com/xTheBearx/hdl-compile). It is not part of this project: choose
yours under **Settings > HDL tools**. HDL Validator brings one along, in its folder
`resources/tools/hdl-compile`. An AI you are already talking to learns of it in a new chat.

- **After each change** to a VHDL or Verilog file, the file and those that use it are compiled, and
  the errors go to the AI with the result of the change. This only reads files, so it does not ask
  you. You can turn it off.
- **At any time:** the AI can have files of the project compiled, also without asking you.
- **Test benches:** the AI names one, and after your Allow it is simulated with the files it needs.
  "Allow this tool this session" covers later runs, except for designs that open files themselves,
  as those could overwrite something.

You need not list files or their order. Files are found by what they declare: of two with the same
entity, the one in the nearest folder is used. A library name other than `work` is given to the files
that are used under it. Folders that FPGA tools make, such as `project.runs`, are left out.

The AI gets a short answer instead of the whole output:

```
FAILED: 3 errors in counter_tb. The first:
  30 ns, tb/counter_tb.vhd:12: q is 2, expected 1
  40 ns, tb/counter_tb.vhd:12: q is 4, expected 2
  50 ns, tb/counter_tb.vhd:12: q is 6, expected 3
What led to the first one:
counter_tb.q = 2 (0010) since 25 ns, set in rtl/counter.vhd:16: q <= count;
  counter_tb.dut.count = 2 (0010) since 25 ns, set in rtl/counter.vhd:12: count <= count + 2;
```

| Answer | Meaning |
| --- | --- |
| PASSED | It ran to its end without errors, and its checks ran. Checks in a branch that was not taken are listed. |
| FAILED | A check failed, the bench printed a failure, or the run broke off. |
| INCOMPLETE | No error, but the bench stopped before some of its checks, for example waiting for a signal. |
| NOT FINISHED | No error until the time limit or the `stop_time`. |
| NO CHECKS | It ran, but it compares nothing, so it proves nothing. |
| NOT RUN | It does not compile, needs a library that is not in the project, or uses something `hcomp` does not support. |

What counts as a check is found by its wording (`assert`, `$error`, a printed "FAIL", calls such as
`check(...)`), so read a bench before you rely on it. PASSED only means that the bench found nothing.

Vendor libraries such as `unisim` are not in your project, so designs that use them can be checked
only in part, and not simulated.

**Version 0.1.5** of hdl-compile gives wrong results for some designs. Of the 449 test benches in
HDL Validator's library, it fails 9 that newer versions pass, among them I2C and SPI flash models. If
an error makes no sense, try a newer version. Newer versions are also an MCP server, which is
started by itself and gives the AI more tools, such as coverage and waveform questions. Those always
ask first, as they can reach files outside the project.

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

## Editing code

The File, Edit, Search and Lines menus above the editor hold every editing command with its key,
and the buttons next to them the most used ones. Right-click the text for the same commands, and
the file list for a new file or folder.

- **Search** finds and replaces in the open file, with **Match case** and **Whole words**. Whole
  words treats `clk_en` as one word, so looking for `clk` skips it. One Ctrl+Z takes back a whole
  **Replace all**.
- **Lines** indents, comments, duplicates, moves and deletes the selected lines, or the line with
  the cursor.
- Tab and Shift+Tab also indent the selection. Escape closes the search bar.

Line endings and encoding are kept as they were.

## When a website does not work

**+** and then **Debug log** opens a tab that shows what the program did and what it found on the
page: which parts it knows, how the message was entered, when the reply came, which tools ran, and
what the website wrote in its console. After a problem, or when you press **Describe page now**, it
also shows how the page is built around the message box and the reply.

**Copy** takes it all, to paste into a bug report. Your messages, the replies, code and file names
are left out unless you tick **Include messages, replies and code**. The names of your websites and
MCP tools are in it, and a website can write anything in its console, so look it through first.
The log is kept in memory only, and is gone when you close the program.

## Limits

- Small chat models sometimes get the tool format wrong. The harness reports the mistake so
  the AI can retry. Choose the strongest model the site offers.
- Long output from a command is shortened in the message. The AI can look up or search the rest
  without running the command again, for the last 10 long outputs.
- Replies may pause while the window is minimised, because browsers stop drawing then.
- Some sites show code in an editor that draws only the lines in view (CodeMirror, Monaco, Ace).
  The harness scrolls through it to read all of it. If a part cannot be read for certain, the call
  is not run and the AI is asked to send it in smaller parts. Monaco shows tabs as spaces, so an
  edit to a file with tabs can fail there.

## Development

```
pip install -e ".[dev]"
ruff check . && pytest
```

Do not add `.exe` files to this repository. A feature that needs a program, such as a simulator or
compiler, must use one the user already has, from the `PATH` or from a path they set.

The window tests use a fake chat site included in `tests/` and need no display. Set
`WILD_HARNESS_BROWSER` to the path of Edge, Chrome or Chromium to include the separate window, and
`HCOMP` to the path of `hcomp` to include real simulations.
