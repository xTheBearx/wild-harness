// Everything the harness does inside a chat page: find its parts, type, press send, read
// replies, let the user click a part, and outline the parts. Runs in each frame.
window.__wh ??= (() => {
  const visible = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== "hidden";
  const enabled = (e) => !e.disabled && e.getAttribute("aria-disabled") !== "true";
  const EDITABLE = "[contenteditable]:not([contenteditable=false])";

  // querySelectorAll that also looks inside open shadow roots when the page itself has no match.
  function all(selector, root = document) {
    if (!selector) return [];
    const found = [...root.querySelectorAll(selector)];
    if (found.length) return found;
    return [...root.querySelectorAll("*")].flatMap((e) => (e.shadowRoot ? all(selector, e.shadowRoot) : []));
  }
  const first = (selector) => all(selector).find(visible);

  // The message box, also when the selector stands for the panel around it.
  const FIELD = `textarea, input:not([type]), input[type=text], ${EDITABLE}`;
  const area = (e) => e.getBoundingClientRect().width * e.getBoundingClientRect().height;
  function fieldIn(e) {
    if (!e || e.matches(FIELD)) return e;
    return all(FIELD, e).filter((f) => visible(f) && !f.parentElement?.closest(EDITABLE)).sort((a, b) => area(b) - area(a))[0];
  }
  function boxAt(selector) {
    const e = first(selector);
    return fieldIn(e) ?? e;
  }

  // Some pages leave parts that are scrolled out of view undrawn, and the browser then gives
  // no text for them. This has them drawn, and returns the text.
  function textOf(e) {
    for (let n = e; n; n = parent(n)) unhide(n);
    e.querySelectorAll("*").forEach(unhide);
    return textIn(e);
  }
  function unhide(e) {
    if (getComputedStyle(e).contentVisibility === "auto") e.style.setProperty("content-visibility", "visible", "important");
  }

  // The text of a code block. Many pages put each line in a block of its own, and then the
  // browser's text has a blank line twice, or not at all.
  function codeOf(e) {
    const parts = [...e.children], bare = [...e.childNodes].some((n) => n.nodeType === 3 && n.data.trim());
    if (bare || !parts.length) return e.innerText ?? "";
    if (parts.length === 1 && e.childNodes.length === 1) return codeOf(parts[0]);
    const block = (c) => /^(block|flex|grid|list-item|flow-root)$/.test(getComputedStyle(c).display);
    if (/flex|grid/.test(getComputedStyle(e).display) || !parts.every(block)) return e.innerText;
    return parts.map((c) => codeOf(c).replace(/\n$/, "")).join("\n");
  }
  function textIn(e) {
    if (e.matches(EDITOR)) return editorText(e);
    if (e.matches("pre")) return codeOf(e);
    let text = e.innerText ?? "";
    for (const ed of e.querySelectorAll(EDITOR)) {
      const shown = ed.innerText.trim();
      if (shown) text = text.replace(shown, () => editorText(ed));
    }
    for (const p of e.querySelectorAll("pre")) {
      if (p.closest(EDITOR)) continue;
      const drawn = p.innerText.trim(), code = codeOf(p).trim();
      if (drawn !== code) text = text.replace(drawn, () => code);
    }
    return text;
  }

  // --- code editors in the page --------------------------------------------------------
  // Many sites show code in one of these. They draw only the lines in view, apart from the line
  // numbers, so the text is put together from what they draw while they are scrolled.
  const KINDS = {
    ".cm-editor": {line: ".cm-line", number: ".cm-lineNumbers .cm-gutterElement", from: ".cm-content", tall: ".cm-content", all: (ed) => !ed.querySelector(".cm-gap")},
    ".CodeMirror": {line: ".CodeMirror-code .CodeMirror-line", number: ".CodeMirror-linenumber", from: ".CodeMirror-sizer", tall: ".CodeMirror-sizer"},
    ".monaco-editor": {line: ".view-lines > .view-line", number: ".margin-view-overlays .line-numbers", from: ".lines-content", tall: ".margin", all: (ed) => height(ed) <= ed.clientHeight + 1},
    ".ace_editor": {line: ".ace_text-layer > .ace_line, .ace_line_group", number: ".ace_gutter-cell", from: ".ace_scroller", tall: ".ace_scrollbar-v > *"},
  };
  const EDITOR = Object.keys(KINDS).join(", ");
  const kindOf = (ed) => KINDS[Object.keys(KINDS).find((k) => ed.matches(k))];
  function letters(e) { // of one line, where an editor may show a tab or an empty line as something else
    if (e.localName === "span" && e.getAttribute("class") === "") return ""; // Monaco's indent of a row that goes on
    let out = "";
    for (const n of e.childNodes)
      if (e.matches(".ace_line_group") && out) out += letters(n).replace(/^\u00a0+/, ""); // the same for Ace
      else out += n.nodeType === 3 ? n.data : n.hasAttribute?.("cm-text") ? n.getAttribute("cm-text") : letters(n);
    return out;
  }
  // The lines an editor has drawn now, from top to bottom, with their numbers if it shows any.
  function rowsOf(ed) {
    const kind = kindOf(ed), numbers = new Map();
    const from = (ed.querySelector(kind.from)?.getBoundingClientRect().top ?? 0) - (ed.querySelector(".ace_scrollbar-v")?.scrollTop ?? 0);
    for (const n of ed.querySelectorAll(kind.number))
      if (/^\s*\d+\s*$/.test(n.textContent) && visible(n)) numbers.set(Math.round(n.getBoundingClientRect().top), Number(n.textContent));
    const out = [];
    for (const e of ed.querySelectorAll(kind.line)) {
      const box = e.getBoundingClientRect(), top = Math.round(box.top);
      const near = [0, -1, 1, -2, 2].find((d) => numbers.has(top + d));
      out.push({e, y: box.top - from, h: box.height, n: near === undefined ? 0 : numbers.get(top + near), text: letters(e).replace(/[\u200b\u200c\ufeff]/g, "")});
    }
    out.sort((a, b) => a.y - b.y);
    const plain = (lines) => lines.map((l) => ({...l, text: l.text.replace(/\u00a0/g, " ")}));
    if (!numbers.size) return plain(out);
    // A long line can take several rows, of which only the first has the number.
    const lines = [];
    for (const row of out) {
      if (row.n) lines.push(row);
      else if (lines.length) { lines.at(-1).text += row.text; lines.at(-1).h += row.h; }
    }
    return plain(lines);
  }
  const follows = (a, b) => (a.n && b.n ? b.n === a.n + 1 : Math.abs(a.y + a.h - b.y) <= 2);
  function unbroken(lines) {
    const gap = lines.findIndex((l, i) => i > 0 && !follows(lines[i - 1], l));
    return gap < 0 ? lines : lines.slice(0, gap);
  }
  function height(ed) { // of all lines together
    const e = ed.querySelector(kindOf(ed).tall);
    return e ? Math.max(e.getBoundingClientRect().height, e.scrollHeight) : 0;
  }
  function whole(ed, lines) { // whether every line is drawn
    if (!lines.length || unbroken(lines).length < lines.length || unsure(ed)) return false;
    const sum = lines.reduce((s, l) => s + l.h, 0);
    // CodeMirror marks what it leaves out. The others are measured.
    return kindOf(ed).all?.(ed) || (!ed.matches(".cm-editor") && sum >= height(ed) - Math.min(12, lines[0].h * 0.8));
  }
  // Whether the last line of all is among these: nothing comes after it, or only empty space.
  function atEnd(ed, lines) {
    const last = lines.at(-1), gap = [...ed.querySelectorAll(".cm-gap")].at(-1);
    if (!last || (gap && last.e.compareDocumentPosition(gap) & Node.DOCUMENT_POSITION_FOLLOWING)) return false;
    const under = ed.getBoundingClientRect().bottom - last.e.getBoundingClientRect().top - last.h;
    return last.y + last.h >= height(ed) - 12 || under > 30 || ed.matches(".cm-editor");
  }
  // Without line numbers, Monaco does not show whether a row starts a line or goes on with one.
  function unsure(ed) {
    const lines = ed.querySelector(".view-lines"), width = (e) => e?.getBoundingClientRect().width ?? 0;
    if (!lines || ed.querySelector(".margin-view-overlays .line-numbers") || width(lines) > width(ed)) return false;
    return Math.max(0, ...[...lines.querySelectorAll(".view-line > span")].map(width)) > width(lines) * 0.6;
  }
  // The harness never runs a call with this line in it: a part of the text is not known.
  const CUT = (ed) => `@@cut ${Math.round(height(ed))}`;
  let rolled = new WeakMap(), full = false;
  function editorText(ed) {
    const now = rowsOf(ed), known = full && rolled.get(ed);
    if (known?.done && now.every((l) => known.lines.get(keyOf(l))?.text.startsWith(l.text))) {
      const lines = sorted(known.lines), run = unbroken(lines);
      return run.map((l) => l.text).join("\n") + (run.length < lines.length || !known.end || known.unsure ? "\n" + CUT(ed) : "");
    }
    return whole(ed, now) ? now.map((l) => l.text).join("\n") : CUT(ed);
  }
  const keyOf = (l) => l.n || `y${Math.round(l.y)}`;
  const sorted = (lines) => [...lines.values()].sort((a, b) => (a.n && b.n ? a.n - b.n : a.y - b.y));

  function scrollers(ed) {
    const own = [...ed.querySelectorAll(".cm-scroller, .CodeMirror-scroll, .ace_scrollbar-v")];
    for (let n = ed; n; n = parent(n)) if (n.scrollHeight > n.clientHeight + 1) own.push(n);
    return own.map((e) => ({e, top: e.scrollTop}));
  }
  function wheel(ed, by) { // Monaco scrolls by itself, so it has to be told as a mouse does
    ed.querySelector(".view-lines")?.dispatchEvent(new WheelEvent("wheel", {deltaY: by, wheelDeltaY: -2.4 * by, bubbles: true, cancelable: true}));
  }
  function scrollTo(ed, line, y) {
    const bar = ed.querySelector(".ace_scrollbar-v"), monaco = ed.matches(".monaco-editor");
    if (bar || monaco) ed.scrollIntoView({block: "nearest", behavior: "instant"});
    if (bar) bar.scrollTop = y;
    else if (monaco) wheel(ed, y - (rowsOf(ed)[0]?.y ?? 0));
    else if (line) line.scrollIntoView({block: "start", behavior: "instant"});
    else {
      for (const e of ed.querySelectorAll(".cm-scroller, .CodeMirror-scroll")) e.scrollTop = 0;
      ed.scrollIntoView({block: "start", behavior: "instant"});
    }
  }
  // Go on collecting the lines of the editors that hold the reply. Returns whether there is more
  // to do, after a moment in which they can draw.
  function unroll(s, message, first) {
    if (first) rolled = new WeakMap();
    const last = all(s.reply).at(-1), parts = [...(last ? [last] : []), ...besides(s, message)];
    for (const ed of parts.flatMap((p) => (p.matches(EDITOR) ? [p] : [...p.querySelectorAll(EDITOR)]))) {
      const now = rowsOf(ed);
      let r = rolled.get(ed);
      if (r?.done) continue;
      if (!r) {
        rolled.set(ed, r = {lines: new Map(), done: false, end: false, still: 0, reach: 0, at: scrollers(ed), y: now[0]?.y ?? 0});
        if (whole(ed, now)) {
          now.forEach((l) => r.lines.set(keyOf(l), l));
          r.done = r.end = true;
          continue;
        }
        scrollTo(ed, null, 5); // Ace takes no notice of the first move
        return true;
      }
      if (!r.top) {
        r.top = true;
        scrollTo(ed, null, 0);
        return true;
      }
      for (const l of now) if (l.text.length > (r.lines.get(keyOf(l))?.text.length ?? -1)) r.lines.set(keyOf(l), l);
      r.end ||= atEnd(ed, now);
      r.unsure ||= unsure(ed);
      const run = unbroken(sorted(r.lines)), end = run.at(-1);
      r.still = run.length > r.reach ? 0 : r.still + 1;
      r.reach = run.length;
      if (r.still < 4) {
        const reached = now.findLast((l) => run.some((k) => keyOf(k) === keyOf(l)));
        scrollTo(ed, reached?.e, end?.y ?? 0);
        return true;
      }
      r.done = true;
      if (ed.matches(".monaco-editor")) wheel(ed, r.y - (now[0]?.y ?? 0));
      for (const {e, top} of r.at) e.scrollTop = top;
    }
    return false;
  }

  // Text next to the chat, such as code in a panel, that was not on the page when the message
  // was typed. What belongs to the conversation itself does not count.
  const PIECE = `pre, textarea, ${EDITOR}, ${EDITABLE}`;
  const outer = (list) => list.filter((e) => !list.some((o) => o !== e && o.contains(e)));
  const pieceText = (e) => ("value" in e ? e.value : e.matches(EDITOR + ", pre") ? textIn(e) : e.innerText) ?? "";
  let old = null;
  function besides(s, message) {
    const said = all(s.reply), last = said.at(-1), box = boxAt(s.input), sent = squash(message);
    if (!old || !last) return [];
    let found = outer([...document.querySelectorAll(PIECE)].filter((e) => visible(e) && !said.some((r) => r.contains(e)) && !(box && around(box).contains(e)) && !e.contains(box)));
    found = found.filter((e) => { const text = pieceText(e), t = squash(text); return (t.length >= 20 || text.startsWith("@@cut")) && !old.has(t) && !sent.includes(t); });
    if (!found.length || message === undefined) return found;
    let chat = shownAt(message) ?? last;
    while (chat && !(chat.contains(last) && chat !== last)) chat = parent(chat);
    return found.filter((e) => !chat?.contains(e));
  }

  // --- selectors ---------------------------------------------------------------------
  const quote = (v) => '"' + v.replace(/["\\]/g, "\\$&") + '"';
  // Values with long digit runs or colons are usually generated and change on every visit.
  const steady = (v) => v && v.length < 80 && !/\d{3}|[:\n]/.test(v);
  const classes = (e) => [...e.classList].filter(steady).map((c) => "." + CSS.escape(c));
  const parent = (e) => e.parentElement || (e.getRootNode().host ?? null);
  const NAMES = ["data-testid", "data-test-id", "name", "id", "aria-label", "title", "role", "type"];

  function control(e) {
    const root = e.getRootNode(), tag = e.localName;
    const options = NAMES.filter((a) => steady(e.getAttribute(a))).map((a) => `${tag}[${a}=${quote(e.getAttribute(a))}]`);
    options.push(tag, ...classes(e).map((c) => tag + c), tag + classes(e).join(""));
    // Last, as it is in the user's language, and some pages change it all the time.
    if (steady(e.getAttribute("placeholder"))) options.push(`${tag}[placeholder=${quote(e.getAttribute("placeholder"))}]`);
    const found = options.find((s) => root.querySelectorAll(s).length === 1);
    if (found) return found;
    const path = [];
    for (let n = e; n && n.localName !== "body"; n = n.parentElement)
      path.unshift(`${n.localName}:nth-child(${[...n.parentNode.children].indexOf(n) + 1})`);
    return path.join(" > ");
  }

  // A selector for every AI reply and no user message, given one of each.
  function replies(reply, user) {
    const root = reply.getRootNode(), chain = [];
    for (let n = reply; n && n.nodeType === 1 && !n.contains(user); n = parent(n)) chain.unshift(n);
    for (const least of [2, 1]) // prefer a selector already seen to match several replies
      for (const e of chain) {
        const tag = e.localName, options = [];
        const data = e.getAttributeNames().filter((a) => a.startsWith("data-") || a === "role");
        for (const a of data) {
          const v = e.getAttribute(a);
          if (steady(v) && !/\d|^(true|false)$/.test(v)) options.push(`${tag}[${a}=${quote(v)}]`);
        }
        for (const a of data) options.push(`${tag}[${a}]`);
        options.push(...classes(e).map((c) => tag + c));
        if (e.classList.length) options.push(tag + classes(e).join(""));
        for (const s of options) {
          const hits = [...root.querySelectorAll(s)];
          if (hits.length >= least && hits.at(-1) === e
              && !hits.some((m) => m.contains(user) || user.contains(m) || m.parentElement?.closest(s))) return s;
        }
      }
    return "";
  }

  // --- automatic detection -----------------------------------------------------------
  const REPLY = [
    '[data-message-author-role="assistant"]', '[data-role="assistant"]', '[data-author="assistant"]',
    '[data-message-role="assistant"]', '[data-sender="assistant"]', "div[data-activeresponse]",
    '[data-testid*="assistant-message"]', '[data-testid*="bot-message"]', ".assistant-message",
    ".message.assistant", ".bot-message", ".ai-message", ".message-assistant", ".message-bot",
  ];
  const label = (e) => [e.getAttribute("aria-label"), e.getAttribute("data-testid"), e.title, e.id, e.innerText, e.value]
    .filter((v) => typeof v === "string").join(" ").toLowerCase();

  const SKIP = /stop|cancel|voice|dictat|micro|attach|upload|file|model/;
  // Some editors write their placeholder into the box as real text.
  function content(box) {
    const text = ("value" in box ? box.value : box.innerText).trim();
    const hints = [box, ...box.querySelectorAll("*")].flatMap((e) => ["aria-placeholder", "placeholder", "data-placeholder"].map((a) => e.getAttribute(a)?.trim()));
    const drawn = [...box.querySelectorAll('[contenteditable=false], [class*="placeholder"]')].map((e) => (e.innerText ?? "").trim());
    return [...hints, ...drawn].includes(text) ? "" : text;
  }
  function around(box) { // the message box with its buttons
    let area = box.closest("form") ?? box;
    if (area === box)
      for (let next = parent(box); next && next !== document.body; next = parent(next)) {
        if (next.getBoundingClientRect().height > Math.max(300, innerHeight / 2)) break; // the page, not the box's frame
        area = next;
      }
    return area;
  }
  const near = (box) => [...around(box).querySelectorAll("button, [role=button]")].filter((b) => visible(b) && enabled(b));
  // Which buttons are usable while the box is empty. One that joins them once there is text
  // is the send button, even if nothing about it says so.
  // Once the harness has typed, only typing again updates this, so the stop button shown
  // during a reply is not taken for one that is always there.
  let idle = null, typedOnce = false;
  const noteIdle = (box) => { if (!content(box)) idle = new WeakSet(near(box)); };

  // A stop button that was not there before the message was sent: a reply is being written.
  function writing(box) {
    return Boolean(box && idle) && near(box).some((b) => !idle.has(b) && /\bstop\b/.test(label(b)) && !/record|listen|dictat|voice/.test(label(b)));
  }

  // Other signs that a reply is being written: something marked as busy or streaming, or a
  // status such as "Generating response". They are less sure than a stop button, so they only
  // make the harness wait longer. Those shown before the message was sent mean something else.
  const BUSY = '[aria-busy="true"], [data-is-streaming="true"], [data-streaming="true"], [role="progressbar"]:not([aria-valuenow]), .result-streaming, [class*="typing-indicator"]';
  const STATUS = '[role="status"], [aria-live="polite"], [aria-live="assertive"]';
  const AT_WORK = /^\W*(generating|thinking|processing|typing|writing|loading|working|searching|reasoning|answering)\b.{0,60}$/i;
  let usual = new WeakSet(), stale = new Set();
  function signs() {
    const found = [...document.querySelectorAll(BUSY)].filter(visible).map((e) => ({e, sign: BUSY.split(", ").find((s) => e.matches(s))}));
    for (const e of document.querySelectorAll(STATUS)) {
      const text = (e.innerText ?? "").trim();
      if (AT_WORK.test(text) && visible(e)) found.push({e, sign: text.toLowerCase().replace(/\d+/g, "")});
    }
    for (const sign of stale) if (!found.some((f) => f.sign === sign)) stale.delete(sign); // it went off after all
    return found.filter(({e, sign}) => !usual.has(e) && !stale.has(sign));
  }
  // A sign that stays on long after the text stopped changing says nothing about replies.
  function ignoreSigns() {
    for (const {sign} of signs()) stale.add(sign);
    return true;
  }

  function detect() {
    const out = {input: "", send: "", reply: ""};
    if (all("input[type=password]").some(visible)) return out; // a sign-in page
    const hint = (e) => `${e.getAttribute("placeholder") ?? ""} ${e.getAttribute("aria-label") ?? ""} ${e.getAttribute("name") ?? ""}`.toLowerCase();
    const boxes = [...all("textarea"), ...all(EDITABLE), ...all("input[type=text], input:not([type])").filter((e) => /ask|message|chat|prompt/.test(hint(e)))]
      .filter((e) => visible(e) && enabled(e) && !e.readOnly && e.getAttribute("aria-readonly") !== "true" && !REPLY.some((r) => e.closest(r)) && !/search|filter/.test(hint(e)) && !e.parentElement?.closest(EDITABLE));
    const score = (e) => (/ask|message|chat|prompt|question/.test(hint(e)) ? 1e4 : 0) + e.getBoundingClientRect().bottom + e.getBoundingClientRect().width / 10;
    const box = boxes.sort((a, b) => score(b) - score(a))[0];
    if (box) {
      out.input = control(box);
      for (let area = parent(box), i = 0; area && i < 6 && !out.send; area = parent(area), i++) {
        const buttons = [...area.querySelectorAll("button, [role=button], input[type=submit]")]
          .filter((b) => visible(b) && !SKIP.test(label(b)));
        const send = buttons.find((b) => /\b(send|submit|ask)\b|send/.test(label(b))) ?? buttons.find((b) => b.getAttribute("type") === "submit");
        if (send) out.send = control(send);
      }
      if (!typedOnce) noteIdle(box);
      if (!out.send && idle && content(box)) {
        const revealed = near(box).filter((b) => !idle.has(b) && !SKIP.test(label(b))).at(-1);
        if (revealed) out.send = control(revealed);
      }
    }
    out.reply = REPLY.find((s) => all(s).some((e) => visible(e) && !(box && e.contains(box)))) ?? "";
    return out;
  }

  // --- talking -----------------------------------------------------------------------
  function state(s) {
    const found = all(s.reply), last = found.at(-1), text = last ? said(last) : "", box = boxAt(s.input);
    return {
      host: location.hostname,
      input: Boolean(boxAt(s.input)),
      field: box && !box.matches(s.input) ? control(box) : "", // better than the selector in use
      send: all(s.send).some(visible),
      sendable: s.send ? all(s.send).some((e) => visible(e) && enabled(e)) : true,
      busy: s.busy ? all(s.busy).some((e) => visible(e) && enabled(e)) : writing(boxAt(s.input)),
      writing: signs().length > 0,
      signs: signs().map((f) => f.sign.split(/\s+/).slice(0, 2).join(" ")),
      blocked: all(s.blocked).some(visible),
      count: found.length,
      text,
      more: more(s) ? words(more(s)) : "",
      beside: besides(s).reduce((sum, e) => sum + pieceText(e).length + (e.matches(EDITOR) ? height(e) : 0), 0),
      empty: Boolean(last && !text && [...last.querySelectorAll("button, [role=button]")].some(visible)),
    };
  }

  // The button for the rest of an answer that was cut off.
  const words = (b) => ((b.innerText ?? "").trim() || b.getAttribute("aria-label") || b.title || "").trim();
  const MORE = /^(continue|keep|resume) (generating|generation|writing|answering|going|(the )?(response|answer|reply|output))$|^continue$/i;
  function more(s) {
    const last = all(s.reply).at(-1);
    return last && all("button, [role=button]").findLast((b) => MORE.test(words(b)) && visible(b) && enabled(b)
      && (last.contains(b) || last.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)
      && !b.closest("dialog, [role=dialog], [role=alertdialog], nav, aside"));
  }
  function pressMore(s, hosts) {
    const button = allowed(hosts) && more(s);
    button?.click();
    return Boolean(button);
  }

  // Finds the reply to a message that was just sent, on a page whose replies are not known
  // yet: the longest text that follows the message inside the conversation.
  // Pages may format the message (Markdown), so only the letters and digits of its start count.
  const squash = (t) => (t ?? "").replace(/[^\p{L}\p{N}]+/gu, "");

  // Complete tool calls on the page that are not part of the message just sent (its
  // instructions hold an example).
  const WHOLE = /^[ \t]*@@tool[ \t\u00a0]+\S+[^]*?^[ \t]*@@end\s*$/m;
  function toolCalls(sent, box) {
    const found = new Map();
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, (n) => (n.data.includes("@@") ? 1 : 3));
    while (walker.nextNode()) {
      let at = walker.currentNode.parentElement;
      if (at.closest("script, style, textarea") || layer?.contains(at) || box?.contains(at)) continue;
      const code = at.closest(EDITOR);
      if (code) {
        const text = textIn(code), call = text.match(WHOLE);
        if (call && !sent.includes(squash(call[0]))) found.set(code, {at: code, text});
        continue;
      }
      at = at.closest("pre") ?? at;
      for (let i = 0; i < 4 && !WHOLE.test(at.innerText) && at.parentElement && at.parentElement !== document.body && !(box && at.parentElement.contains(box)); i++) at = at.parentElement;
      const text = textIn(at), call = text.match(WHOLE);
      if (call && !sent.includes(squash(call[0]))) found.set(at, {at, text});
    }
    return [...found.values()].filter((c) => ![...found.keys()].some((e) => e !== c.at && c.at.contains(e)));
  }
  let before = null; // the calls already on the page when the last message was typed

  function learn(s, message) {
    const box = boxAt(s.input), sent = squash(message);
    textOf(document.body);
    const start = sent.slice(0, 80), end = sent.slice(-40);
    const has = (e, parts) => {
      if (e === box || e === layer) return false;
      let text = squash(e.innerText);
      if (box && e.contains(box)) text = text.replace(squash(box.innerText), "");
      const at = text.indexOf(parts[0]);
      return at >= 0 && (parts.length === 1 || text.includes(parts[1], at));
    };
    // A page may shorten a long message; then its start has to do.
    const parts = [[start, end], [start]].find((p) => start && has(document.body, p));
    if (!parts) {
      // The page does not show the message in a form that can be found. A tool call that was
      // not there before it was sent is still a sure sign of the reply.
      const fresh = before ? toolCalls(sent, box).filter((c) => !before.has(squash(c.text))) : [];
      return {sent: fresh.length > 0, selector: "", text: "", calls: fresh.map((c) => c.text)};
    }
    let user = document.body;
    for (let next = user; next; next = [...user.children].findLast((e) => has(e, parts))) user = next;
    const wordy = (e) => {
      const buttons = [...e.querySelectorAll("button, [role=button]")].map((b) => squash(b.innerText)).join("");
      return visible(e) && !e.matches("button, [role=button]") && squash(e.innerText).length > buttons.length;
    };
    const calls = toolCalls(sent, box).filter((c) => !before?.has(squash(c.text)) // never run an old call again
      && user.compareDocumentPosition(c.at) & Node.DOCUMENT_POSITION_FOLLOWING && !user.contains(c.at));
    const texts = calls.map((c) => c.text);
    // With a tool call after the message, the reply is the part that holds it.
    const fits = (e) => wordy(e) && (!calls.length || calls.some((c) => e.contains(c.at)));
    let reply = null;
    for (let n = user; !reply && n.parentElement && !(box && n.parentElement.contains(box) && n.contains(box)); n = n.parentElement) {
      for (let e = n.nextElementSibling; e; e = e.nextElementSibling)
        if (!(box && e.contains(box)) && fits(e) && (!reply || e.innerText.length > reply.innerText.length)) reply = e;
      if (box && n.parentElement.contains(box)) break; // beyond here is the page around the chat
    }
    if (!reply) return {sent: true, selector: "", text: "", calls: texts};
    const text = reply.innerText;
    for (let next = reply; next; next = [...reply.children].find((c) => squash(c.innerText) === squash(text) && !c.matches("p, pre, ul, ol, table, h1, h2, h3, h4")))
      reply = next;
    return {sent: true, selector: replies(reply, user), text, calls: texts};
  }

  // The part of the page that shows the message, or null.
  function shownAt(message) {
    const start = squash(message).slice(0, 80);
    let user = null;
    if (start) for (let e = document.body; e; e = [...e.children].findLast((c) => c !== layer && squash(textOf(c)).includes(start))) user = e;
    return user === document.body ? null : user;
  }

  // Whether the last reply comes after the message, so it answers that one and not an earlier
  // one. Null if the page does not show the message.
  function answered(s, message) {
    const user = shownAt(message), last = all(s.reply).at(-1);
    if (!user || !last) return null;
    return Boolean(user.compareDocumentPosition(last) & Node.DOCUMENT_POSITION_FOLLOWING);
  }

  // The reply without the page's own small print: button rows, code headers, token counts,
  // and headings such as "Duck.ai said" that are there only for screen readers.
  function said(reply) {
    const drawn = textOf(reply);
    const BUTTON = "button, [role=button]", TEXT = "p, pre, li, table, blockquote, h1, h2, h3, h4, h5, h6";
    const extra = [];
    const walk = (e) => {
      for (const c of e.children) {
        const text = (c.innerText ?? "").trim(), small = c.matches(BUTTON) || (c.querySelector(BUTTON) && text.length <= 60);
        if (small && !c.matches(TEXT) && !c.querySelector(TEXT) && !c.closest(TEXT)) { if (text) extra.push(text); }
        else walk(c);
      }
    };
    walk(reply);
    const labels = [];
    let full = drawn;
    for (const h of reply.querySelectorAll('h1, h2, h3, h4, h5, h6, [id^="heading-"]')) {
      const line = (h.innerText ?? "").trim(), size = h.getBoundingClientRect();
      const label = h.id.startsWith("heading-") || (size.width <= 1 && size.height <= 1);
      if (!label || !line || !full.trimStart().startsWith(line)) continue;
      full = full.trimStart().slice(line.length);
      labels.push(h);
    }
    let text = full, from = 0;
    for (const x of extra) {
      for (let at = text.indexOf(x, from); at >= 0; at = text.indexOf(x, at + 1)) {
        const end = at + x.length; // only whole lines, never part of a sentence
        if ((at && text[at - 1] !== "\n") || (end < text.length && text[end] !== "\n")) continue;
        text = text.slice(0, at) + text.slice(end);
        from = at;
        break;
      }
    }
    // Some sites put a draft in a field where the user can change it.
    const drafts = [...reply.querySelectorAll("textarea")].map((t) => t.value.trim()).filter(Boolean);
    if (drafts.length) return [text, ...drafts].join("\n\n");
    if (text.trim()) return text;
    // A very short reply can share a row with buttons, but buttons alone are no reply.
    const walker = document.createTreeWalker(reply, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const at = walker.currentNode.parentElement;
      if (walker.currentNode.data.trim() && !at.closest(BUTTON) && visible(at) && !labels.some((h) => h.contains(at))) return full;
    }
    return "";
  }

  function read(s, message) {
    const last = all(s.reply).at(-1);
    if (!last) return {text: "", blocks: [], panel: ""};
    full = true;
    try {
      const blocks = outer([...last.querySelectorAll(`pre, ${EDITOR}`)]);
      return {text: said(last), blocks: blocks.map(textIn), panel: besides(s, message).map(pieceText).join("\n\n")};
    } finally { full = false; }
  }

  // After a turn the user may get another answer on the page: a second opinion from another AI,
  // or a new try. It counts only while the conversation is the same one, and only if it is new.
  let rest = null;
  function settle(s, message) {
    textOf(document.body);
    const last = all(s.reply).at(-1), anchor = shownAt(message) ?? last;
    before = new Set(toolCalls("", boxAt(s.input)).map((c) => squash(c.text)));
    rest = anchor && {anchor, sign: squash(anchor.innerText).slice(0, 200), last, size: -1, found: null};
    return rest ? (last ? said(last) : "") : null;
  }
  function later(s, message) {
    if (!rest?.anchor.isConnected || !squash(rest.anchor.innerText).includes(rest.sign)) return null;
    const size = document.body.textContent.length; // looking closer takes long on a long page
    if (size === rest.size) return rest.found;
    const last = all(s.reply).at(-1), calls = learn(s, message).calls ?? [];
    const fresh = last && last !== rest.last && last !== rest.anchor
      && rest.anchor.compareDocumentPosition(last) & Node.DOCUMENT_POSITION_FOLLOWING;
    let found = {text: "", blocks: []};
    if (fresh) { const {text, blocks} = read(s, message); found = {text, blocks}; }
    if (calls.length && !found.text.includes("@@tool")) found = {text: calls.map((c) => c.trim()).join("\n"), blocks: calls};
    Object.assign(rest, {size, found});
    return found;
  }

  // The host is checked in the same step as the typing, so a page that has just moved on
  // to another site can never receive the message.
  const allowed = (hosts) => hosts.includes(location.hostname);

  // Editors that keep the text in a form of their own. They take it only the way a user pastes.
  const PASTED = "[data-slate-editor], [data-lexical-editor], .public-DraftEditor-content";

  // Get ready to replace what is in the box. Returns how the text has to be entered.
  function select(s, hosts) {
    const box = allowed(hosts) && boxAt(s.input);
    if (!box) return "";
    rest = null;
    noteIdle(box);
    usual = new WeakSet(signs().map(({e}) => e));
    typedOnce = true;
    textOf(document.body);
    before = new Set(toolCalls("", box).map((c) => squash(c.text)));
    old = new Set(outer([...document.querySelectorAll(PIECE)]).map((e) => squash(pieceText(e))));
    box.focus();
    if ("value" in box) {
      box.select();
      return "value";
    }
    // From the first to the last place for text, leaving out a placeholder.
    const spots = [], walker = document.createTreeWalker(box, NodeFilter.SHOW_ALL, (n) =>
      n.nodeType === 1 && n.getAttribute("contenteditable") === "false" ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT);
    while (walker.nextNode()) if (!walker.currentNode.firstChild) spots.push(walker.currentNode);
    if (spots.length) {
      const from = spots[0], to = spots.at(-1), text = (n) => n.nodeType === 3, at = (n) => [...n.parentNode.childNodes].indexOf(n);
      getSelection().setBaseAndExtent(text(from) ? from : from.parentNode, text(from) ? 0 : at(from), text(to) ? to : to.parentNode, text(to) ? to.length : at(to));
    } else getSelection().selectAllChildren(box);
    return box.closest(PASTED) ? "paste" : "type";
  }

  function fill(s, text, hosts, how) {
    const box = allowed(hosts) && boxAt(s.input);
    if (!box) return false;
    if (how === "value") {
      const proto = box.localName === "textarea" ? HTMLTextAreaElement : HTMLInputElement;
      Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(box, text);
      box.dispatchEvent(new InputEvent("input", {bubbles: true, inputType: "insertText"}));
      box.dispatchEvent(new Event("change", {bubbles: true}));
    } else if (how === "type") document.execCommand("insertText", false, text);
    else {
      const data = new DataTransfer();
      data.setData("text/plain", text);
      box.dispatchEvent(new ClipboardEvent("paste", {bubbles: true, cancelable: true, clipboardData: data}));
    }
    return true;
  }

  const typed = (s) => { const box = boxAt(s.input); return box ? ("value" in box ? box.value : box.innerText.replace(/[\uFEFF\u200B]/g, "")) : ""; };

  function send(s, hosts) {
    if (!allowed(hosts)) return false;
    if (s.send) {
      const button = all(s.send).find((e) => visible(e) && enabled(e));
      button?.click();
      return Boolean(button);
    }
    const box = boxAt(s.input), key = {key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true};
    if (!box) return false;
    if (box.dispatchEvent(new KeyboardEvent("keydown", key))) box.closest("form")?.requestSubmit();
    box.dispatchEvent(new KeyboardEvent("keyup", key));
    return true;
  }

  // --- the debug log -----------------------------------------------------------------
  // How the page is built around the message box and the last reply. It holds none of the chat's
  // text, only how long each text is, but does hold the words on short buttons.
  const PLAIN = /^[\w.:-]{1,40}$/, CONTROL = `button, [role=button], ${FIELD}`;
  function name(e) {
    let out = e.localName + (PLAIN.test(e.id) ? "#" + e.id : "");
    out += [...e.classList].slice(0, 5).map((c) => "." + c.slice(0, 30)).join("");
    for (const a of e.getAttributeNames()) {
      if (!/^(role|type|name|contenteditable|disabled|placeholder|aria-|data-)/.test(a)) continue;
      const v = e.getAttribute(a), hint = /^(placeholder|aria-label)$/.test(a) && e.matches(CONTROL) && v.length <= 40;
      out += PLAIN.test(v) || hint ? `[${a}=${v}]` : v ? `[${a}=(${v.length})]` : `[${a}]`;
    }
    const own = "value" in e && e.matches(FIELD) ? e.value : [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.data).join("").trim();
    const shown = e.matches("button, [role=button]") ? (e.innerText ?? "").trim() : "";
    if (shown && shown.length <= 25) out += ` "${shown.replace(/\s+/g, " ")}"`;
    else if (own) out += ` (${own.length} characters)`;
    return out + (visible(e) || e.querySelector("*") ? "" : " hidden");
  }
  const inside = (e) => [...(e.shadowRoot ?? e).children].filter((c) => c !== layer && !c.matches("svg, script, style, link, meta, template"));
  function tree(root, room) {
    const lines = [];
    const walk = (e, depth) => {
      if (lines.length >= room) return;
      lines.push(" ".repeat(depth) + name(e));
      let last = "", same = 0;
      const rest = () => { if (same > 2) lines.push(" ".repeat(depth + 1) + `(${same - 2} more like it)`); };
      for (const c of inside(e)) {
        const like = c.localName + c.className;
        if (like !== last) { rest(); last = like; same = 0; }
        if (++same <= 2) walk(c, depth + 1);
      }
      rest();
    };
    walk(root, 0);
    return lines.length >= room ? [...lines.slice(0, room), "(cut)"] : lines;
  }
  function path(e) {
    const out = [];
    for (let n = parent(e); n && n !== document.body; n = parent(n)) out.unshift(n.localName + (n.classList[0] ? "." + n.classList[0].slice(0, 30) : "") + (n.getAttribute("role") ? `[role=${n.getAttribute("role")}]` : ""));
    return out.join(" > ");
  }
  function sketch(s, message) {
    const box = boxAt(s.input), last = all(s.reply).at(-1), asked = shownAt(message), out = [];
    const area = box && around(box);
    const show = (title, e, room) => { if (e) out.push(`${title}, in ${path(e) || "body"}:`, ...tree(e, room).map((l) => "  " + l)); else out.push(`${title}: none`); };
    out.push(`${all(s.reply).length} replies, ${document.querySelectorAll("iframe").length} frames, window ${innerWidth} x ${innerHeight}`);
    show("Message box", area, 60);
    show("Last message", asked, 12);
    show("Last reply", last, 90);
    // What comes between the last thing said and the message box, such as a button to go on.
    let room = 5;
    for (let n = last ?? asked; n && n !== document.body && !(area && n.contains(area)); n = parent(n))
      for (let e = n.nextElementSibling; e && room > 0; e = e.nextElementSibling)
        if (e !== layer && visible(e) && !(area && e.contains(area))) { show("After it", e, 25); room--; }
    // Texts elsewhere, such as code in a panel next to the chat.
    const known = [area, asked, last].filter(Boolean);
    const others = [...document.querySelectorAll(`pre, textarea, iframe, ${EDITABLE}, [role=dialog], [role=alert], [class*=editor]`)]
      .filter((e) => visible(e) && !known.some((k) => k.contains(e) || e.contains(k)));
    for (const e of others.filter((e) => !others.some((o) => o !== e && o.contains(e))).slice(-6)) show("Elsewhere", e, 12);
    return out.join("\n");
  }

  // --- outlines ----------------------------------------------------------------------
  let layer = null, wanted = {}, hover = null;
  function outline(e, text, color, dash) {
    const r = e.getBoundingClientRect(), d = document.createElement("div"), t = document.createElement("div");
    d.style.cssText = `position:fixed;left:${r.left - 4}px;top:${r.top - 4}px;width:${r.width + 4}px;height:${r.height + 4}px;border:2px ${dash ? "dashed" : "solid"} ${color};border-radius:7px;`;
    t.style.cssText = `position:absolute;left:-2px;top:${r.top < 28 ? 2 : -24}px;background:${color};color:#fff;font:600 12px sans-serif;padding:3px 8px;border-radius:5px;white-space:nowrap;`;
    t.textContent = text;
    d.append(t);
    layer.shadowRoot.append(d);
  }
  function draw() {
    if (!layer?.isConnected) {
      layer = document.createElement("div");
      layer.style.cssText = "all:initial;position:fixed;inset:0;pointer-events:none;z-index:2147483647;";
      layer.attachShadow({mode: "open"});
      document.documentElement.append(layer);
    }
    layer.shadowRoot.replaceChildren();
    for (const [text, selector] of Object.entries(wanted)) {
      const e = all(selector).filter(visible).at(-1);
      if (e) outline(e, text, "#1f7f4c");
    }
    if (hover) outline(hover, "Click to choose", "#b85c00", true);
  }
  let timer = 0;
  function marks(next) {
    wanted = next;
    const on = Object.keys(wanted).length > 0 || picking;
    if (on && !timer) timer = setInterval(draw, 250);
    if (!on && timer) { clearInterval(timer); timer = 0; layer?.remove(); layer = null; }
    return true;
  }

  // --- picking -----------------------------------------------------------------------
  let picking = null, result = null, reply = null;
  const EVENTS = ["pointerdown", "mousedown", "pointerup", "mouseup", "click"];
  const target = (ev) => {
    const e = ev.composedPath().find((n) => n.nodeType === 1);
    if (picking === "input") {
      // A click next to the text, or on a hint that lies over it, means the field in that panel.
      const known = e.closest(FIELD);
      for (let n = e, i = 0; !known && n && n !== document.body && i < 5; n = parent(n), i++) if (fieldIn(n)) return fieldIn(n);
      return known || e;
    }
    if (picking === "send") return e.closest("button, [role=button], input[type=submit]") || e;
    return e;
  };
  const over = (ev) => { hover = target(ev); draw(); };
  const swallow = (ev) => {
    ev.preventDefault();
    ev.stopImmediatePropagation();
    if (ev.type !== "click") return;
    const e = target(ev), kind = picking;
    pickStop();
    if (kind === "reply") { reply = e; result = "clicked"; }
    else if (kind === "user") result = reply ? replies(reply, e) : "";
    else result = control(e);
  };
  const key = (ev) => { if (ev.key === "Escape") { ev.preventDefault(); pickStop(); result = "cancelled"; } };
  function pickStop() {
    picking = hover = null;
    EVENTS.forEach((n) => window.removeEventListener(n, swallow, true));
    window.removeEventListener("pointerover", over, true);
    window.removeEventListener("keydown", key, true);
    marks(wanted);
    if (layer) draw();
    return true;
  }
  function pickStart(kind) {
    pickStop();
    result = null;
    picking = kind;
    EVENTS.forEach((n) => window.addEventListener(n, swallow, true));
    window.addEventListener("pointerover", over, true);
    window.addEventListener("keydown", key, true);
    marks(wanted);
    return true;
  }
  const pickResult = () => { const r = result; result = null; return r; };

  return {detect, state, learn, answered, ignoreSigns, unroll, read, pressMore, settle, later, select, fill, typed, send, marks, pickStart, pickStop, pickResult, sketch};
})();
