// A small stand-in for the browser's DOM, enough to run app.js under node's test runner:
// elements, text nodes, events, and selectors made of tags, classes, attributes, descendant
// and child (">") steps. It checks that the pages render and react without errors; it does
// not lay anything out.

export class Node {
  constructor() {
    this.parentNode = null;
  }
  remove() {
    if (this.parentNode) this.parentNode.removeChild(this);
  }
}

export class Text extends Node {
  constructor(text) {
    super();
    this.data = String(text);
  }
  get textContent() {
    return this.data;
  }
}

class ClassList {
  constructor(el) {
    this.el = el;
  }
  get list() {
    return this.el.className.split(/\s+/).filter(Boolean);
  }
  add(...names) {
    this.el.className = [...new Set([...this.list, ...names])].join(" ");
  }
  remove(...names) {
    this.el.className = this.list.filter((n) => !names.includes(n)).join(" ");
  }
  toggle(name, force) {
    const on = force === undefined ? !this.contains(name) : force;
    if (on) this.add(name);
    else this.remove(name);
    return on;
  }
  contains(name) {
    return this.list.includes(name);
  }
}

export class Event {
  constructor(type, init = {}) {
    this.type = type;
    this.bubbles = init.bubbles ?? false;
    this.defaultPrevented = false;
    this.propagationStopped = false;
    this.target = null;
    this.currentTarget = null;
  }
  preventDefault() {
    this.defaultPrevented = true;
  }
  stopPropagation() {
    this.propagationStopped = true;
  }
}

class EventTarget extends Node {
  constructor() {
    super();
    this.listeners = {};
  }
  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }
  removeEventListener(type, fn) {
    this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn);
  }
  dispatchEvent(event) {
    event.target ||= this;
    for (let node = this; node; node = event.bubbles ? node.parentNode : null) {
      event.currentTarget = node;
      for (const fn of node.listeners?.[event.type] || []) fn.call(node, event);
      if (event.propagationStopped) break;
    }
    return !event.defaultPrevented;
  }
}

