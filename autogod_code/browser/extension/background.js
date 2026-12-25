// The add-on's side of the link: it finds the program on this computer that holds the same key, and does what that asks.
importScripts("key.js");                               // self.OPERA_MCP_KEY, written by the installer, never shared

const PORTS = [11571, 11572, 11573, 11574, 11575, 11576];
const open = new Map();                                // port -> WebSocket
const later = ms => new Promise(r => setTimeout(r, ms));
const hex = b => [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join("");

async function proof(who, nonce) {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode(self.OPERA_MCP_KEY), {name: "HMAC", hash: "SHA-256"}, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(`${who}:${nonce}`)));
}

function connect(port) {
  if (open.has(port)) return;
  const ws = new WebSocket(`ws://127.0.0.1:${port}/`), nonce = hex(crypto.getRandomValues(new Uint8Array(24)));
  let trusted = false;
  open.set(port, ws);
  const gone = () => { if (open.get(port) === ws) open.delete(port); };
  ws.onclose = gone;
  ws.onerror = gone;
  ws.onopen = () => ws.send(JSON.stringify({hello: 1, nonce, browser: navigator.userAgent}));
  ws.onmessage = async e => {
    let m;
    try { m = JSON.parse(e.data); } catch { return; }
    if (!trusted) {                                    // the port is in it: another program can't borrow the real one's answer
                                    // whoever is on that port says first that it has the key too
      if (m.proof !== await proof(`program:${port}`, nonce)) { ws.close(); return; }
      trusted = true;
      ws.send(JSON.stringify({proof: await proof(`addon:${port}`, String(m.nonce))}));
      return;
    }
    if (m.ping) { ws.send(JSON.stringify({pong: 1})); return; }
    let r;
    try { r = {id: m.id, ok: await (DO[m.do] || (() => { throw new Error("unknown: " + m.do); }))(m.with || {})}; } catch (x) { r = {id: m.id, err: String(x && x.message || x)}; }
    if (ws.readyState === 1) ws.send(JSON.stringify(r));
  };
}
const look = () => PORTS.forEach(connect);

const web = url => /^(?:https?|about):/.test(url || "");
async function front() {
  const w = await chrome.windows.getLastFocused({windowTypes: ["normal"]});
  const [t] = await chrome.tabs.query({active: true, windowId: w.id});
  return t;
}
const which = async id => id ? await chrome.tabs.get(id) : await front();

// at once: the browser's own way waits until everything on a page has loaded, which on YouTube is never. And a page that is
// just being left doesn't answer at all
const script = (what, most = 4000) => Promise.race([chrome.scripting.executeScript({injectImmediately: true, ...what}), later(most).then(() => { throw new Error("the page didn't answer"); })]);

async function inject(tab) {
  await script({target: {tabId: tab, allFrames: true}, files: ["page.js"]}).catch(() => script({target: {tabId: tab}, files: ["page.js"]}));
}

// one of page.js's functions, in one frame. A page that is new since the last call gets page.js first
async function run(tab, frame, what, args, most) {
  const go = () => script({target: {tabId: tab, frameIds: [frame]}, args: [what, args],
    func: (what, args) => window.__operaMcp ? window.__operaMcp[what](...args) : "__new"}, most);
  let [r] = await go();
  if (r && r.result === "__new") { await inject(tab); [r] = await go(); }
  if (!r || r.result === "__new") throw new Error("the page didn't answer");
  return r.result;
}

const loads = new Map();                               // tab -> when its page last began, and last was there
chrome.webNavigation.onBeforeNavigate.addListener(d => { if (!d.frameId) loads.set(d.tabId, {began: Date.now(), there: 0, url: d.url}); });
chrome.webNavigation.onDOMContentLoaded.addListener(d => { if (!d.frameId) loads.set(d.tabId, {...loads.get(d.tabId), there: Date.now(), error: undefined}); });
chrome.webNavigation.onErrorOccurred.addListener(d => {
  if (d.frameId) return;
  const l = loads.get(d.tabId);
  if (l && l.url !== d.url) return;                    // of the page before the one that is coming now
  const end = () => { if (loads.get(d.tabId) === l && l && !l.there) loads.set(d.tabId, {...l, there: Date.now(), error: d.error}); };
  if (/ABORTED/.test(d.error)) setTimeout(end, 600); else end();      // cut short by the page itself, which goes on to another
});
chrome.tabs.onRemoved.addListener(id => loads.delete(id));

async function there(tab, since, most = 8000) {        // a page that began after `since` is there
  const until = Date.now() + most;
  while (Date.now() < until) {
    const l = loads.get(tab);
    if (l && l.began >= since && l.there >= l.began) return true;
    await later(20);
  }
  return false;
}

