// What runs in a page: it says what is there as text, and presses, fills and reads for the background script.
// It lives in the add-on's own world: the page can't see it or call it.
(() => {
  const VERSION = 1;
  if (window.__operaMcp && window.__operaMcp.version === VERSION) return;

  const things = new Map();          // number -> WeakRef of an element
  const numbers = new WeakMap();     // element -> its number, the same for as long as it lives
  const doc = Math.random().toString(36).slice(2);      // this page, and no other: a number from the one before it means nothing here
  let next = 1;
  const number = el => {
    let n = numbers.get(el);
    if (!n) { n = next++; numbers.set(el, n); things.set(n, new WeakRef(el)); }
    return n;
  };
  const find = n => { const el = things.get(n)?.deref(); return el && el.isConnected ? el : null; };

  const tidy = s => (s || "").replace(/[\uE000-\uF8FF\uFFFC\u200B-\u200F\u2060\uFEFF]/g, " ").replace(/\s+/g, " ").trim();
  const seen = el => el.checkVisibility ? el.checkVisibility({visibilityProperty: true, contentVisibilityAuto: false}) : !!el.getClientRects().length;
  const kids = el => el.shadowRoot ? el.shadowRoot.childNodes : el.localName === "slot" && el.assignedNodes().length ? el.assignedNodes() : el.childNodes;
  const up = el => el.assignedSlot || el.parentElement || (el.getRootNode() instanceof ShadowRoot ? el.getRootNode().host : null);
  const inside = (el, box) => { for (let x = el; x; x = up(x)) if (x === box) return true; return false; };

  const INPUTS = {button: "button", submit: "button", reset: "button", image: "button", checkbox: "checkbox", radio: "radio", range: "slider",
    number: "spinbutton", search: "searchbox", file: "button", color: "button"};
  const TAGS = {button: "button", summary: "DisclosureTriangle", select: "combobox", textarea: "textbox", h1: "heading", h2: "heading", h3: "heading",
    h4: "heading", h5: "heading", h6: "heading", dialog: "dialog", img: "image", video: "video", audio: "audio", option: "option"};
  const PRESSED = new Set(["link", "button", "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "option", "checkbox", "radio", "switch", "combobox",
    "textbox", "searchbox", "treeitem", "DisclosureTriangle", "slider", "spinbutton"]);
  const TYPED = new Set(["textbox", "searchbox", "spinbutton"]);
  const SAID = new Set(["dialog", "alertdialog", "alert", "status", "heading", "image", "video", "audio"]);
  const SECRET = /\bpass(?:word|code|phrase|wd)?\b|password|\bpwd\b|\bpin\b|\bcc (?:number|num|no|csc|exp)\b|\bcard ?(?:number|num|no|nr|cvc|cvv)\b|\b(?:cvv|cvc|csc)2?\b|security code|one time (?:code|password)|\botp\b|\b2fa\b|\b(?:verification|authentication|login|sign in|access|backup) code\b|\b\d.digit code\b|\brecovery (?:phrase|code|key)\b|\bseed phrase\b|\bprivate key\b|\bapi key\b|\bsecret\b|\bssn\b|social security|\biban\b|(?:account|routing) number/i;
  const apart = s => s.replace(/([a-z\d])([A-Z])/g, "$1 $2").replace(/[_\-.:[\]]+/g, " ");      // cardNumber, card_number

  // a box that ever was a password box stays one: "show password" turns it into a plain one
  const secrets = new WeakSet();
  const NOTED = "autocomplete name id aria-label placeholder title data-testid".split(" ");
  function secret(el) {
    if (el.localName !== "input" && el.localName !== "textarea") return false;
    if (secrets.has(el)) return true;
    const by = (el.getAttribute("aria-labelledby") || "").split(/\s+/).map(id => id && document.getElementById(id)?.textContent || "").join(" ");
    const is = el.type === "password" || el.type !== "search" && SECRET.test(apart(NOTED.map(k => el.getAttribute(k) || "").join(" ") + " " + [...el.labels || []].map(l => l.textContent).join(" ") + " " + by).replace(/\s+/g, " "));
    if (is && el.type === "password") secrets.add(el);
    return is;
  }
  for (const el of document.querySelectorAll("input[type=password]")) secrets.add(el);
  new MutationObserver(all => { for (const m of all) if (m.oldValue === "password") secrets.add(m.target); })
    .observe(document, {subtree: true, attributes: true, attributeFilter: ["type"], attributeOldValue: true});

  function role(el) {
    const said = (el.getAttribute("role") || "").trim().split(/\s+/)[0];
    const tag = el.localName;
    if (tag === "input") {
      if (el.type === "hidden") return "";
      if (said === "switch" || said === "combobox" || said === "searchbox") return said;
      return INPUTS[el.type] || (el.list ? "combobox" : "textbox");
    }
    if (said === "img") return "image";
    if (said === "none" || said === "presentation") return tag === "a" && el.href ? "link" : "";
    if (said && (PRESSED.has(said) || SAID.has(said))) return said;
    if (tag === "a" || tag === "area") return el.hasAttribute("href") ? "link" : "";
    if (el.isContentEditable && !(up(el) && up(el).isContentEditable)) return "textbox";
    if (tag === "dialog") return el.open ? "dialog" : "";
    return TAGS[tag] || "";
  }

  function words(el, most = 220) {
    let t = tidy(el.innerText === undefined ? el.textContent : el.innerText);
    if (!t) {
      for (const x of el.querySelectorAll("img[alt], [aria-label], svg title, [title]")) {
        t = tidy(x.getAttribute("alt") || x.getAttribute("aria-label") || x.getAttribute("title") || x.textContent);
        if (t) break;
      }
    }
    else if (el.querySelectorAll && (el.localName !== "a" || el.firstElementChild || getComputedStyle(el).display !== "inline")) {      // not every link in a text: a long page has thousands
                      // what a person reads in it that isn't in its text: "– Pay $49" put there by the style, a picture's words
      const parts = [el, ...el.querySelectorAll("*")].slice(0, 8);
      for (const x of parts) {
        for (const side of ["::before", "::after"]) { const c = getComputedStyle(x, side).content, w = /^"(.*)"$/.test(c) ? tidy(c.slice(1, -1)) : ""; if (/[\p{L}\p{N}]/u.test(w) && !t.includes(w)) t = side === "::before" ? `${w} ${t}` : `${t} ${w}`; }
        if (x.localName === "img" && tidy(x.alt) && !t.includes(tidy(x.alt))) t += " " + tidy(x.alt);
      }
    }
    return t.length > most ? `${t.slice(0, most - 90)} … ${t.slice(-86)}` : t;      // the price at the end of a long one too
  }

  // a label's own words, without those of the list or box inside it
  function labelWords(l) {
    let t = "";
    const walk = document.createTreeWalker(l, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) { const at = walk.currentNode.parentElement; if (!at.closest("select, textarea, button, script, style") && seen(at)) t += " " + walk.currentNode.data; }
    return t;
  }

  function name(el, r) {
    const by = el.getAttribute("aria-labelledby");
    if (by) {
      const root = el.getRootNode();
      const t = tidy(by.split(/\s+/).map(id => root.getElementById ? root.getElementById(id)?.textContent : "").join(" "));
      if (t) return t.slice(0, 300);
    }
    const own = tidy(el.getAttribute("aria-label"));
    if (own) return own.slice(0, 300);
    if (el.localName === "input" && r === "button") return tidy(el.value || el.alt || el.title || (el.type === "file" ? "Choose file" : el.type));
    if (el.labels && el.labels.length) {
      const t = tidy([...el.labels].map(l => labelWords(l)).join(" "));
      if (t) return t.slice(0, 200);
    }
    if (el.localName === "img") return tidy(el.alt || el.title);
    if (el.localName === "video" || el.localName === "audio") return tidy(el.title || document.title).slice(0, 120);
    if (TYPED.has(r) || r === "combobox" || r === "slider") {
      const t = tidy(el.placeholder || el.getAttribute("data-placeholder") || el.getAttribute("aria-placeholder") || el.title);
      if (t || !(r === "combobox" && el.localName !== "input" && el.localName !== "select")) return t;
    }
    if (r === "dialog" || r === "alertdialog") return tidy(el.querySelector("h1,h2,h3,[role=heading]")?.innerText || el.title).slice(0, 200);
    return words(el) || tidy(el.title);
  }

  // a button nobody named: what its page's code calls it
  const ICONS = new Set(("close dismiss menu hamburger search filter sort settings gear more options next prev previous back forward play pause mute expand collapse toggle " +
    "dropdown help info share like heart star fav favorite bookmark cart bag basket user account profile login logout notifications bell download upload edit copy send " +
    "submit trash delete remove add plus minus zoom refresh reload home chat comment reply buy pay checkout order").split(" "));
  function hint(el) {
    const from = [el, ...el.querySelectorAll("svg, use, i, span")].slice(0, 6)
      .map(x => [x.id, x.getAttribute("class"), x.getAttribute("data-testid"), x.getAttribute("data-icon"), x.getAttribute("href"), x.getAttribute("name")].join(" ")).join(" ");
    const got = [];
    for (const w of from.replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase().split(/[^a-z]+/)) if (ICONS.has(w) && !got.includes(w)) got.push(w);
    return got.slice(0, 3).join(" ");
  }

  function value(el, r) {
    if (secret(el)) return el.value ? "(filled, hidden)" : "";
    if (r === "checkbox" || r === "radio" || r === "switch" || r === "button") return "";
    if (el.localName === "select") return tidy([...el.selectedOptions].map(o => o.label).join(", "));
    if (r === "slider" || r === "spinbutton") return String(el.value ?? el.getAttribute("aria-valuetext") ?? el.getAttribute("aria-valuenow") ?? "");
    if (el.localName === "input" || el.localName === "textarea") return tidy(el.value).slice(0, 400);
    if (el.isContentEditable) return tidy(el.innerText).slice(0, 400);
    return "";
  }

  function states(el, r) {
    const s = {};
    const on = k => el.getAttribute("aria-" + k);
    if (el.disabled || on("disabled") === "true") s.disabled = true;
    if (r === "checkbox" || r === "radio" || r === "switch" || r === "menuitemcheckbox" || r === "menuitemradio") s.checked = el.localName === "input" ? el.checked : on("checked") === "true";
    if (on("expanded")) s.expanded = on("expanded") === "true";
    if (r === "DisclosureTriangle") s.expanded = !!el.parentElement?.open;
    if (on("selected") === "true" || on("current") && on("current") !== "false") s.selected = true;
    if (on("pressed") === "true") s.pressed = true;
    if (r === "option" && el.selected) s.selected = true;
    let at = document.activeElement;
    while (at && at.shadowRoot && at.shadowRoot.activeElement) at = at.shadowRoot.activeElement;
    if (at === el) s.focused = true;
    if (el.localName === "video" || el.localName === "audio") {
      s.state = el.paused ? "paused" : "playing";
      s.at = Math.round(el.currentTime);
      s.length = isFinite(el.duration) ? Math.round(el.duration) : 0;
      if (el.muted) s.muted = true;
    }
    return s;
  }

  const SKIP = new Set(["script", "style", "noscript", "template", "head", "meta", "link", "br", "wbr", "source", "track", "path", "g", "defs"]);
  const BLOCK = /^(?:block|flex|grid|table|list-item|flow-root|table-row|table-cell)/;

  // whether this frame can be seen at all, when it is one inside a page
  let seenHere = window === top ? true : undefined;
  if (window !== top) new IntersectionObserver(all => { seenHere = all[all.length - 1].isIntersecting; }).observe(document.documentElement);

  // a row where the hand shows everywhere, with its own − + ✕ in it: those are the buttons, and the row is none
  const SIGN = /^[\u2212\u2013+\u2715\u2716\u00d7\u2039\u203ax-]$/i;
  const holds = node => !!node.querySelector("a[href], button, input, select, textarea, [role]")
    || [...node.querySelectorAll("*")].slice(0, 60).some(k => k.hasAttribute("onclick") ? !!words(k, 80) : !k.children.length && k.parentElement !== node.parentElement && SIGN.test(tidy(k.textContent)));

  // every thing on the page worth naming, in order: [{n, d, r, name, v, s, view, url, hint}], and its plain words as {t, d, view}
  function snapshot(most = 4000) {
    const out = [], tall = innerHeight, wide = innerWidth, until = performance.now() + 1500;
    let line = "", lineDepth = 0, lineSeen = false, lineIn = null, cut = false;
    const allHand = !!document.body && getComputedStyle(document.body).cursor === "pointer";       // then the hand says nothing
    const flush = () => {
      const t = tidy(line), el = lineIn;
      line = ""; lineIn = null;
      if (!t) return;
      if (el && /\w/.test(t) && t.length < 200 && tidy(el.textContent) === t && name(el, "button") === t) {       // words under the hand, in a row with buttons of its own: a mail's subject
        const b = el.getBoundingClientRect(), it = {n: number(el), d: lineDepth, r: "button", name: t, view: lineSeen, soft: true};
        if (it.view) it.b = [b.left, b.top, b.width, b.height].map(Math.round);
        out.push(it);
      } else out.push({t: t.slice(0, 600), d: lineDepth, view: lineSeen});
    };
    const onScreen = b => b.width > 0 && b.height > 0 && b.bottom > 0 && b.right > 0 && b.top < tall && b.left < wide;
    const walk = (node, d, taken, hand) => {
      if (node.nodeType === 3) {
        if (taken || !node.data.trim()) { if (!taken && line) line += " "; return; }
        if (!line) {
          lineDepth = d; lineIn = hand && !taken ? node.parentElement : null;
          const r = document.createRange(); r.selectNodeContents(node); lineSeen = onScreen(r.getBoundingClientRect());
        }
        line += node.data;
        return;
      }
      if (node.nodeType !== 1 && node.nodeType !== 11) return;
      if (node.nodeType === 1) {
        const tag = node.localName;
        if (SKIP.has(tag)) return;
        if (out.length >= most || performance.now() > until) { cut = true; return; }
        if (node.getAttribute("aria-hidden") === "true" && !node.contains(document.activeElement)) return;
        const style = getComputedStyle(node);
        if (style.display === "none" || style.visibility === "hidden" && !node.children.length) return;
        let r = style.visibility === "hidden" ? "" : role(node);
        const box = r || !taken ? node.getBoundingClientRect() : null;
        const hands = !allHand && style.cursor === "pointer";
        // nothing says it is a button, but it is where the hand appears
        let soft = false;
        if (!r && !taken && (tag === "td" || tag === "th") && hands && words(node, 80)) { r = tag === "th" ? "columnheader" : "cell"; soft = true; }
        if (!r && !taken && hands && (!hand || node.hasAttribute("onclick") || SIGN.test(tidy(node.textContent))) && box.width > 8 && box.height > 8 && !holds(node)) { r = words(node, 80) || hint(node) ? "button" : ""; soft = !!r; }
        const block = BLOCK.test(style.display);
        if (block) flush();
        if (tag === "label" && node.control && role(node.control)) taken = true;      // its box is called this: not said twice
        if (r) {
          const press = PRESSED.has(r) || soft;
          if (press && !(box.width > 0 && box.height > 0) && node.localName !== "option" && !node.labels?.length && !node.children.length) return;
          const called = name(node, r);
          if (r === "image" && (!called || taken)) return;
          flush();
          const over = press && taken && [...out].reverse().find(x => x.n && x.d < d);
          if (over && PRESSED.has(over.r) && (over.name === called || !called)) { for (const k of kids(node)) walk(k, d, true, true); return; }      // one thing in two boxes
          const it = {n: number(node), d, r, name: called, view: onScreen(box)};
          if (soft) it.soft = true;
          if (it.view && press) it.b = [box.left, box.top, box.width, box.height].map(Math.round);
          const s = states(node, r); if (Object.keys(s).length) it.s = s;
          const v = value(node, r); if (v || TYPED.has(r)) it.v = v;
          if (r === "link") it.url = String(node.href).slice(0, 1000);
          if (secret(node)) it.secret = true;
          if (press && !called) { const h = hint(node); if (h) it.hint = h; }
          if (r === "heading") it.level = +(node.getAttribute("aria-level") || node.localName[1] || 2);
          if ((r === "dialog" || r === "alertdialog") && (node.getAttribute("aria-modal") === "true" || node.matches(":modal"))) it.modal = true;
          out.push(it);
          if (node.localName === "select") { for (const o of [...node.options].slice(0, 80)) out.push({n: number(o), d: d + 1, r: "option", name: tidy(o.label), view: it.view, s: o.selected ? {selected: true} : undefined}); return; }
          if (r === "video" || r === "audio" || TYPED.has(r)) return;
          for (const k of kids(node)) walk(k, d + 1, press || r === "heading" || taken, hands || hand);
          flush();
          return;
        }
        for (const k of kids(node)) walk(k, d, taken, hands || hand);
        if (block) flush();
        return;
      }
      for (const k of node.childNodes) walk(k, d, taken, hand);
    };
    if (document.body) walk(document.body, 1, false, false);
    flush();
    if (seenHere === false) for (const x of out) x.view = false;
    const unseen = [...document.querySelectorAll("iframe")].filter(f => !seen(f) || +getComputedStyle(f).opacity < 0.1).map(f => f.src).filter(Boolean);
    return {title: document.title, url: location.href, doc, unseen, things: out, cut, y: Math.round(scrollY), page: Math.round(document.documentElement.scrollHeight), tall, wide,
      ready: document.readyState, full: !!document.fullscreenElement, sel: document.activeElement && secret(document.activeElement) ? "" : tidy(String(getSelection())).slice(0, 500)};
  }

  // the page's words as [kind, text]: h heading, p paragraph, l list item or row, x other
  function read(most = 1500) {
    const main = document.querySelector("article, main, [role=main]");
    const root = main && tidy(main.innerText).length > 400 ? main : document.body;
    const out = [];
    let line = "", kind = "x";
    const flush = () => { const t = tidy(line); if (t && out.length < most && (!out.length || out[out.length - 1][1] !== t)) out.push([kind, t.slice(0, 1500)]); line = ""; };
    const walk = (node, k) => {
      if (out.length >= most) return;
      if (node.nodeType === 3) { if (!line) kind = k; line += node.data; return; }
      if (node.nodeType !== 1) return;
      const tag = node.localName;
      if (SKIP.has(tag)) { if (tag === "br") line += " "; return; }
      if (/^(?:nav|footer|aside)$/.test(tag) && root !== node) return;
      const style = getComputedStyle(node);
      if (style.display === "none" || style.visibility === "hidden" && !node.children.length || node.getAttribute("aria-hidden") === "true") return;
      if (tag === "input" || tag === "textarea" || tag === "select") { const v = value(node, role(node)); if (v) line += ` ${name(node, role(node))}: ${v} `; return; }
      if (tag === "img" && node.alt && node.width > 60) { line += ` ${node.alt} `; return; }
      const block = BLOCK.test(style.display) && !/table-cell/.test(style.display);
      const mine = /^h[1-6]$/.test(tag) || node.getAttribute("role") === "heading" ? "h" : tag === "p" ? "p" : /^(?:li|tr|dt|dd)$/.test(tag) ? "l" : k;
      if (block) flush();
      for (const c of kids(node)) walk(c, mine);
      if (/table-cell/.test(style.display)) line += " | ";
      if (block) flush();
    };
    if (root) walk(root, "x");
    flush();
    return out;
  }

  function describe(el) {
    for (let x = el; x; x = up(x)) { const r = role(x); if (r && r !== "image") return `${r} "${name(x, r).slice(0, 80)}"`; }
    return tidy(el.innerText).slice(0, 80) || el.localName;
  }

  function topmost(x, y) {
    let el = document.elementFromPoint(x, y);
    while (el && el.shadowRoot) { const deep = el.shadowRoot.elementFromPoint(x, y); if (!deep || deep === el) break; el = deep; }
    return el;
  }

  function place(el) {
    let b = el.getBoundingClientRect();
    if (b.top < 60 || b.bottom > innerHeight - 20 || b.left < 0 || b.right > innerWidth) {
      el.scrollIntoView({block: b.height > innerHeight * 0.8 ? "start" : "center", inline: "nearest", behavior: "instant"});
      b = el.getBoundingClientRect();
    }
    return {x: Math.min(Math.max(b.left + b.width / 2, 1), innerWidth - 1), y: Math.min(Math.max(b.top + b.height / 2, 1), innerHeight - 1), w: b.width, h: b.height};
  }

  // same: what it was called when it was listed. Something else there now is not pressed
  function check(n, same, of) {
    const el = of && of !== doc ? null : find(n);
    if (!el) return {err: "it is gone: the page changed"};
    if (same !== undefined && same !== null) {
      const now = name(el, role(el) || "button"), flat = s => s.replace(/\d+:\d\d(?::\d\d)?/g, "0:00");      // a clock runs on; "Pay $1" that says "Pay $999" is another button
      if (flat(now) !== flat(same)) return {err: `it now says "${now.slice(0, 80)}": the page changed`};
    }
    return {el};
  }

  const GESTURE = /full.?screen|theat(?:er|re) mode|picture.in.picture|miniplayer|\bcast\b/i;      // the browser only lets a real click do these

  // a browser shows its file window only for a true click
  const picksFile = el => el.matches("input[type=file]") || !!(el.closest("label")?.control?.matches("input[type=file]"));

  // a menu the page's style shows while the mouse is over it: a click from here never opens it ("Courses ▾", 2026-12-25)
  function opensUnderMouse(el) {
    if (el.matches("a[href]:not([href^='#']):not([href^='javascript'])") || el.getAttribute("aria-expanded") === "true" || el.matches("input, select, textarea")) return false;
    let left = 6000;
    const some = rules => {
      for (const rule of rules) {
        if (--left < 0) return false;
        if (rule.cssRules?.length && some(rule.cssRules)) return true;
        const sel = rule.selectorText;
        if (!sel || !sel.includes(":hover") || !/display|visibility|opacity|height|clip|transform/.test(rule.style?.cssText || "")) continue;
        for (const one of sel.split(/,(?![^(]*\))/)) {
          const m = /^(.*?):hover(.*)$/.exec(one.trim());
          if (!m || !m[1] || !/[ >+~]/.test(m[2])) continue;                // what it shows is something else than what the mouse is on
          try {
            const on = el.closest(m[1]);
            if (!on || on === document.body || on === document.documentElement) continue;
            const shown = [...(m[2].trim()[0] === "+" || m[2].trim()[0] === "~" ? on.parentElement : on).querySelectorAll(`${m[1]}${m[2].replace(/:hover/g, "")}`)];
            if (shown.some(x => !seen(x) && x.querySelector("a, button, li, [role], [onclick]"))) return true;
          } catch (e) {}
        }
      }
      return false;
    };
    for (const sheet of document.styleSheets) { try { if (some(sheet.cssRules)) return true; } catch (e) {} }     // another site's sheet can't be read
    const next = el.nextElementSibling;                // those: by its arrow, or by the shut list right beside it
    return /[\u25be\u25bc\u2304]$/.test(tidy(el.textContent)) || (el.getAttribute("aria-haspopup") || "false") !== "false" && !el.onclick && !!next && next.matches("ul, [role=menu]") && !seen(next) && el.getAttribute("aria-expanded") === null;
  }

  function press(n, {same, count = 1, button = "left", force = false, scroll: scroll_ = false, doc: of} = {}) {
    const got = check(n, same, of);
    if (got.err) return got;
    let el = got.el;
    const r = role(el), called = name(el, r);
    if (el.disabled || el.getAttribute("aria-disabled") === "true") return {err: "it is greyed out"};
    if (el.localName === "option") {
      const list = el.closest("select");
      if (list) { list.value = el.value; el.selected = true; list.dispatchEvent(new Event("input", {bubbles: true})); list.dispatchEvent(new Event("change", {bubbles: true})); return {ok: `picked "${called}"`}; }
    }
    if (r === "heading" && !scroll_) {                 // a headline that is a link: the link
      const link = [...el.querySelectorAll("a[href], button")].filter(seen);
      const round = el.closest("a[href], button");
      if (round || link.length === 1) return press(number(round || link[0]), {count, button, force});
    }
    if (r === "heading") { el.scrollIntoView({block: "start", behavior: "instant"}); scrollBy({top: -80, behavior: "instant"}); return {ok: `went to "${called}"`}; }
    if (!el.matches("a, button, input, select, textarea, summary, [onclick], label")) {      // python.org: <li role=treeitem><a>Windows</a></li>, and the li does nothing
      const inner = [...el.querySelectorAll("a[href], button, input, select, textarea, summary, [onclick]")].filter(seen);
      if (inner.length === 1 && tidy(inner[0].textContent) && tidy(inner[0].textContent) === tidy(el.textContent)) el = inner[0];
    }
    let at = place(el);
    if (GESTURE.test(called)) return {gesture: true, name: called, ...at};
    if (button === "left" && count === 1 && !force) {
      if (picksFile(el)) return {gesture: true, name: called, ...at};
      if (opensUnderMouse(el)) return {gesture: true, hover: true, name: called, ...at};
    }
    const mine = hit => !hit || inside(hit, el) || inside(el, hit) || !!el.labels && [...el.labels].some(l => inside(hit, l));
    // what lies over it: a bar that stays put while the page moves, or a pop-up
    const over = hit => { for (let x = hit; x; x = up(x)) { const s = getComputedStyle(x); if (s.position === "fixed" || s.position === "sticky" || x.localName === "dialog" || x.getAttribute("role") === "dialog") return x; } return null; };
    let hit = at.w && at.h ? topmost(at.x, at.y) : el;
    if (!mine(hit) && over(hit) && !inside(el, over(hit))) {           // a person scrolls it clear of the bar
      for (const block of ["center", "end", "start"]) {
        el.scrollIntoView({block, inline: "nearest", behavior: "instant"});
        const b = el.getBoundingClientRect();
        at = {...at, x: Math.min(Math.max(b.left + b.width / 2, 1), innerWidth - 1), y: Math.min(Math.max(b.top + b.height / 2, 1), innerHeight - 1)};
        hit = topmost(at.x, at.y);
        if (mine(hit)) break;
      }
    }
    if (!mine(hit)) {
      const lid = over(hit), b = lid && lid.getBoundingClientRect();
      if (lid && !force && (lid.matches("dialog, [role=dialog], [role=alertdialog], [aria-modal=true]") || b.width * b.height > innerWidth * innerHeight * 0.4)) return {err: `something is in front of it: ${describe(hit)}`, covered: true};
      hit = el;
    }
    let to = hit && inside(hit, el) ? hit : el;
    for (let x = to; x && x !== el; x = up(x)) if (x.matches("a[href], button, input, select, textarea, summary, [role], [onclick]") && PRESSED.has(role(x) || "button")) { to = el; break; }      // a card with a Buy button in its middle: the card was meant
    if (el.localName === "a" && button === "left" && count === 1 && el.target && !/^_(?:self|top|parent)$/.test(el.target) && /^https?:/.test(el.href)) {
      let stopped = false;                             // a click that isn't his own can't open a new tab: the background script does
      const stop = e => { stopped = e.defaultPrevented; e.preventDefault(); };
      addEventListener("click", stop, {once: true});
      to.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true, composed: true, view: window, clientX: at.x, clientY: at.y, detail: 1}));
      removeEventListener("click", stop);
      return stopped ? {ok: `pressed "${called}"`} : {ok: `pressed "${called}"`, open: el.href};
    }
    const code = {left: 0, middle: 1, right: 2}[button] || 0;
    const base = {bubbles: true, cancelable: true, composed: true, view: window, clientX: at.x, clientY: at.y, screenX: at.x + screenX, screenY: at.y + screenY, button: code};
    const mouse = (type, more) => to.dispatchEvent(new (type.startsWith("pointer") ? PointerEvent : MouseEvent)(type, {...base, pointerId: 1, pointerType: "mouse", isPrimary: true, ...more}));
    let file = false;                                  // a button of the page's own that asks for a file: only a true click may
    const asks = e => { if (e.target !== to && e.target.matches?.("input[type=file]")) { file = true; e.preventDefault(); } };
    addEventListener("click", asks, true);
    for (const t of ["pointerover", "pointerenter", "mouseover", "mouseenter", "pointermove", "mousemove"]) mouse(t, {bubbles: !t.endsWith("enter")});
    for (let i = 1; i <= count; i++) {
      mouse("pointerdown", {buttons: 1 << code, detail: i});
      const goes = mouse("mousedown", {buttons: 1 << code, detail: i});
      if (goes && i === 1) { const f = to.closest("a[href], button, input, select, textarea, [tabindex], [contenteditable]"); if (f) f.focus({preventScroll: true}); else document.activeElement?.blur?.(); }
      mouse("pointerup", {detail: i});
      mouse("mouseup", {detail: i});
      if (code === 2) mouse("contextmenu", {}); else if (code === 1) mouse("auxclick", {detail: i}); else if (to.click && i === 1 && !to.isConnected) break; else mouse("click", {detail: i});
    }
    if (count > 1) mouse("dblclick", {detail: 2});
    removeEventListener("click", asks, true);
    if (file) return {gesture: true, name: called, ...at};
    const link = to.closest("a[href]");
    return {ok: `pressed "${called || hint(el) || r}"`, role: r, to: link && /^https?:/.test(link.href) && code === 0 ? link.href : undefined};
  }

  function fill(n, text, {same, add = false, doc: of} = {}) {
    const got = check(n, same, of);
    if (got.err) return got;
    const el = got.el, r = role(el), called = name(el, r) || r;
    if (el.disabled || el.readOnly) return {err: "it can't be typed in"};
    if (!TYPED.has(r) && r !== "combobox" && r !== "slider") return {err: "it isn't something to type in: press it instead"};
    if (el.localName === "select") {
      const flat = s => tidy(s).toLowerCase(), all = [...el.options];
      const o = all.find(o => flat(o.label) === flat(text)) || all.find(o => o.value === text) || all.find(o => flat(o.label).startsWith(flat(text))) || all.find(o => flat(o.label).includes(flat(text)));
      if (!o) return {err: `"${called}" has no "${text}". It has: ${all.slice(0, 20).map(o => tidy(o.label)).join(", ")}`};
      el.value = o.value; o.selected = true;
      el.dispatchEvent(new Event("input", {bubbles: true})); el.dispatchEvent(new Event("change", {bubbles: true}));
      return {ok: `picked "${tidy(o.label)}" in "${called}"`};
    }
    place(el);
    el.focus({preventScroll: true});
    const put = v => { const own = Object.getOwnPropertyDescriptor(el.localName === "textarea" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype, "value"); own.set.call(el, v); el.dispatchEvent(new InputEvent("input", {bubbles: true, composed: true, inputType: "insertText", data: v})); };
    if (el.isContentEditable) {
      const s = getSelection(), range = document.createRange();
      range.selectNodeContents(el);
      if (add) range.collapse(false);
      s.removeAllRanges(); s.addRange(range);
      if (!document.execCommand("insertText", false, text)) return {err: "it didn't take the words"};
    } else if ("value" in el) {
      const was = el.value;
      if (r === "slider" || /^(?:date|time|month|week|datetime-local|color|range)$/.test(el.type)) { put(text); el.dispatchEvent(new Event("change", {bubbles: true})); }
      else {
        if (!add) el.select?.();
        if (!document.execCommand(text || add ? "insertText" : "delete", false, text) || (add ? el.value !== was + text : el.value !== text)) put(add ? was + text : text);
        el.dispatchEvent(new Event("change", {bubbles: true}));
      }
    } else return {err: "it isn't something to type in"};
    const now = value(el, r);
    return {ok: secret(el) ? `filled "${called}"` : `"${called}" now says "${now.slice(0, 200)}"`, value: now, exact: secret(el) || ("value" in el ? el.value : tidy(el.innerText)) === text || add};
  }

  // Enter and Escape as a page hears them. Other keys need a real keyboard.
  function key(k) {
    let el = document.activeElement || document.body;
    while (el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
    const code = {Enter: 13, Escape: 27}[k];
    const send = type => el.dispatchEvent(new KeyboardEvent(type, {key: k, code: k, keyCode: code, which: code, bubbles: true, cancelable: true, composed: true}));
    const free = send("keydown");
    if (k === "Enter" && free) {
      const goes = send("keypress");
      if (goes && el.localName === "input" && el.form) el.form.requestSubmit ? el.form.requestSubmit(el.form.querySelector("[type=submit]:not([disabled]), button:not([type]):not([disabled])") || undefined) : el.form.submit();
      else if (goes && (el.localName === "button" || el.localName === "a")) el.click();
      else if (goes && el.localName === "textarea") document.execCommand("insertText", false, "\n");
    }
    send("keyup");
    return {ok: `pressed ${k}`, on: describe(el)};
  }

  function scroll(how, amount = 0.8) {
    let box = document.scrollingElement || document.documentElement;
    if (box.scrollHeight <= innerHeight + 4) {         // the page itself doesn't move: the biggest part of it that does
      let best = 0;
      for (const x of document.querySelectorAll("*")) {
        if (x.scrollHeight > x.clientHeight + 40 && x.clientHeight > 150 && /auto|scroll/.test(getComputedStyle(x).overflowY)) { const a = x.clientHeight * x.clientWidth; if (a > best) { best = a; box = x; } }
      }
    }
    const from = box.scrollTop, step = (box === document.scrollingElement ? innerHeight : box.clientHeight) * amount;
    box.scrollTo({top: {top: 0, bottom: box.scrollHeight, up: from - step, down: from + step}[how] ?? from, behavior: "instant"});
    return {ok: `scrolled ${how}`, moved: Math.round(box.scrollTop - from), y: Math.round(box.scrollTop), of: Math.round(box.scrollHeight - box.clientHeight)};
  }

  function media(what, to) {
    const all = [...document.querySelectorAll("video, audio")].filter(v => v.readyState > 0 || v.currentSrc);
    const v = all.sort((a, b) => (!b.paused - !a.paused) || (b.clientWidth * b.clientHeight - a.clientWidth * a.clientHeight))[0];
    if (!v) return {err: "nothing on this page plays"};
    const len = isFinite(v.duration) ? v.duration : 0, to_ = Number(to);
    if (what === "play") { v.play().catch(() => {}); }
    else if (what === "pause") v.pause();
    else if (what === "mute") v.muted = true;
    else if (what === "unmute") { v.muted = false; if (!v.volume) v.volume = 0.5; }
    else if (what === "seek" && isFinite(to_)) v.currentTime = Math.max(0, Math.min(len || to_, to_));
    else if (what === "skip" && isFinite(to_)) v.currentTime = Math.max(0, Math.min(len || Infinity, v.currentTime + to_));
    else if (what === "speed" && to_ >= 0.1 && to_ <= 16) v.playbackRate = to_;
    else if (what === "volume" && to_ >= 0 && to_ <= 100) { v.volume = to_ / 100; v.muted = false; }
    else if (what !== "state") return {err: `it can't do "${what}" to a video`};
    return {ok: what, paused: v.paused, at: Math.round(v.currentTime), length: Math.round(len), speed: v.playbackRate, volume: Math.round(v.volume * 100), muted: v.muted};
  }

  // done when nothing on the page has changed for a moment
  const settle = (quiet = 100, most = 700) => new Promise(done => {
    let t = setTimeout(end, quiet);
    const last = setTimeout(end, most), eye = new MutationObserver(() => { clearTimeout(t); t = setTimeout(end, quiet); });
    function end() { eye.disconnect(); clearTimeout(t); clearTimeout(last); done(true); }
    eye.observe(document, {childList: true, subtree: true, attributes: true, attributeFilter: ["aria-expanded", "hidden", "open", "aria-hidden", "class"]});
  });

  const waitFor = (texts, most) => new Promise(done => {
    const until = performance.now() + most, want = texts.map(t => tidy(t).toLowerCase());
    const look = () => { const now = tidy(document.body?.innerText).toLowerCase(), hit = want.findIndex(w => now.includes(w)); if (hit >= 0) done({ok: texts[hit]}); else if (performance.now() > until) done({err: "it never showed up"}); else setTimeout(look, 80); };
    look();
  });

  window.__operaMcp = {version: VERSION, snapshot, read, press, fill, key, scroll, media, settle, waitFor, place: n => { const el = find(n); return el ? place(el) : null; }};
})();
