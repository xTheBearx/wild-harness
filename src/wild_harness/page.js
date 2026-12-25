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
      blocked: all(s.blocked).some(visible),
      count: found.length,
      text: last ? last.innerText : "",
    };
  }

  // Finds the reply to a message that was just sent, on a page whose replies are not known
  // yet: the longest text that follows the message inside the conversation.
  // Pages may format the message (Markdown), so only the letters and digits of its start count.
  const squash = (t) => (t ?? "").replace(/[^\p{L}\p{N}]+/gu, "");
  function learn(s, message) {
    const box = first(s.input), sent = squash(message);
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
    if (!parts) return {sent: false, selector: "", text: ""};
    let user = document.body;
    for (let next = user; next; next = [...user.children].findLast((e) => has(e, parts))) user = next;
    const wordy = (e) => {
      const buttons = [...e.querySelectorAll("button, [role=button]")].map((b) => squash(b.innerText)).join("");
      return visible(e) && !e.matches("button, [role=button]") && squash(e.innerText).length > buttons.length;
    };
    let reply = null;
    for (let n = user; !reply && n.parentElement && !(box && n.parentElement.contains(box) && n.contains(box)); n = n.parentElement) {
      for (let e = n.nextElementSibling; e; e = e.nextElementSibling)
        if (!(box && e.contains(box)) && wordy(e) && (!reply || e.innerText.length > reply.innerText.length)) reply = e;
      if (box && n.parentElement.contains(box)) break; // beyond here is the page around the chat
    }
    if (!reply) return {sent: true, selector: "", text: ""};
    const text = reply.innerText;
    for (let next = reply; next; next = [...reply.children].find((c) => squash(c.innerText) === squash(text) && !c.matches("p, pre, ul, ol, table, h1, h2, h3, h4")))
      reply = next;
    return {sent: true, selector: replies(reply, user), text};
  }

  // The reply without the page's own small print: button rows, code headers, token counts.
  function said(reply) {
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
    const full = reply.innerText;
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

  // The host is checked in the same step as the typing, so a page that has just moved on
  // to another site can never receive the message.
  const allowed = (hosts) => hosts.includes(location.hostname);

  function fill(s, text, hosts) {
    const box = allowed(hosts) && first(s.input);
    if (!box) return false;
    noteIdle(box);
    typedOnce = true;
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

  return {detect, state, learn, read, fill, typed, send, marks, pickStart, pickStop, pickResult};
})();
