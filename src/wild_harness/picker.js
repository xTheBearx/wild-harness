// Lets the user click parts of a chat page, and turns the clicks into CSS selectors.
(() => {
  const ATTRS = ["data-testid", "data-test-id", "name", "id", "aria-label", "placeholder", "title", "role", "type"];
  const quote = (v) => '"' + v.replace(/["\\]/g, "\\$&") + '"';
  // Values with long digit runs or colons are usually generated and change on every visit.
  const steady = (v) => v && v.length < 80 && !/\d{3}|[:\n]/.test(v);
  const parent = (e) => e.parentElement || (e.getRootNode().host ?? null);
  const classes = (e) => [...e.classList].filter(steady).map((c) => "." + CSS.escape(c));
  const names = (e) => e.getAttributeNames().filter((a) => a.startsWith("data-") && a !== "data-testid" && a !== "data-test-id");

  function click() {
    return new Promise((resolve) => {
      const events = ["pointerdown", "mousedown", "pointerup", "mouseup", "click"];
      let marked = null, old = "";
      const unmark = () => { if (marked) marked.style.outline = old; marked = null; };
      const hover = (ev) => {
        unmark();
        marked = ev.composedPath()[0];
        if (!marked.style) { marked = null; return; }
        old = marked.style.outline;
        marked.style.outline = "3px solid #e8590c";
      };
      const stop = () => {
        unmark();
        events.forEach((n) => window.removeEventListener(n, swallow, true));
        window.removeEventListener("pointerover", hover, true);
      };
      const swallow = (ev) => {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        if (ev.type === "click") { stop(); resolve(ev.composedPath()[0]); }
      };
      window.__whStop?.();
      window.__whStop = stop;
      events.forEach((n) => window.addEventListener(n, swallow, true));
      window.addEventListener("pointerover", hover, true);
    });
  }

  // A selector for one control: the first steady attribute that is unique on the page.
  function control(e, wanted) {
    e = e.closest(wanted) || e;
    const root = e.getRootNode(), tag = e.localName;
    const unique = (s) => root.querySelectorAll(s).length === 1;
    const options = ATTRS.filter((a) => steady(e.getAttribute(a))).map((a) => `${tag}[${a}=${quote(e.getAttribute(a))}]`);
    options.push(tag, ...classes(e).map((c) => tag + c), tag + classes(e).join(""));
    const found = options.find(unique);
    if (found) return found;
    const path = [];
    for (let n = e; n && n.localName !== "body"; n = n.parentElement)
      path.unshift(`${n.localName}:nth-child(${[...n.parentNode.children].indexOf(n) + 1})`);
    return path.join(" > ");
  }

  // A selector matching every AI reply and no user message. It must match at least two
  // elements, the last of them being the latest reply.
  function replies(reply, user) {
    const root = reply.getRootNode();
    const chain = [];
    for (let n = reply; n && n.nodeType === 1 && !n.contains(user); n = parent(n)) chain.unshift(n);
    for (const e of chain) {
      const tag = e.localName;
      const options = [];
      for (const a of [...ATTRS, ...names(e)])
        if (steady(e.getAttribute(a))) options.push(`${tag}[${a}=${quote(e.getAttribute(a))}]`);
      for (const a of names(e)) options.push(`${tag}[${a}]`);
      options.push(...classes(e).map((c) => tag + c), tag + classes(e).join(""));
      for (const s of options) {
        const all = [...root.querySelectorAll(s)];
        if (all.length >= 2 && all.at(-1) === e
            && !all.some((m) => m.contains(user) || user.contains(m))
            && !all.some((m) => m.parentElement?.closest(s))) return s;
      }
    }
    return "";
  }

  window.__wh = {
    input: async () => control(await click(), "textarea, input, [contenteditable]:not([contenteditable=false])"),
    send: async () => control(await click(), "button, [role=button], input[type=submit]"),
    reply: async () => { window.__whReply = await click(); return "ok"; },
    user: async () => (window.__whReply ? replies(window.__whReply, await click()) : ""),
  };
})();