export class Element extends EventTarget {
  constructor(tag) {
    super();
    this.tagName = tag.toUpperCase();
    this.childNodes = [];
    this.attributes = {};
    this.className = "";
    this.classList = new ClassList(this);
    this.value = "";
    this.checked = false;
    this.hidden = false;
    this.disabled = false;
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.style = {};
    this.focused = false;
  }
  get children() {
    return this.childNodes.filter((n) => n instanceof Element);
  }
  get firstChild() {
    return this.childNodes[0] || null;
  }
  get lastChild() {
    return this.childNodes[this.childNodes.length - 1] || null;
  }
  get dataset() {
    const out = {};
    for (const [k, v] of Object.entries(this.attributes)) {
      if (k.startsWith("data-")) out[k.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] = v;
    }
    return out;
  }
  setAttribute(name, value) {
    if (name === "class") this.className = String(value);
    else this.attributes[name] = String(value);
    if (name === "disabled") this.disabled = true;
    if (name === "hidden") this.hidden = true;
  }
  getAttribute(name) {
    if (name === "class") return this.className;
    return name in this.attributes ? this.attributes[name] : null;
  }
  hasAttribute(name) {
    return name === "class" ? Boolean(this.className) : name in this.attributes;
  }
  get name() {
    return this.attributes.name;
  }
  append(...nodes) {
    for (const node of nodes) {
      const child = node instanceof Node ? node : new Text(node);
      child.remove();
      child.parentNode = this;
      this.childNodes.push(child);
    }
  }
  removeChild(child) {
    this.childNodes = this.childNodes.filter((n) => n !== child);
    child.parentNode = null;
  }
  replaceChildren(...nodes) {
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
    this.append(...nodes);
  }
  get textContent() {
    return this.childNodes.map((n) => n.textContent).join("");
  }
  set textContent(text) {
    this.replaceChildren(String(text));
  }
  get options() {
    return this.descendants().filter((e) => e.tagName === "OPTION");
  }
  descendants() {
    const out = [];
    const walk = (el) => {
      for (const child of el.children) {
        out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  matches(selector) {
    return selectorList(selector).some((parts) => matchFrom(this, parts, parts.length - 1, this));
  }
  closest(selector) {
    for (let el = this; el instanceof Element; el = el.parentNode) {
      if (el.matches(selector)) return el;
    }
    return null;
  }
  querySelectorAll(selector) {
    const lists = selectorList(selector);
    return this.descendants().filter((el) =>
      lists.some((parts) => matchFrom(el, parts, parts.length - 1, this)),
    );
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  click() {
    if (this.disabled) return;
    this.dispatchEvent(new Event("click", { bubbles: true }));
  }
  focus() {
    this.focused = true;
  }
  scrollIntoView() {}
  setSelectionRange(start, end) {
    this.selectionStart = start;
    this.selectionEnd = end;
  }
  setRangeText(text, start, end) {
    this.value = this.value.slice(0, start) + text + this.value.slice(end);
  }
}

// ---------------------------------------------------------------- selectors

function selectorList(selector) {
  return selector.split(",").map((one) =>
    one
      .trim()
      .replace(/\s*>\s*/g, " > ")
      .split(/\s+/)
      .map((part) => (part === ">" ? ">" : compound(part))),
  );
}

function compound(text) {
  const out = { tag: null, classes: [], attrs: [], scope: false };
  const re = /^([a-zA-Z][\w-]*)|\.([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]|(:scope)/g;
  let m;
  let seen = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index !== seen) throw new Error(`unsupported selector: ${text}`);
    seen = re.lastIndex;
    if (m[1]) out.tag = m[1].toUpperCase();
    else if (m[2]) out.classes.push(m[2]);
    else if (m[3]) out.attrs.push([m[3], m[4]]);
    else if (m[5]) out.scope = true;
  }
  if (seen !== text.length) throw new Error(`unsupported selector: ${text}`);
  return out;
}

function matchOne(el, part, scope) {
  if (!(el instanceof Element)) return false;
  if (part.scope) return el === scope;
  if (part.tag && el.tagName !== part.tag) return false;
  if (!part.classes.every((c) => el.classList.contains(c))) return false;
  return part.attrs.every(([name, value]) =>
    value === undefined ? el.hasAttribute(name) : el.getAttribute(name) === value,
  );
}

function matchFrom(el, parts, i, scope) {
  if (!matchOne(el, parts[i], scope)) return false;
  if (i === 0) return true;
  if (parts[i - 1] === ">") return matchFrom(el.parentNode, parts, i - 2, scope);
  for (let up = el.parentNode; up instanceof Element; up = up.parentNode) {
    if (matchFrom(up, parts, i - 1, scope)) return true;
  }
  return false;
}

// ---------------------------------------------------------------- the browser

export class FakeEventSource {
  static all = [];
  constructor(url) {
    this.url = url;
    this.closed = false;
    this.listeners = {};
    FakeEventSource.all.push(this);
  }
  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }
  emit(type, data) {
    for (const fn of this.listeners[type] || []) fn({ data });
  }
  close() {
    this.closed = true;
  }
  static open(prefix) {
    return FakeEventSource.all.filter((s) => !s.closed && s.url.startsWith(prefix));
  }
}

export function install({ respond, lang = "zh" }) {
  const body = new Element("body");
  const byId = {};
  for (const [tag, id] of [
    ["header", "workspace"],
    ["nav", "nav"],
    ["main", "main"],
    ["div", "notice"],
  ]) {
    const el = new Element(tag);
    el.setAttribute("id", id);
    byId[id] = el;
    body.append(el);
  }
  const document = {
    body,
    documentElement: new Element("html"),
    createElement: (tag) => new Element(tag),
    getElementById: (id) => byId[id] || null,
    querySelectorAll: (s) => body.querySelectorAll(s),
    querySelector: (s) => body.querySelector(s),
  };
  const window = new Element("window");
  const stored = new Map(lang ? [["devtest.lang", JSON.stringify(lang)]] : []);
  window.localStorage = { getItem: (key) => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, String(value)) };
  // Not the default UI port, so a page that assumes 8000 shows it.
  const location = { hash: "", origin: "http://127.0.0.1:8123", reloads: 0, reload() { this.reloads += 1; } };
  const calls = [];
  globalThis.document = document;
  globalThis.window = window;
  globalThis.location = location;
  globalThis.history = { replaceState: (_s, _t, hash) => (location.hash = hash) };
  globalThis.Node = Node;
  globalThis.Event = Event;
  globalThis.EventSource = FakeEventSource;
  globalThis.CSS = { escape: (s) => String(s).replace(/["\\]/g, "\\$&") };
  globalThis.confirm = () => true;
  globalThis.prompt = (_q, value) => value;
  globalThis.FormData = class {
    constructor(form) {
      this.entries = form
        .descendants()
        .filter((e) => e.name && ["INPUT", "SELECT", "TEXTAREA"].includes(e.tagName))
        .map((e) => [e.name, e.value]);
    }
    [Symbol.iterator]() {
      return this.entries[Symbol.iterator]();
    }
  };
  Object.defineProperty(globalThis, "navigator", {
    value: { clipboard: { writeText: async () => {} } },
    configurable: true,
  });
  globalThis.fetch = async (url, init = {}) => {
    const method = init.method || "GET";
    const body = init.body === undefined ? undefined : JSON.parse(init.body);
    calls.push({ method, url, body });
    const [status, data] = await respond(method, url, body);
    return { ok: status < 400, status, json: async () => data };
  };
  const go = (hash) => {
    location.hash = hash;
    window.dispatchEvent(new Event("hashchange"));
  };
  return { document, window, location, calls, go, byId };
}

export const settle = () => new Promise((resolve) => setTimeout(resolve, 15));