async function after(tab, since, from, to) {           // a press may lead to another page: that one, or this one when it is still
  await later(40);
  if (to && from && to.split("#")[0] !== from.split("#")[0]) {      // a link: the address changes, sometimes only once the page has fetched it
    for (const until = Date.now() + 2000; Date.now() < until; await later(30)) if ((loads.get(tab)?.began || 0) >= since || (await chrome.tabs.get(tab)).url !== from) break;
  }
  const l = loads.get(tab);
  if (l && l.began >= since) await there(tab, since);
  await run(tab, 0, "settle", [80, 600]).catch(() => {});
  const m = loads.get(tab);
  if (m && m.began >= since && m.there < m.began) await there(tab, since);
}

async function real(tab, act) {                        // a true click or key. Opera shows its "being debugged" bar for it
  const at = {tabId: tab};
  await chrome.debugger.attach(at, "1.3");
  try { return await act((m, p) => chrome.debugger.sendCommand(at, m, p)); } finally { await chrome.debugger.detach(at).catch(() => {}); }
}

const KEYS = {enter: ["Enter", 13, "\r"], tab: ["Tab", 9], escape: ["Escape", 27], esc: ["Escape", 27], space: [" ", 32, " "], backspace: ["Backspace", 8], delete: ["Delete", 46],
  up: ["ArrowUp", 38], down: ["ArrowDown", 40], left: ["ArrowLeft", 37], right: ["ArrowRight", 39], home: ["Home", 36], end: ["End", 35], pageup: ["PageUp", 33], pagedown: ["PageDown", 34]};
for (const k of ["Up", "Down", "Left", "Right"]) KEYS["arrow" + k.toLowerCase()] = KEYS[k.toLowerCase()];

