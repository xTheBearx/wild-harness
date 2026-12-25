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

  // Some pages leave parts that are scrolled out of view undrawn, and the browser then gives
  // no text for them. This has them drawn, and returns the text.
  function textOf(e) {
    for (let n = e; n; n = parent(n)) unhide(n);
    e.querySelectorAll("*").forEach(unhide);
    return e.innerText ?? "";
  }
  function unhide(e) {
    if (getComputedStyle(e).contentVisibility === "auto") e.style.setProperty("content-visibility", "visible", "important");
  }

  // --- selectors ---------------------------------------------------------------------
  const quote = (v) => '"' + v.replace(/["\\]/g, "\\$&") + '"';
  // Values with long digit runs or colons are usually generated and change on every visit.
  const steady = (v) => v && v.length < 80 && !/\d{3}|[:\n]/.test(v);
  const classes = (e) => [...e.classList].filter(steady).map((c) => "." + CSS.escape(c));
  const parent = (e) => e.parentElement || (e.getRootNode().host ?? null);
  const NAMES = ["data-testid", "data-test-id", "name", "id", "aria-label", "placeholder", "title", "role", "type"];

  function control(e) {
    const root = e.getRootNode(), tag = e.localName;
    const options = NAMES.filter((a) => steady(e.getAttribute(a))).map((a) => `${tag}[${a}=${quote(e.getAttribute(a))}]`);
    options.push(tag, ...classes(e).map((c) => tag + c), tag + classes(e).join(""));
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
  function near(box) { // the buttons around the message box
    let area = box.closest("form") ?? box;
    if (area === box)
      for (let next = parent(box); next && next !== document.body; next = parent(next)) {
        if (next.getBoundingClientRect().height > Math.max(300, innerHeight / 2)) break; // the page, not the box's frame
        area = next;
      }
    return [...area.querySelectorAll("button, [role=button]")].filter((b) => visible(b) && enabled(b));
  }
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
      .filter((e) => visible(e) && enabled(e) && !/search|filter/.test(hint(e)) && !e.parentElement?.closest(EDITABLE));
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
    const found = all(s.reply), last = found.at(-1);
    return {
      host: location.hostname,
      input: Boolean(first(s.input)),
      send: all(s.send).some(visible),
      sendable: s.send ? all(s.send).some((e) => visible(e) && enabled(e)) : true,
      busy: s.busy ? all(s.busy).some((e) => visible(e) && enabled(e)) : writing(first(s.input)),
      writing: signs().length > 0,
      blocked: all(s.blocked).some(visible),
      count: found.length,
      text: last ? said(last) : "",
    };
  }

  // Finds the reply to a message that was just sent, on a page whose replies are not known
  // yet: the longest text that follows the message inside the conversation.
  // Pages may format the message (Markdown), so only the letters and digits of its start count.
  const squash = (t) => (t ?? "").replace(/[^\p{L}\p{N}]+/gu, "");

  // Complete tool calls on the page that are not part of the message just sent (its
  // instructions hold an example).
  function toolCalls(sent, box) {
    const found = new Map();
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, (n) => (n.data.includes("@@") ? 1 : 3));
    while (walker.nextNode()) {
      let at = walker.currentNode.parentElement;
      if (at.closest("script, style, textarea") || layer?.contains(at) || box?.contains(at)) continue;
      at = at.closest("pre") ?? at;
      const WHOLE = /^[ \t]*@@tool[ \t\u00a0]+\S+[^]*?^[ \t]*@@end\s*$/m;
      for (let i = 0; i < 4 && !WHOLE.test(at.innerText) && at.parentElement && at.parentElement !== document.body && !(box && at.parentElement.contains(box)); i++) at = at.parentElement;
      const call = at.innerText.match(WHOLE);
      if (call && !sent.includes(squash(call[0]))) found.set(at, {at, text: at.innerText});
    }
    return [...found.values()].filter((c) => ![...found.keys()].some((e) => e !== c.at && c.at.contains(e)));
  }
  let before = null; // the calls already on the page when the last message was typed

  function learn(s, message) {
    const box = first(s.input), sent = squash(message);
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
    let full = drawn;
    for (const h of reply.querySelectorAll('h1, h2, h3, h4, h5, h6, [id^="heading-"]')) {
      const line = (h.innerText ?? "").trim(), size = h.getBoundingClientRect();
      const label = h.id.startsWith("heading-") || (size.width <= 1 && size.height <= 1);
      if (label && line && full.trimStart().startsWith(line)) full = full.trimStart().slice(line.length);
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
    return text.trim() ? text : full;
  }

  function read(s) {
    const last = all(s.reply).at(-1);
    if (!last) return {text: "", blocks: []};
    const blocks = [...last.querySelectorAll("pre")].filter((p) => !p.parentElement.closest("pre"));
    return {text: said(last), blocks: blocks.map((p) => p.innerText)};
  }

  // After a turn the user may get another answer on the page: a second opinion from another AI,
  // or a new try. It counts only while the conversation is the same one, and only if it is new.
  let rest = null;
  function settle(s, message) {
    textOf(document.body);
    const last = all(s.reply).at(-1), anchor = shownAt(message) ?? last;
    before = new Set(toolCalls("", first(s.input)).map((c) => squash(c.text)));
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
    let found = fresh ? read(s) : {text: "", blocks: []};
    if (calls.length && !found.text.includes("@@tool")) found = {text: calls.map((c) => c.trim()).join("\n"), blocks: calls};
    Object.assign(rest, {size, found});
    return found;
  }

  // The host is checked in the same step as the typing, so a page that has just moved on
  // to another site can never receive the message.
  const allowed = (hosts) => hosts.includes(location.hostname);

  function fill(s, text, hosts) {
    const box = allowed(hosts) && first(s.input);
    if (!box) return false;
    rest = null;
    noteIdle(box);
    usual = new WeakSet(signs().map(({e}) => e));
    typedOnce = true;
    textOf(document.body);
    before = new Set(toolCalls("", box).map((c) => squash(c.text)));
    box.focus();
    if ("value" in box) {
      const proto = box.localName === "textarea" ? HTMLTextAreaElement : HTMLInputElement;
      Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(box, text);
      box.dispatchEvent(new InputEvent("input", {bubbles: true, inputType: "insertText"}));
      box.dispatchEvent(new Event("change", {bubbles: true}));
    } else {
      getSelection().selectAllChildren(box);
      document.execCommand("insertText", false, text);
      if (!box.innerText.trim()) {
        const data = new DataTransfer();
        data.setData("text/plain", text);
        box.dispatchEvent(new ClipboardEvent("paste", {bubbles: true, cancelable: true, clipboardData: data}));
      }
    }
    return true;
  }

  const typed = (s) => { const box = first(s.input); return box ? ("value" in box ? box.value : box.innerText) : ""; };

  function send(s, hosts) {
    if (!allowed(hosts)) return false;
    if (s.send) {
      const button = all(s.send).find((e) => visible(e) && enabled(e));
      button?.click();
      return Boolean(button);
    }
    const box = first(s.input), key = {key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true};
    if (!box) return false;
    if (box.dispatchEvent(new KeyboardEvent("keydown", key))) box.closest("form")?.requestSubmit();
    box.dispatchEvent(new KeyboardEvent("keyup", key));
    return true;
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
    if (picking === "input") return e.closest(`textarea, input, ${EDITABLE}`) || e;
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

  return {detect, state, learn, answered, ignoreSigns, read, settle, later, fill, typed, send, marks, pickStart, pickStop, pickResult};
})();