const DO = {
  tabs: async () => {
    const w = await chrome.windows.getLastFocused({windowTypes: ["normal"]});
    return (await chrome.tabs.query({})).map(t => ({id: t.id, title: t.title, url: t.url, active: t.active, front: t.active && t.windowId === w.id, sound: !!t.audible, muted: !!t.mutedInfo?.muted, status: t.status}));
  },
  show: async ({tab}) => { const t = await chrome.tabs.update(tab, {active: true}); await chrome.windows.update(t.windowId, {focused: true}); return {title: t.title, url: t.url}; },
  close: async ({tab}) => { await chrome.tabs.remove(tab); return true; },
  mute: async ({tab, on}) => { const t = await which(tab); await chrome.tabs.update(t.id, {muted: on !== false}); return true; },
  go: async ({tab, url, how, fresh, background}) => {
    if (url && !/^(?:https?:\/\/|about:blank$)/i.test(url)) throw new Error("only web addresses are opened");      // no javascript:, no files of his
    const since = Date.now();
    let t;
    if (fresh) { t = await chrome.tabs.create({url: url || undefined, active: !background}); }
    else {
      t = await which(tab);
      if (how === "back") await chrome.tabs.goBack(t.id);
      else if (how === "forward") await chrome.tabs.goForward(t.id);
      else if (how === "reload") await chrome.tabs.reload(t.id);
      else await chrome.tabs.update(t.id, {url});
    }
    if (url || how) await there(t.id, since, how === "back" || how === "forward" ? 1500 : 10000);
    await run(t.id, 0, "settle", [80, 500]).catch(() => {});
    const now = await chrome.tabs.get(t.id), l = loads.get(t.id);
    return {tab: t.id, title: now.title, url: now.url, error: l && l.began >= since ? l.error : undefined};
  },
  // the page as it is now, every frame of it
  snap: async ({tab, limit, patience = 3000}) => {
    const t = await which(tab);
    if (!web(t.url)) return {tab: t.id, title: t.title, url: t.url, frames: [], closed: true};
    const go = () => script({target: {tabId: t.id, allFrames: true}, args: [limit || 4000], func: m => window.__operaMcp ? window.__operaMcp.snapshot(m) : "__new"});
    let r = await go().catch(() => null);
    const until = Date.now() + patience;
    for (;;) {
      if (!r || !r.length || r.some(x => x.result === "__new")) { await inject(t.id).catch(() => {}); r = await go().catch(() => null); }
      const top = r && r.find(x => !x.frameId)?.result;      // nothing to press yet: still being drawn
      if (Date.now() > until || top && top !== "__new" && top.things.filter(x => x.n && x.name).length > (top.ready === "complete" ? 0 : 3)) break;
      await later(120);
      r = await go().catch(() => null);
    }
    if (!r) throw new Error("the page didn't answer");
    const top = r.find(x => !x.frameId)?.result, urls = await chrome.webNavigation.getAllFrames({tabId: t.id}) || [];
    const hidden = new Set(urls.filter(f => (top?.unseen || []).includes(f.url)).map(f => f.frameId));      // a frame nobody sees is not there
    r = r.filter(x => !hidden.has(x.frameId));
    const up = Object.fromEntries(urls.map(f => [f.frameId, f.parentFrameId]));
    return {tab: t.id, title: t.title, url: t.url, status: t.status, frames: r.filter(x => x.result && x.result !== "__new" && (!x.frameId || x.result.wide > 60 && x.result.tall > 40 && x.result.things.length)).map(x => ({frame: x.frameId, up: up[x.frameId], ...x.result}))};
  },
  read: async ({tab}) => { const t = await which(tab); return {tab: t.id, title: t.title, url: t.url, blocks: await run(t.id, 0, "read", [])}; },
  press: async ({tab, frame = 0, n, same, doc, count, button, force, scroll, quick, real: ok = true}) => {
    const t = await which(tab), since = Date.now();
    let r;
    try { r = await run(t.id, frame, "press", [n, {same, count, button, force, scroll, doc}]); }
    catch (x) {                                        // a page that asks "are you sure?" holds everything up: the press may well have gone through
      if (!/didn't answer/.test(x.message)) throw x;
      return {ok: "pressed it, but the page hasn't answered: look at it before pressing again", unsure: true};
    }
    if (r.gesture) {
      if (!ok || frame) return r;
      await real(t.id, async send => { for (const type of ["mouseMoved", "mousePressed", "mouseReleased"]) await send("Input.dispatchMouseEvent", {type, x: r.x, y: r.y, button: type === "mouseMoved" ? "none" : "left", clickCount: type === "mouseMoved" ? 0 : 1}); });
      return {ok: `pressed "${r.name}"`, real: true};
    }
    if (r.open) { const made = await chrome.tabs.create({url: r.open, openerTabId: t.id, index: t.index + 1}); if (!quick) await there(made.id, since); return {...r, tab: made.id}; }
    if (!r.err && !quick) await after(t.id, since, t.url, r.to);
    return r;
  },
  fill: async ({tab, frame = 0, n, text, same, add, doc}) => { const t = await which(tab); const r = await run(t.id, frame, "fill", [n, text, {same, add, doc}]); await run(t.id, frame, "settle", [60, 400]).catch(() => {}); return r; },
  key: async ({tab, keys, real: ok = true}) => {
    const t = await which(tab), since = Date.now(), parts = keys.split("+").map(k => k.trim().toLowerCase()), last = parts.pop();
    const simple = {enter: "Enter", escape: "Escape", esc: "Escape"}[last];
    let r;
    if (simple && !parts.length) r = await run(t.id, 0, "key", [simple]);
    else {
      if (!ok) throw new Error("that key needs a real keyboard");
      const mod = parts.reduce((m, p) => m | ({alt: 1, ctrl: 2, control: 2, meta: 4, super: 4, shift: 8}[p] || 0), 0);
      const [key, vk, text] = KEYS[last] || [last.length === 1 && mod & 8 ? last.toUpperCase() : last, last.length === 1 ? last.toUpperCase().charCodeAt(0) : 0, last.length === 1 && !(mod & 6) ? last : undefined];
      if (!KEYS[last] && last.length !== 1) throw new Error(`no key is called "${last}"`);
      await real(t.id, async send => { for (const type of ["keyDown", "keyUp"]) await send("Input.dispatchKeyEvent", {type: type === "keyDown" && !text ? "rawKeyDown" : type, key, code: key.length === 1 && /[a-z]/i.test(key) ? "Key" + key.toUpperCase() : key, windowsVirtualKeyCode: vk, modifiers: mod, ...(type === "keyDown" && text ? {text} : {})}); });
      r = {ok: `pressed ${keys}`};
    }
    await after(t.id, since);
    return r;
  },
  scroll: async ({tab, how, amount}) => { const t = await which(tab); return run(t.id, 0, "scroll", [how, amount]); },
  media: async ({tab, what, to}) => {
    let t = await which(tab);
    if (!tab) { const noisy = (await chrome.tabs.query({audible: true}))[0]; if (noisy && noisy.id !== t.id && !(web(t.url) && !(await run(t.id, 0, "media", ["state"]).catch(() => ({err: 1}))).err)) t = noisy; }
    return {tab: t.id, title: t.title, ...await run(t.id, 0, "media", [what, to])};
  },
  wait: async ({tab, texts, ms}) => { const t = await which(tab); const m = Math.min(ms || 5000, 30000); return run(t.id, 0, "waitFor", [texts, m], m + 1000); },
};

chrome.alarms.create("look", {periodInMinutes: 0.5});
chrome.alarms.onAlarm.addListener(look);
chrome.runtime.onStartup.addListener(look);
chrome.runtime.onInstalled.addListener(look);
chrome.tabs.onActivated.addListener(look);
chrome.windows.onFocusChanged.addListener(look);
look();
