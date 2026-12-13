// devtest UI: native JavaScript, no build step (spec §12).
// Everything shown from the server is added as text nodes, not parsed as markup.

import {
  bytes,
  closestPath,
  entryMatches,
  escapePath,
  formatValue,
  overlap,
  parseValue,
  pathKey,
  resultOf,
  sceneOf,
  sceneRule,
  sceneText,
  expectedOf,
  nextOf,
  upgradeRun,
  resultLabel,
  injectedOf,
  hitText,
  FAULTS,
  MODES,
  MAX_STEPS,
  shortTime,
  statusList,
  tokens,
  pathOf,
} from "./lib.js";
import { ACTION_SPECS, AFTER_CHOICES, BODY_KINDS, CONDITION_FIELDS, METHODS, PATH_KINDS, TRIGGER_FIELDS, ruleText, switchAction } from "./ruleform.js";

// ---------------------------------------------------------------- basics

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  let value;
  for (const [key, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (key === "class") el.className = v;
    else if (key === "value") value = v;
    else if (key === "checked") el.checked = Boolean(v);
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), v);
    else el.setAttribute(key, v === true ? "" : String(v));
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : String(kid));
  }
  if (value !== undefined) el.value = value;
  return el;
}

const spacer = () => h("span", { class: "grow" });
const replace = (el, ...kids) => el.replaceChildren(...kids.filter((kid) => kid != null && kid !== false));

async function api(method, path, body) {
  const init = { method, headers: {} };
  if (method !== "GET") {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body ?? {});
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch {
    return { ok: false, status: 0, data: { error: "无法连接到 devtest" } };
  }
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = { error: `HTTP ${response.status}` };
  }
  return { ok: response.ok, status: response.status, data };
}

const enc = encodeURIComponent;
const DEMO_PROFILE = "devtest-demo";
const DEMO_PATH = "/demo/orders";

function httpURL(value) {
  try {
    const url = new URL(value);
    return /^https?:\/\//i.test(value) && ["http:", "https:"].includes(url.protocol) ? url : null;
  } catch { return null; }
}

const storage = {
  read(key) {
    try { return JSON.parse(window.localStorage.getItem(`devtest.${key}`)); }
    catch { return null; }
  },
  write(key, value) {
    try { window.localStorage.setItem(`devtest.${key}`, JSON.stringify(value)); }
    catch { /* The workspace also works without persistence. */ }
  },
};
let profilesInWorkspace = [];
let selectedProfile = storage.read("profile") || "";
const runs = new Map();
const currentRun = (name) => upgradeRun(runs.get(name) || storage.read(`run.${name}`));
function rememberRun(name, run) {
  runs.set(name, run);
  storage.write(`run.${name}`, run);
}

function setWorkspaceProfiles(profiles) {
  profilesInWorkspace = profiles;
  if (!profiles.some((p) => p.name === selectedProfile)) selectedProfile = profiles[0]?.name || "";
  storage.write("profile", selectedProfile);
  const bar = document.getElementById("workspace");
  bar.replaceChildren(
    h("div", { class: "workspace-brand" }, h("strong", {}, "devtest"), h("span", {}, "本地重试工作台")),
    profiles.length
      ? h("label", { class: "workspace-picker" }, "当前配置", select(profiles.map((p) => p.name), selectedProfile, (name) => {
          if (!route(name)) setWorkspaceProfiles(profilesInWorkspace);
        }))
      : h("span", { class: "muted" }, "尚未连接应用"),
  );
}

function go(page, query = {}) {
  const params = new URLSearchParams(query).toString();
  location.hash = `#/${page}${params ? `?${params}` : ""}`;
}

let noticeTimer;
function notice(text, kind = "error") {
  const box = document.getElementById("notice");
  box.replaceChildren(h("div", { class: `toast ${kind}`, onclick: () => box.replaceChildren() }, text));
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => box.replaceChildren(), kind === "error" ? 10000 : 3000);
}

function failed(result) {
  const data = result.data || {};
  if (data.problems && data.problems.length) {
    notice(data.problems.map(problemText).join("\n"));
  } else {
    notice(data.error || `HTTP ${result.status}`);
  }
}

function problemText(p) {
  const where = p.line ? `${p.file}:${p.line}` : p.file;
  const path = p.path && p.path.length ? ` ${pathKey(p.path)}` : "";
  return `${where}${path}: ${p.message}`;
}

async function copy(text, button) {
  try {
    await navigator.clipboard.writeText(text);
    button.classList.add("done");
    setTimeout(() => button.classList.remove("done"), 1200);
  } catch {
    notice("无法复制，请手动选择");
  }
}

function copyButton(get) {
  const button = h("button", { type: "button" }, "复制");
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    copy(get(), button);
  });
  return button;
}

function codeBlock(text, language) {
  const pre = h("pre", { class: "code" });
  for (const [kind, part] of tokens(text, language)) {
    pre.append(kind ? h("span", { class: `t-${kind}` }, part) : part);
  }
  return pre;
}

function select(options, value, onchange, props = {}) {
  return h(
    "select",
    { ...props, value, onchange: (e) => onchange(e.target.value) },
    options.map((o) => (Array.isArray(o) ? h("option", { value: o[0] }, o[1]) : h("option", { value: o }, o))),
  );
}

const isPlainObject = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);

// A text box's value for a field kind (spec §8.4), or INVALID while the text cannot be read.
const INVALID = Symbol("invalid");
function parseField(type, raw) {
  if (type === "multiline") return raw;
  if (type === "lines") return raw.split("\n").map((line) => line.trim()).filter(Boolean);
  if (type === "json") {
    if (raw.trim() === "") return null;
    try {
      return JSON.parse(raw);
    } catch {
      return INVALID;
    }
  }
  // map: one "name: value" per line
  const out = {};
  for (const line of raw.split("\n")) {
    if (!line.trim()) continue;
    const at = line.indexOf(":");
    if (at <= 0) return INVALID;
    out[line.slice(0, at).trim()] = parseValue(line.slice(at + 1).trim());
  }
  return out;
}

// A page's resources: closed when the page is left.
// A page's resources: closed when the page is left. Pages load asynchronously, so a page
// checks ``ended`` after each wait, and anything it opens late is closed at once.
class Life {
  constructor() {
    this.cleanups = [];
    this.ended = false;
    this.dirty = () => false;
  }
  add(fn) {
    if (this.ended) fn();
    else this.cleanups.push(fn);
  }
  source(url, handlers) {
    const source = new EventSource(url);
    for (const [event, fn] of Object.entries(handlers)) {
      source.addEventListener(event, (e) => {
        if (!this.ended) fn(e.data);
      });
    }
    this.add(() => source.close());
    return source;
  }
  every(ms, fn) {
    if (this.ended) return;
    const id = setInterval(fn, ms);
    this.add(() => clearInterval(id));
  }
  end() {
    this.ended = true;
    for (const fn of this.cleanups.splice(0)) fn();
  }
}

const STATE_CLASS = {
  running: "ok",
  starting: "busy",
  stopping: "busy",
  exited: "bad",
  stopped: "off",
};

const dot = (state) => h("span", { class: `dot ${STATE_CLASS[state] || "off"}`, title: state });

// ---------------------------------------------------------------- 配置 (profiles)

async function profilesPage(main, life) {
  let profiles = [];
  let templates = [];
  const open = new Set();
  const errors = new Map(); // name -> {error, output}: the last start that failed
  // name -> {text, version, problems, dirty, restart, saving} or {loading: true}; kept
  // across re-renders so a status change never resets what is being typed.
  const editors = new Map();
  const editorBoxes = new Map(); // name -> the editor's element, drawn once per load
  let creating = false;

  const list = h("div", { class: "list" });
  const form = h("div");
  const newButton = h("button", { class: "primary", onclick: () => showCreate(true) }, "新建");
  main.append(
    h(
      "header",
      { class: "bar" },
      h("h1", {}, "配置"),
      spacer(),
      h("a", { href: "/ca.pem", download: "devtest-ca.pem", title: "CA 证书 (PEM)" }, "CA .pem"),
      h("a", { href: "/ca.cer", download: "devtest-ca.cer", title: "CA 证书 (Windows)" }, "CA .cer"),
      newButton,
    ),
    form,
    list,
  );
  life.dirty = () => [...editors.values()].some((e) => e.dirty);

  async function load() {
    const result = await api("GET", "/api/profiles");
    if (life.ended) return;
    if (!result.ok) return failed(result);
    profiles = result.data;
    setWorkspaceProfiles(profiles);
    render();
  }

  // Rows are kept and updated in place, so a status change never moves the editor (moving
  // an element takes away its focus).
  const rows = new Map(); // name -> {box, head, body, info}

  function render() {
    newButton.hidden = profiles.length === 0 && !creating;
    if (profiles.length === 0 && !creating) {
      rows.clear();
      list.replaceChildren(h("div", { class: "empty" }, h("button", { class: "primary big", onclick: () => showCreate(true) }, "新建配置")));
      return;
    }
    const names = new Set(profiles.map((p) => p.name));
    for (const name of [...rows.keys()]) {
      if (!names.has(name)) {
        rows.delete(name);
        editors.delete(name);
        editorBoxes.delete(name);
        open.delete(name);
      }
    }
    // Spec §8: a row per profile, in file order; the current one is marked, not singled out.
    const boxes = profiles.map(update);
    const shown = list.children;
    if (shown.length !== boxes.length || boxes.some((box, i) => shown[i] !== box)) {
      list.replaceChildren(...boxes);
    }
  }

  function toggle(name) {
    if (open.has(name)) {
      const editor = editors.get(name);
      if (editor && editor.dirty && !confirm("有未保存的修改，确定收起？")) return;
      open.delete(name);
      editors.delete(name);
      editorBoxes.delete(name);
    } else {
      open.add(name);
    }
    render();
  }

  function update(p) {
    let r = rows.get(p.name);
    if (!r) {
      r = { box: h("div", { class: "row" }), head: h("div", { class: "row-head", onclick: () => toggle(p.name) }), body: null, info: null };
      r.box.append(r.head);
      rows.set(p.name, r);
    }
    const isOpen = open.has(p.name);
    r.box.className = `row ${isOpen ? "open" : ""} ${p.name === selectedProfile ? "current" : ""}`;
    replace(r.head, ...headOf(p, isOpen));
    if (isOpen) {
      if (!editors.has(p.name)) loadEditor(p.name);
      if (!editorBoxes.has(p.name)) editorBoxes.set(p.name, h("div"));
      const box = editorBoxes.get(p.name);
      if (!r.body || r.body.lastChild !== box) {
        r.body = h("div", { class: "row-body" }, box);
        r.box.replaceChildren(r.head, r.info || h("div"), r.body);
      }
    } else if (r.body) {
      r.body = null;
      r.box.replaceChildren(r.head);
    }
    if (r.info?.parentNode !== r.box) {
      r.info = h("div", { class: "connection" });
      r.box.append(r.info);
    }
    replace(r.info, ...infoOf(p, isOpen));
    return r.box;
  }

  function headOf(p, isOpen) {
    const state = p.status.state;
    const live = state === "running" || state === "starting";
    const busy = state === "starting" || state === "stopping";
    const button = h(
      "button",
      {
        class: live ? "stop" : "primary start",
        title: live ? "停止" : "启动",
        disabled: busy || !p.valid,
        onclick: async (e) => {
          e.stopPropagation();
          await startStop(p, live);
        },
      },
      state === "starting" ? "启动中…" : state === "stopping" ? "停止中…" : live ? "停止" : "启动",
    );
    const current = p.name === selectedProfile;
    return [
      dot(state),
      h("strong", {}, p.name),
      h("span", { class: "muted mono" }, p.modes.map((m) => m.port).join(", ")),
      h("span", { class: "muted" }, ({ running: "运行中", stopped: "未启动", exited: "已退出", starting: "启动中", stopping: "停止中" })[state] || state),
      p.valid ? null : h("span", { class: "bad-text", title: "配置文件有错误" }, "⚠"),
      spacer(),
      current ? h("span", { class: "current-badge" }, "当前") : h("button", {
        type: "button",
        onclick: (e) => {
          e.stopPropagation();
          route(p.name);
        },
      }, "设为当前"),
      button,
      h("button", { type: "button", "aria-expanded": String(isOpen) }, isOpen ? "收起高级设置" : "高级设置"),
    ];
  }

  function infoOf(p, isOpen) {
    const out = [];
    const err = errors.get(p.name);
    if (err) {
      out.push(h("div", { class: "error-box" }, h("div", {}, err.error), err.output ? h("pre", { class: "code" }, err.output) : null));
    } else if (p.status.state === "exited" && p.status.output) {
      out.push(h("div", { class: "error-box" }, h("div", {}, `exit ${p.status.exit_code}`), h("pre", { class: "code" }, p.status.output)));
    }
    // How to connect: for the current profile, and for any row opened from the list.
    if (p.name !== selectedProfile && !isOpen) return out;
    for (const mode of p.modes) {
      const forward = "forward" in mode;
      const endpoint = `http://127.0.0.1:${mode.port}`;
      // The CA from this UI as the browser reaches it: its port need not be 8000 (--port).
      const command = forward
        ? `curl -o devtest-ca.pem ${location.origin}/ca.pem && curl -i -x ${endpoint} --cacert devtest-ca.pem https://example.com/`
        : `curl -i ${endpoint}/`;
      out.push(h("div", { class: "connection-mode" },
        h("h3", {}, forward ? "正向代理 · 客户端代理地址" : "反向代理 · 客户端 Base URL"),
        h("div", { class: "bar" }, h("code", {}, endpoint), copyButton(() => endpoint)),
        forward
          ? h("p", { class: "muted" }, "HTTP 可直接使用。测试 HTTPS 时，先下载 CA 证书并在系统或浏览器中信任；下方 curl 仅为这一次调用信任它。")
          : h("p", { class: "muted" }, `转发到 ${mode.reverse}；客户端无需安装证书。`),
        h("div", { class: "command" }, h("code", {}, command), copyButton(() => command)),
      ));
    }
    out.push(h("div", { class: "bar" },
      p.rulesets.map((set) => h("button", { type: "button", onclick: () => go("rules", { set }) }, `编辑规则：${set}`)),
      h("a", { href: "#/requests" }, "打开请求和重试测试"),
    ));
    if (isOpen && p.command) out.push(h("details", {},
      h("summary", {}, "容器内部启动命令"),
      h("div", { class: "command" }, h("code", {}, p.command), copyButton(() => p.command)),
    ));
    return out;
  }

  function drawEditor(name) {
    const editor = editors.get(name);
    const box = editorBoxes.get(name);
    if (!editor || editor.loading || !box) return;
    const save = h("button", { class: "primary", disabled: !editor.dirty || editor.saving, onclick: () => saveProfile(name) }, "保存");
    const area = h("textarea", {
      class: "yaml",
      spellcheck: "false",
      rows: Math.min(24, editor.text.split("\n").length + 1),
      value: editor.text,
      oninput: (e) => {
        editor.text = e.target.value;
        editor.dirty = true;
        save.disabled = editor.saving;
      },
    });
    replace(box,
      area,
      problemsList(editor.problems),
      h(
        "div",
        { class: "bar" },
        editor.restart ? h("span", { class: "warn-text", title: "需重启" }, "⟳") : null,
        spacer(),
        h("button", { class: "danger", onclick: () => remove(name) }, "删除"),
        save,
      ),
    );
  }

  async function loadEditor(name) {
    editors.set(name, { loading: true });
    const result = await api("GET", `/api/profiles/${enc(name)}`);
    if (life.ended || editors.get(name)?.loading !== true) return;
    if (!result.ok) {
      // Kept, so that status events do not ask again and repeat the error.
      editors.set(name, { failed: true });
      editorBoxes.get(name)?.replaceChildren(h("p", { class: "muted" }, "读取失败，收起后重试"));
      return failed(result);
    }
    editors.set(name, { text: result.data.text, version: result.data.version, problems: result.data.problems, dirty: false, restart: false, saving: false });
    drawEditor(name);
  }

  async function saveProfile(name) {
    const editor = editors.get(name);
    if (editor.saving) return;
    editor.saving = true;
    drawEditor(name);
    const sent = editor.text;
    const result = await api("PUT", `/api/profiles/${enc(name)}`, { text: sent, version: editor.version });
    editor.saving = false;
    if (life.ended) return;
    if (result.status === 422) {
      editor.problems = result.data.problems;
      return drawEditor(name);
    }
    if (result.status === 409) {
      drawEditor(name);
      return conflict(() => {
        editors.delete(name);
        editorBoxes.delete(name);
        load();
      });
    }
    if (!result.ok) {
      drawEditor(name);
      return failed(result);
    }
    // Text typed while the save was on its way stays unsaved.
    Object.assign(editor, { version: result.data.version, problems: [], dirty: editor.text !== sent, restart: result.data.restart_needed });
    drawEditor(name);
    notice("已保存", "ok");
    load();
  }

  async function remove(name) {
    const editor = editors.get(name);
    if (!confirm(`删除配置 ${name}？`)) return;
    const result = await api("DELETE", `/api/profiles/${enc(name)}`, { version: editor?.version ?? null });
    if (life.ended) return;
    if (result.status === 409 && /changed|removed/.test(result.data.error || "")) {
      return conflict(() => {
        editors.delete(name);
        editorBoxes.delete(name);
        load();
      });
    }
    if (!result.ok) return failed(result);
    editors.delete(name);
    editorBoxes.delete(name);
    open.delete(name);
    load();
  }

  async function startStop(p, live) {
    errors.delete(p.name);
    p.status.state = live ? "stopping" : "starting";
    render();
    const result = live
      ? await api("POST", `/api/profiles/${enc(p.name)}/stop`)
      : await api("POST", `/api/profiles/${enc(p.name)}/start`);
    if (life.ended) return;
    if (!result.ok) {
      const data = result.data || {};
      const error = data.problems ? data.problems.map(problemText).join("\n") : data.error || `HTTP ${result.status}`;
      errors.set(p.name, { error, output: data.output || "" });
      open.add(p.name);
    } else {
      const editor = editors.get(p.name);
      if (editor) editor.restart = false;
      drawEditor(p.name);
    }
    load();
  }

  async function showCreate(show) {
    creating = show;
    if (!show) {
      form.replaceChildren();
      return render();
    }
    if (!templates.length) {
      const result = await api("GET", "/api/templates");
      if (life.ended) return;
      if (!result.ok) return failed(result);
      templates = result.data;
    }
    let template = templates[0].name;
    const name = h("input", { placeholder: "名称", "aria-label": "配置名称", required: true });
    const origins = h("textarea", { class: "mono", rows: 2, "aria-label": "上游地址" });
    const originsBox = h("label", { class: "field" }, "上游地址（每行一个，填写 http:// 或 https:// 完整地址）", origins);
    const preview = h("div");
    const pick = (value) => {
      template = value;
      const t = templates.find((x) => x.name === value);
      const reverse = t.modes.filter((m) => "reverse" in m);
      originsBox.hidden = reverse.length === 0;
      origins.required = reverse.length > 0;
      origins.rows = Math.max(1, reverse.length);
      origins.placeholder = reverse.map((m) => m.reverse).join("\n");
      preview.replaceChildren(h("p", { class: "muted" }, reverse.length
        ? `填写 ${reverse.length} 个真实上游。创建后会显示分配到的本机端口。`
        : "应用无需更改 Base URL；启动后将客户端设置为使用此代理。"));
    };
    const submit = async (event) => {
      event.preventDefault();
      const lines = origins.value.split("\n").map((s) => s.trim()).filter(Boolean);
      const required = templates.find((item) => item.name === template).modes.filter((mode) => "reverse" in mode).length;
      if (required && (lines.length !== required || lines.some((line) => {
        const url = httpURL(line);
        return !url || url.username || url.password || url.pathname !== "/" || url.search || url.hash ||
          url.hostname === "api.example.com";
      }))) {
        origins.focus();
        return notice(`请填写 ${required} 个有效的 http:// 或 https:// 上游地址。`);
      }
      const result = await api("POST", "/api/profiles", { template, name: name.value.trim(), origins: originsBox.hidden ? [] : lines });
      if (life.ended) return;
      if (!result.ok) return failed(result);
      selectedProfile = result.data.name;
      storage.write("profile", selectedProfile);
      open.add(result.data.name);
      showCreate(false);
      load();
    };
    form.replaceChildren(
      h(
        "form",
        { class: "panel create", onsubmit: submit },
        h("div", { class: "bar" }, select(templates.map((t) => t.name), template, pick), name, spacer(), h("button", { type: "button", onclick: () => showCreate(false) }, "取消"), h("button", { class: "primary", type: "submit" }, "创建")),
        originsBox,
        preview,
      ),
    );
    pick(template);
    name.focus();
    render();
  }

  life.source("/api/events", {
    status: (data) => {
      const status = JSON.parse(data);
      const p = profiles.find((x) => x.name === status.name);
      if (!p || sameStatus(p.status, status)) return;
      p.status = status;
      render(); // the editor element is kept, so typing goes on undisturbed
    },
  });
  await load();
}

function sameStatus(a, b) {
  return Object.keys({ ...a, ...b }).every((k) => JSON.stringify(a[k]) === JSON.stringify(b[k]));
}

// The file changed elsewhere since it was read: offer to load the new one. Saying no keeps
// the edits on screen, to copy before loading.
function conflict(reload) {
  if (confirm("文件已在别处修改。重新加载会丢掉这里的修改，现在重新加载？")) reload();
  else notice("文件已在别处修改，保存前需要重新加载");
}

// ---------------------------------------------------------------- 规则 (rules)


async function rulesPage(main, life) {
  let sets = [];
  let snippets = { match: [], action: [], combo: [] };
  // {name, version, data, text, mode, dirty, formTouched, saving, problems, shadowed}
  let current = null;
  let allSets = false;
  // The current proxy's rules fill the page; rule lists (rulesets) stay at the foot (spec §8.3).
  const footer = h("details", { class: "sets" });
  const editor = h("section", { class: "editor" });
  main.append(editor, footer);
  life.dirty = () => Boolean(current && current.dirty);
  let newInput = null;

  async function loadList() {
    const [rs, sn] = await Promise.all([api("GET", "/api/rulesets"), api("GET", "/api/snippets")]);
    if (life.ended) return;
    if (!rs.ok) return failed(rs);
    sets = rs.data;
    if (sn.ok) snippets = sn.data;
    renderList();
  }

  const ownSets = () => sets.filter((s) => !life.profile || life.profile.rulesets.includes(s.name));

  function renderList() {
    newInput = h("input", { placeholder: "新规则列表名", class: "small", "aria-label": "新规则列表名" });
    const create = async (e) => {
      e.preventDefault();
      const name = newInput.value.trim();
      if (!name) return newInput.focus();
      if (current && current.dirty && !confirm("有未保存的修改，确定切换？")) return;
      const result = await api("POST", "/api/rulesets", { name });
      if (life.ended) return;
      if (!result.ok) return failed(result);
      if (current) current.dirty = false;
      await loadList();
      openSet(name);
    };
    replace(footer,
      h("summary", {}, "全部规则列表"),
      h("ul", { class: "nav-list" }, sets.map((s) =>
        h("li", { class: current && current.name === s.name ? "active" : "", onclick: () => openSet(s.name) },
          h("span", {}, s.name), spacer(),
          s.problems.length ? h("span", { class: "dot bad", title: "有错误" }) : h("span", { class: "muted" }, `${s.rules ?? 0} 条`),
        ))),
      h("form", { class: "bar", onsubmit: create }, newInput, h("button", { type: "submit" }, "新建规则列表")),
    );
  }

  let opening = 0;
  async function openSet(name, { keepMode = false } = {}) {
    if (current && current.dirty && !confirm("有未保存的修改，确定放弃？")) return;
    const mine = ++opening;
    const [result, recent] = await Promise.all([api("GET", `/api/rulesets/${enc(name)}`), api("GET", "/api/requests?limit=500")]);
    if (life.ended || mine !== opening) return;
    if (!result.ok) return failed(result);
    const r = result.data;
    const usable = r.data && typeof r.data === "object";
    const mode = usable ? (keepMode && current ? current.mode : "form") : "yaml";
    current = { name, version: r.version, data: r.data, text: r.text, mode, dirty: false, edits: 0, formTouched: false, saving: false, problems: r.problems, shadowed: shadowedRules(recent.ok ? recent.data : [], name) };
    renderList();
    renderEditor();
  }

  // Rules whose terminal action lost to an earlier rule's in recent requests (spec §3.3).
  function shadowedRules(entries, ruleset) {
    const out = new Set();
    for (const entry of entries) {
      for (const s of Array.isArray(entry.shadowed) ? entry.shadowed : []) {
        if (s && s.ruleset === ruleset) out.add(s.rule);
      }
    }
    return out;
  }

  function changed() {
    current.dirty = true;
    current.edits++;
    if (current.mode === "form") current.formTouched = true;
    if (saveButton) saveButton.disabled = current.saving;
  }

  let saveButton = null;

  // Only a proxy with several rule lists, or a list of another proxy, names the list shown.
  function setPicker() {
    const own = ownSets().map((s) => s.name);
    if (own.length <= 1 && own.includes(current.name)) return null;
    const names = [...new Set([current.name, ...own])];
    return select(names, current.name, (name) => openSet(name), { "aria-label": "规则列表" });
  }

  function renderEditor() {
    if (!current) {
      editor.replaceChildren(h("div", { class: "panel empty-state" },
        h("h2", {}, "规则"),
        h("p", {}, life.profile && !life.profile.rulesets.length ? "这个代理还没有规则列表。请在代理页的「编辑 YAML」里添加 rulesets。" : "在页底的「全部规则列表」里选一个，或在请求页从请求创建规则。"),
        h("a", { href: "#/requests" }, "打开请求页"),
      ));
      return;
    }
    saveButton = h("button", { class: "primary", disabled: !current.dirty || current.saving, onclick: save }, "保存");
    const toggle = h(
      "div",
      { class: "segmented" },
      h("button", { class: current.mode === "form" ? "on" : "", onclick: () => switchMode("form") }, "表单"),
      h("button", { class: current.mode === "yaml" ? "on" : "", onclick: () => switchMode("yaml") }, "YAML"),
    );
    const body = current.mode === "form" ? formView() : yamlView();
    replace(editor,
      h("header", { class: "bar" }, h("h2", {}, "规则"), setPicker(), toggle, spacer(), h("button", { class: "danger", onclick: removeSet }, "删除规则列表"), saveButton),
      problemsList(current.problems, current.mode === "yaml" ? jumpToLine : null, `rules/${current.name}.yaml`),
      body,
    );
    if (current.mode === "form") markProblems(body);
  }

  async function switchMode(mode) {
    const cur = current;
    if (mode === cur.mode) return;
    if (mode === "yaml") {
      if (cur.formTouched) {
        if (/(^|\s)#/m.test(cur.text) && !confirm("表单的修改写成 YAML 时会去掉注释，继续？")) return;
        const result = await api("POST", `/api/rulesets/${enc(cur.name)}/check`, { data: cur.data });
        if (life.ended || current !== cur) return;
        if (!result.ok) return failed(result);
        current.text = result.data.text;
        current.problems = result.data.problems;
      }
    } else {
      const result = await api("POST", `/api/rulesets/${enc(cur.name)}/check`, { text: cur.text });
      if (life.ended || current !== cur) return;
      if (!result.ok) return failed(result);
      if (result.data.data === null || typeof result.data.data !== "object") {
        current.problems = result.data.problems;
        return renderEditor();
      }
      current.data = result.data.data;
      current.problems = result.data.problems;
    }
    current.formTouched = false;
    current.mode = mode;
    renderEditor();
  }

  async function save() {
    if (current.saving) return;
    // The text keeps comments and layout; the form's data is written out afresh, so send it
    // only when the form was edited.
    const asData = current.mode === "form" && current.formTouched;
    if (asData && /(^|\s)#/m.test(current.text) && !confirm("从表单保存会去掉 YAML 里的注释，继续？")) return;
    const body = asData ? { data: current.data, version: current.version } : { text: current.text, version: current.version };
    const saving = current;
    const edits = current.edits;
    saving.saving = true;
    saveButton.disabled = true;
    const result = await api("PUT", `/api/rulesets/${enc(saving.name)}`, body);
    saving.saving = false;
    if (life.ended || current !== saving) return;
    if (result.status === 422) {
      current.problems = result.data.problems;
      renderEditor();
      if (current.mode === "yaml") {
        const line = current.problems.find((p) => p.line && p.file === `rules/${current.name}.yaml`);
        if (line) jumpToLine(line.line);
      } else {
        const first = editor.querySelector(".bad");
        if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
      }
      return;
    }
    if (result.status === 409) {
      renderEditor();
      return conflict(() => {
        current.dirty = false;
        openSet(current.name, { keepMode: true });
      });
    }
    if (!result.ok) {
      renderEditor();
      return failed(result);
    }
    const bad = result.data.reloaded.filter((r) => !r.ok);
    notice(bad.length ? `已保存，${bad.map((r) => r.profile).join(", ")} 重新加载失败` : "已保存", bad.length ? "error" : "ok");
    if (current.edits !== edits) {
      // Edits made while the save was on its way stay unsaved, on top of the saved version.
      current.version = result.data.version;
      renderEditor();
    } else {
      current.dirty = false;
      await openSet(current.name, { keepMode: true });
    }
    loadList();
  }

  async function removeSet() {
    if (!confirm(`删除规则集 ${current.name}？`)) return;
    const result = await api("DELETE", `/api/rulesets/${enc(current.name)}`, { version: current.version });
    if (life.ended) return;
    if (!result.ok) return failed(result);
    current = null;
    await loadList();
    renderEditor();
  }

  // ------------------------------------------------ YAML view

  let yamlArea = null;

  function yamlView() {
    const own = current.problems.filter((p) => p.file === `rules/${current.name}.yaml`);
    const badLines = new Set(own.map((p) => p.line).filter(Boolean));
    const gutter = h("div", { class: "gutter mono" });
    const drawGutter = () => {
      const count = current.text.split("\n").length;
      gutter.replaceChildren(...Array.from({ length: count }, (_, i) => h("div", { class: badLines.has(i + 1) ? "bad-line" : "" }, i + 1)));
    };
    yamlArea = h("textarea", {
      class: "yaml",
      spellcheck: "false",
      wrap: "off",
      value: current.text,
      oninput: (e) => {
        current.text = e.target.value;
        changed();
        drawGutter();
      },
      onscroll: (e) => (gutter.scrollTop = e.target.scrollTop),
      onkeydown: (e) => {
        if (e.key === "Tab") {
          e.preventDefault();
          e.target.setRangeText("  ", e.target.selectionStart, e.target.selectionEnd, "end");
          e.target.dispatchEvent(new Event("input"));
        }
      },
    });
    drawGutter();
    return h("div", { class: "yaml-box" }, gutter, yamlArea);
  }

  function jumpToLine(line) {
    if (!yamlArea || !line) return;
    const lines = current.text.split("\n");
    const offset = lines.slice(0, line - 1).reduce((n, l) => n + l.length + 1, 0);
    yamlArea.focus();
    yamlArea.setSelectionRange(offset, offset + (lines[line - 1] || "").length);
    yamlArea.scrollTop = Math.max(0, (line - 5) * 20);
  }

  // ------------------------------------------------ form view (spec §8.4)

  const collapsed = new WeakSet();

  function formView() {
    const data = current.data;
    if (!data || !Array.isArray(data.rules)) {
      return h("div", { class: "empty" }, h("button", { onclick: () => switchMode("yaml") }, "YAML"));
    }
    return h(
      "div",
      { class: "form" },
      data.rules.map((rule, i) => ruleCard(rule, i)),
      h("button", { class: "add-rule", onclick: addRule }, "+ 规则"),
    );
  }

  function addRule() {
    const ids = new Set(current.data.rules.map((r) => r && r.id));
    let n = current.data.rules.length + 1;
    while (ids.has(`rule-${n}`)) n++;
    current.data.rules.push({ id: `rule-${n}`, match: { path: "/" }, sequence: [{ action: "respond", status: 503 }] });
    changed();
    renderEditor();
  }

  const presets = (kind) => (snippets[kind] || []).map((s) => `${kind}/${s.name}`);
  const presetName = (use) => String(use).replace(/^(match|action|combo)\//, "");

  // One labelled control for obj[key]. ``spec``: a field of ruleform.js (label, type, unit,
  // choices, optional). Typing writes the value at once; clearing an optional field removes it.
  function field(obj, key, spec, path, onChange = changed) {
    const where = pathKey([...path, key]);
    const value = obj[key];
    const set = (next) => {
      if (next === undefined) delete obj[key];
      else obj[key] = next;
      onChange();
    };
    const empty = (text) => (text.trim() === "" ? (spec.optional ? undefined : "") : null);
    let control;
    switch (spec.type) {
      case "number":
        control = h("input", { type: "number", class: "small", value: value === undefined ? "" : String(value), min: spec.min, max: spec.max, step: spec.integer ? 1 : "any",
          oninput: (e) => { const v = empty(e.target.value); set(v === null ? (Number.isFinite(Number(e.target.value)) ? Number(e.target.value) : e.target.value) : v); } });
        break;
      case "percent":
        control = h("input", { type: "number", class: "small", value: typeof value === "number" ? String(Math.round(value * 1000) / 10) : value === undefined ? "" : String(value), min: 0, max: 100, step: "any",
          oninput: (e) => { const v = empty(e.target.value); set(v === null ? Number(e.target.value) / 100 : v); } });
        break;
      case "duration":
        control = h("input", { class: "small", value: value === undefined ? "" : String(value), inputmode: "decimal",
          oninput: (e) => { const t = e.target.value.trim(); const v = empty(t); set(v !== null ? v : /^\d+(\.\d+)?$/.test(t) ? Number(t) : t); } });
        break;
      case "choice":
        control = select([...(spec.optional && value === undefined ? [["", "默认"]] : []), ...spec.choices.map(([v, label]) => [String(v), label])],
          value === undefined ? "" : String(value),
          (v) => { const found = spec.choices.find(([c]) => String(c) === v); set(found ? found[0] : undefined); if (spec.redraw) renderEditor(); });
        break;
      case "bool":
        control = h("input", { type: "checkbox", checked: value === true, onchange: (e) => set(e.target.checked) });
        break;
      case "multiline":
      case "lines":
      case "map":
      case "json": {
        const text = spec.type === "multiline" ? value ?? ""
          : spec.type === "lines" ? (Array.isArray(value) ? value.join("\n") : formatValue(value))
          : spec.type === "map" ? (isPlainObject(value) ? Object.entries(value).map(([k, v]) => `${k}: ${formatValue(v)}`).join("\n") : formatValue(value))
          : value === undefined ? "" : JSON.stringify(value, null, 2);
        control = h("textarea", { class: "mono", rows: Math.min(8, Math.max(2, String(text).split("\n").length + 1)), value: text,
          placeholder: spec.type === "map" ? "名称: 值" : spec.type === "lines" ? "每行一个" : "",
          oninput: (e) => {
            const raw = e.target.value;
            const parsed = parseField(spec.type, raw);
            e.target.classList.toggle("bad", parsed === INVALID);
            if (parsed !== INVALID) set(raw.trim() === "" && spec.optional ? undefined : parsed);
          } });
        break;
      }
      case "ports":
        control = h("input", { class: "small", value: Array.isArray(value) ? value.join(", ") : formatValue(value),
          oninput: (e) => { const t = e.target.value.trim(); set(t ? t.split(/[,\s]+/).filter(Boolean).map((p) => (/^\d+$/.test(p) ? Number(p) : p)) : undefined); } });
        break;
      case "statuses":
        control = h("input", { class: "small", value: Array.isArray(value) ? value.join(", ") : formatValue(value), placeholder: "5xx 或 500, 502",
          oninput: (e) => {
            const items = e.target.value.split(/[,\s]+/).filter(Boolean).map((p) => (/^\d+$/.test(p) ? Number(p) : p));
            set(items.length === 0 ? undefined : items.length === 1 ? items[0] : items);
          } });
        break;
      case "preset":
        control = select([...new Set([...(value ? [value] : []), ...presets(spec.kind)])].map((u) => [u, presetName(u)]), value ?? "", (v) => set(v));
        break;
      default: // a key the form does not know: edited as written
        control = h("input", { value: formatValue(value), oninput: (e) => set(parseValue(e.target.value)) });
    }
    const remove = spec.optional || spec.removable
      ? h("button", { type: "button", class: "icon x", title: `去掉${spec.label}`, onclick: () => (delete obj[key], onChange(), renderEditor()) }, "×")
      : null;
    return h("label", { class: `field ${spec.type === "map" || spec.type === "json" || spec.type === "multiline" || spec.type === "lines" ? "wide" : ""}`, "data-path": where },
      h("span", { class: "k" }, spec.label), control, spec.unit ? h("span", { class: "unit" }, spec.unit) : null, remove);
  }

  // "+ 参数" / "+ 条件": a dropdown of what is not there yet.
  function adder(label, options, add) {
    if (!options.length) return null;
    return select([["", label], ...options], "", (v) => v && add(v), { class: "small adder", "aria-label": label });
  }

  function ruleCard(rule, i) {
    const base = ["rules", i];
    if (!rule || typeof rule !== "object") {
      return h("div", { class: "card", "data-path": pathKey(base) }, formatValue(rule));
    }
    const set = (key, value) => {
      if (value === "" || value === undefined) delete rule[key];
      else rule[key] = value;
      changed();
    };
    const enabled = rule.enabled !== false;
    const closed = collapsed.has(rule);
    const summary = h("span", { class: "summary" }, ruleText(rule));
    // The summary follows each edit without redrawing the card (which would drop the caret).
    const edited = () => {
      changed();
      summary.textContent = ruleText(rule);
    };
    const shadowed = current.shadowed.has(rule.id);
    const head = h(
      "div",
      { class: "card-head" },
      h("label", { class: "switch", title: enabled ? "已启用" : "已停用" }, h("input", { type: "checkbox", checked: enabled, onchange: (e) => (set("enabled", e.target.checked ? undefined : false), renderEditor()) }), h("span", {})),
      h("input", { class: "id", value: rule.id ?? "", "aria-label": "规则名", "data-path": pathKey([...base, "id"]), oninput: (e) => set("id", e.target.value) }),
      summary,
      shadowed ? h("span", { class: "warn-text shadowed" }, "不会生效：最近的请求被前面的规则拦下") : null,
      spacer(),
      h("button", { type: "button", class: "icon", title: closed ? "展开" : "收起", "aria-expanded": String(!closed), onclick: () => (closed ? collapsed.delete(rule) : collapsed.add(rule), renderEditor()) }, closed ? "▸" : "▾"),
      h("button", { type: "button", class: "icon", title: "删除规则", onclick: () => (current.data.rules.splice(i, 1), changed(), renderEditor()) }, "×"),
    );
    return h(
      "div",
      { class: `card ${enabled ? "" : "disabled"} ${closed ? "closed" : ""}`, "data-path": pathKey(base) },
      head,
      closed ? null : h("div", { class: "card-body" },
        h("div", { class: "match-col" }, h("h3", {}, "哪些请求"), matchView(rule, base, edited)),
        h("div", { class: "when-col" }, h("h3", {}, "什么时候"), whenView(rule, base, edited)),
        h("div", { class: "seq-col" }, h("h3", {}, "做什么"), sequenceView(rule, base, edited)),
      ),
      closed ? null : moreView(rule, base, edited),
    );
  }

  // ---- 哪些请求

  function matchView(rule, base, edited) {
    const many = Array.isArray(rule.match);
    const conditions = many ? rule.match : rule.match === undefined ? [{}] : [rule.match];
    const write = (list) => {
      if (list.length === 1 && Object.keys(list[0] || {}).length === 0 && !many) delete rule.match;
      else rule.match = list.length === 1 && !many ? list[0] : list;
      edited();
    };
    const box = h("div", { class: "match" });
    conditions.forEach((condition, k) => {
      const path = many ? [...base, "match", k] : [...base, "match"];
      if (k > 0) box.append(h("div", { class: "or" }, "或"));
      if (!condition || typeof condition !== "object" || Array.isArray(condition)) {
        box.append(h("div", { class: "condition", "data-path": pathKey(path) }, h("span", { class: "mono" }, formatValue(condition))));
        return;
      }
      // An empty condition kept in a list must still be written, so the list keeps its place.
      const keep = () => {
        if (!many && rule.match === undefined && Object.keys(condition).length) rule.match = condition;
        edited();
      };
      box.append(h("div", { class: "condition", "data-path": pathKey(path) },
        methodsField(condition, path, keep),
        pathField(condition, path, keep),
        conditionFields(rule, condition, path, keep),
        conditions.length > 1
          ? h("button", { type: "button", class: "link", onclick: () => (write(conditions.filter((_, j) => j !== k)), renderEditor()) }, "删除这一组")
          : null,
      ));
    });
    box.append(h("button", { type: "button", class: "link", onclick: () => (write([...conditions, {}]), renderEditor()) }, "+ 或"));
    return box;
  }

  function methodsField(condition, path, keep) {
    const chosen = Array.isArray(condition.methods) ? condition.methods.map((m) => String(m).toUpperCase()) : [];
    const all = [...new Set([...METHODS, ...chosen])];
    return h("div", { class: "field methods", "data-path": pathKey([...path, "methods"]) },
      h("span", { class: "k" }, "方法"),
      all.map((m) => h("label", { class: "check" }, h("input", { type: "checkbox", checked: chosen.includes(m), onchange: (e) => {
        const next = all.filter((x) => (x === m ? e.target.checked : chosen.includes(x)));
        if (next.length) condition.methods = next;
        else delete condition.methods;
        keep();
      } }), m)),
      chosen.length ? null : h("span", { class: "muted" }, "（不选为全部）"));
  }

  function pathField(condition, path, keep) {
    const now = pathOf({ path: condition.path, path_regex: condition.path_regex }) ?? { kind: "regex", path: String(condition.path_regex ?? condition.path ?? "") };
    const input = h("input", { value: now.path, placeholder: "/v1/orders", hidden: now.kind === "any", "aria-label": "路径",
      "data-path": pathKey([...path, now.kind === "regex" ? "path_regex" : "path"]) });
    const kind = select(PATH_KINDS, now.kind, () => (write(), renderEditor()), { "aria-label": "路径怎么比" });
    function write() {
      delete condition.path;
      delete condition.path_regex;
      const text = input.value.trim();
      if (kind.value === "exact") condition.path = text || "/";
      else if (kind.value === "prefix") condition.path = `${text || "/"}*`;
      else if (kind.value === "glob") condition.path = text || "/*";
      else if (kind.value === "regex") condition.path_regex = text || "/.*";
      keep();
    }
    input.addEventListener("input", write);
    return h("div", { class: "field path", "data-path": pathKey([...path, now.kind === "regex" ? "path_regex" : "path"]) }, h("span", { class: "k" }, "路径"), kind, input);
  }

  function conditionFields(rule, condition, path, keep) {
    const afterResponse = rule.phase === "response";
    const has = (spec) => (spec.key.startsWith("response.") ? isPlainObject(condition.response) && spec.key.slice(9) in condition.response : spec.key in condition);
    const shown = CONDITION_FIELDS.filter(has);
    const offered = CONDITION_FIELDS.filter((spec) => !has(spec) && (!spec.response || afterResponse) && (spec.key !== "use" || presets("match").length));
    const rows = shown.map((spec) => {
      const nested = spec.key.startsWith("response.");
      const obj = nested ? condition.response : condition;
      const key = nested ? spec.key.slice(9) : spec.key;
      const where = nested ? [...path, "response"] : path;
      const after = () => {
        if (nested && Object.keys(condition.response).length === 0) delete condition.response;
        keep();
      };
      if (spec.type === "body") return bodyField(obj, key, spec, where, after);
      return field(obj, key, { ...spec, removable: true, kind: "match" }, where, after);
    });
    // Keys the form has no control for stay visible and editable as written.
    const known = new Set(["methods", "path", "path_regex", ...CONDITION_FIELDS.map((s) => s.key.split(".")[0])]);
    for (const key of Object.keys(condition).filter((k) => !known.has(k))) rows.push(field(condition, key, { label: key, type: "raw", removable: true }, path, keep));
    return [
      ...rows,
      adder("+ 条件", offered.map((s) => [s.key, s.label]), (key) => {
        const spec = CONDITION_FIELDS.find((s) => s.key === key);
        const start = { text: "", ports: [], map: {}, body: { contains: "" }, statuses: "5xx", preset: presets("match")[0] }[spec.type];
        if (key.startsWith("response.")) {
          condition.response = isPlainObject(condition.response) ? condition.response : {};
          condition.response[key.slice(9)] = start;
        } else {
          condition[key] = start;
        }
        keep();
        renderEditor();
      }),
    ];
  }

  function bodyField(obj, key, spec, path, onChange) {
    const value = isPlainObject(obj[key]) ? obj[key] : {};
    const now = BODY_KINDS.find(([k]) => k in value)?.[0] ?? "contains";
    const kind = select(BODY_KINDS, now, (next) => {
      const old = obj[key] && obj[key][now];
      obj[key] = { [next]: next === "json" ? {} : typeof old === "string" ? old : "" };
      onChange();
      renderEditor();
    }, { "aria-label": `${spec.label}怎么比` });
    const inner = now === "json"
      ? field(value, "json", { label: "", type: "map" }, [...path, key], onChange)
      : h("input", { value: value[now] ?? "", "aria-label": spec.label, oninput: (e) => ((obj[key] = { [now]: e.target.value }), onChange()) });
    return h("div", { class: "field wide", "data-path": pathKey([...path, key]) }, h("span", { class: "k" }, spec.label), kind, inner,
      h("button", { type: "button", class: "icon x", title: `去掉${spec.label}`, onclick: () => (delete obj[key], onChange(), renderEditor()) }, "×"));
  }

  // ---- 什么时候

  function whenView(rule, base, edited) {
    const trigger = isPlainObject(rule.trigger) ? rule.trigger : {};
    const path = [...base, "trigger"];
    const keep = () => {
      if (Object.keys(trigger).length) rule.trigger = trigger;
      else delete rule.trigger;
      edited();
    };
    const rows = TRIGGER_FIELDS.map((spec) => field(trigger, spec.key, { ...spec, optional: true }, path, keep));
    const window = isPlainObject(trigger.window) ? trigger.window : null;
    const windowKind = !window ? "" : "cycle" in window ? "cycle" : "fail_for";
    const pick = select([["", "不限时间"], ["fail_for", "只在最初一段时间"], ["cycle", "开一段、关一段，循环"]], windowKind, (v) => {
      if (!v) delete trigger.window;
      else trigger.window = v === "cycle" ? { cycle: { on: 10, off: 20 } } : { fail_for: 30 };
      keep();
      renderEditor();
    }, { "aria-label": "时间段" });
    const windowRow = h("div", { class: "field wide", "data-path": pathKey([...path, "window"]) }, h("span", { class: "k" }, "时间段"), pick,
      windowKind === "fail_for" ? field(window, "fail_for", { label: "最初", ...{ type: "duration", unit: "秒" } }, [...path, "window"], keep) : null,
      windowKind === "cycle" && isPlainObject(window.cycle) ? [
        field(window.cycle, "on", { label: "开", type: "duration", unit: "秒" }, [...path, "window", "cycle"], keep),
        field(window.cycle, "off", { label: "关", type: "duration", unit: "秒" }, [...path, "window", "cycle"], keep),
      ] : null);
    const known = new Set([...TRIGGER_FIELDS.map((s) => s.key), "window"]);
    const others = Object.keys(trigger).filter((k) => !known.has(k)).map((key) => field(trigger, key, { label: key, type: "raw", removable: true }, path, keep));
    return h("div", { class: "trigger", "data-path": pathKey(path) }, rows, windowRow, others,
      Object.keys(trigger).length ? null : h("p", { class: "muted" }, "空着表示每次匹配都按步骤注入。"));
  }

  // ---- 做什么

  function sequenceView(rule, base, edited) {
    if (rule.sequence !== undefined && !Array.isArray(rule.sequence)) {
      return h("span", { class: "mono", "data-path": pathKey([...base, "sequence"]) }, formatValue(rule.sequence));
    }
    const steps = rule.sequence || [];
    const keep = () => {
      if (steps.length) rule.sequence = steps;
      else delete rule.sequence;
      edited();
    };
    const moveStep = (from, to) => {
      [steps[from], steps[to]] = [steps[to], steps[from]];
      keep();
      renderEditor();
      editor.querySelector(`[data-path="${pathKey([...base, "sequence", to])}"] button[data-move]`)?.focus();
    };
    const row = h("div", { class: "steps" });
    steps.forEach((step, j) => {
      const path = [...base, "sequence", j];
      row.append(h("div", { class: "step", "data-path": pathKey(path) },
        h("div", { class: "step-head" },
          h("strong", {}, `第 ${j + 1} 步`), spacer(),
          h("button", { class: "icon", type: "button", "data-move": "up", title: "上移步骤", disabled: j === 0, onclick: () => moveStep(j, j - 1) }, "↑"),
          h("button", { class: "icon", type: "button", "data-move": "down", title: "下移步骤", disabled: j === steps.length - 1, onclick: () => moveStep(j, j + 1) }, "↓"),
          h("button", { class: "icon x", type: "button", title: "删除步骤", onclick: () => (steps.splice(j, 1), keep(), renderEditor()) }, "×")),
        stepBody(steps, j, path, keep)));
    });
    row.append(h("button", { type: "button", class: "step add", title: "添加步骤", onclick: () => (steps.push({ action: "respond", status: 503 }), keep(), renderEditor()) }, "+ 步骤"));
    return h("div", {}, row,
      h("div", { class: "after field", "data-path": pathKey([...base, "after_sequence"]) },
        h("span", { class: "k" }, "步骤走完后"),
        select(AFTER_CHOICES, rule.after_sequence || "passthrough", (v) => {
          if (v === "passthrough") delete rule.after_sequence;
          else rule.after_sequence = v;
          edited();
        })));
  }

  // A step is one fault, a preset, or a fault with modifiers stacked on it ("+ 叠加").
  function stepBody(steps, j, path, keep) {
    const step = steps[j];
    if (!step || typeof step !== "object") return h("span", { class: "mono" }, formatValue(step));
    const repeat = field(step, "repeat", { label: "重复", type: "number", integer: true, min: 1, unit: "次", optional: true }, path, keep);
    if (Array.isArray(step.actions)) {
      return h("div", {},
        step.actions.map((a, k) => h("div", { class: "sub-action", "data-path": pathKey([...path, "actions", k]) },
          actionEditor(step.actions, k, [...path, "actions", k], keep),
          h("button", { class: "icon x", type: "button", title: "去掉这一项", onclick: () => {
            step.actions.splice(k, 1);
            // One action left: it is a plain step again.
            if (step.actions.length === 1) steps[j] = { ...step.actions[0], ...(step.repeat !== undefined ? { repeat: step.repeat } : {}) };
            keep();
            renderEditor();
          } }, "×"))),
        stack(() => step.actions.push({ action: "delay_before", seconds: 1 })),
        repeat);
    }
    return h("div", {},
      actionEditor(steps, j, path, keep, true),
      stack(() => {
        const { repeat: times, ...action } = step;
        steps[j] = { actions: [action, { action: "delay_before", seconds: 1 }], ...(times !== undefined ? { repeat: times } : {}) };
      }),
      repeat);
    function stack(add) {
      return h("button", { type: "button", class: "link", onclick: () => (add(), keep(), renderEditor()) }, "+ 叠加");
    }
  }

  // The fault dropdown (faults, then presets) and the chosen fault's parameters.
  function actionEditor(list, k, path, keep, keepRepeat = false) {
    const action = list[k];
    if (!action || typeof action !== "object") return h("span", { class: "mono" }, formatValue(action));
    const chosen = typeof action.use === "string" ? `use:${action.use}` : String(action.action ?? "");
    const known = Object.keys(ACTION_SPECS);
    const actionPresets = presets("action");
    const kind = h("select", { class: "action", "aria-label": "故障", "data-path": pathKey([...path, typeof action.use === "string" ? "use" : "action"]), value: chosen,
      onchange: (e) => {
        const v = e.target.value;
        const repeat = keepRepeat && action.repeat !== undefined ? { repeat: action.repeat } : {};
        list[k] = v.startsWith("use:") ? { use: v.slice(4), ...repeat } : { ...switchAction(action, v), ...repeat };
        keep();
        renderEditor();
      } },
      h("optgroup", { label: "故障" }, [...(known.includes(chosen) || chosen.startsWith("use:") ? [] : [chosen]), ...known].map((key) => h("option", { value: key }, ACTION_SPECS[key]?.label ?? key))),
      actionPresets.length || chosen.startsWith("use:")
        ? h("optgroup", { label: "预设" }, [...new Set([...(chosen.startsWith("use:") ? [chosen.slice(4)] : []), ...actionPresets])].map((u) => h("option", { value: `use:${u}` }, presetName(u))))
        : null);
    if (typeof action.use === "string") return h("div", { class: "action-row" }, kind);
    const spec = ACTION_SPECS[action.action];
    if (!spec) {
      return h("div", { class: "action-row" }, kind,
        Object.keys(action).filter((key) => key !== "action" && key !== "repeat").map((key) => field(action, key, { label: key, type: "raw", removable: true }, path, keep)));
    }
    const visible = spec.fields.filter((f) => (!f.when || f.when(action)) && (!f.optional || f.key in action));
    const missing = spec.fields.filter((f) => f.optional && !(f.key in action) && (!f.when || f.when(action)));
    const known2 = new Set(["action", "repeat", ...spec.fields.map((f) => f.key)]);
    return h("div", { class: "action-row" }, kind,
      visible.map((f) => field(action, f.key, { ...f, redraw: f.key === "kind" }, path, keep)),
      Object.keys(action).filter((key) => !known2.has(key)).map((key) => field(action, key, { label: key, type: "raw", removable: true }, path, keep)),
      adder("+ 参数", missing.map((f) => [f.key, f.label + (f.unit ? `（${f.unit}）` : "")]), (key) => {
        const f = spec.fields.find((x) => x.key === key);
        action[key] = f.def !== undefined ? structuredClone(f.def) : { number: 0, duration: 1, text: "", multiline: "", map: {}, json: {}, lines: [], bool: true }[f.type] ?? "";
        if (f.type === "choice" && action[key] === "") action[key] = f.choices[0][0];
        keep();
        renderEditor();
      }));
  }

  // ---- 更多选项

  function moreView(rule, base, edited) {
    const scope = typeof rule.scope === "string" ? rule.scope : "global";
    const scopeKind = scope.startsWith("header:") ? "header" : scope === "client_ip" ? "client_ip" : scope === "global" ? "global" : "other";
    const header = h("input", { class: "small", value: scopeKind === "header" ? scope.slice(7) : "", placeholder: "X-Test-Id", hidden: scopeKind !== "header", "aria-label": "请求头名称",
      oninput: (e) => ((rule.scope = `header:${e.target.value.trim()}`), edited()) });
    const scopePick = select([["global", "全部请求一起计数"], ["header", "按请求头分开计数"], ["client_ip", "按客户端 IP 分开计数"], ...(scopeKind === "other" ? [["other", scope]] : [])], scopeKind, (v) => {
      if (v === "global") delete rule.scope;
      else if (v === "client_ip") rule.scope = "client_ip";
      else if (v === "header") rule.scope = "header:X-Test-Id";
      edited();
      renderEditor();
    }, { "aria-label": "按谁计数" });
    const combos = presets("combo");
    return h("details", { class: "more", open: rule.phase === "response" || scopeKind !== "global" || typeof rule.use === "string" ? true : undefined },
      h("summary", {}, "更多选项"),
      h("div", { class: "field", "data-path": pathKey([...base, "scope"]) }, h("span", { class: "k" }, "按谁计数"), scopePick, header),
      h("label", { class: "field", "data-path": pathKey([...base, "phase"]) },
        h("input", { type: "checkbox", checked: rule.phase === "response", onchange: (e) => {
          if (e.target.checked) rule.phase = "response";
          else delete rule.phase;
          edited();
          renderEditor();
        } }), "在响应后注入"),
      combos.length || typeof rule.use === "string"
        ? h("div", { class: "field", "data-path": pathKey([...base, "use"]) }, h("span", { class: "k" }, "组合预设"),
          select([["", "不用"], ...[...new Set([...(typeof rule.use === "string" ? [rule.use] : []), ...combos])].map((u) => [u, presetName(u)])], rule.use ?? "", (v) => {
            if (v) rule.use = v;
            else delete rule.use;
            edited();
          }))
        : null);
  }

  function markProblems(root) {
    const known = new Map();
    for (const el of root.querySelectorAll("[data-path]")) {
      if (!known.has(el.dataset.path)) known.set(el.dataset.path, el);
    }
    const keys = new Set(known.keys());
    for (const p of current.problems.filter((q) => q.file === `rules/${current.name}.yaml`)) {
      const key = closestPath(p.path, keys);
      if (key === null) continue;
      const el = known.get(key);
      const target = el.matches("input, select, textarea") ? el : el.querySelector(":scope > input, :scope > select, :scope > textarea") || el;
      target.classList.add("bad");
      target.title = p.message;
    }
  }

  await loadList();
  if (life.ended) return;
  const available = life.profile?.rulesets || [];
  const requested = life.query.get("set");
  const initial = (available.includes(requested) ? requested : available[0]);
  if (initial && sets.some((set) => set.name === initial)) await openSet(initial);
  else renderEditor();
}

// ``file``: the file being edited; problems in other files (a profile the change would
// break) name their file.
function problemsList(problems, onLine, file) {
  if (!problems || !problems.length) return null;
  return h(
    "ul",
    { class: "problems" },
    problems.map((p) =>
      h(
        "li",
        { onclick: onLine && p.line && p.file === file ? () => onLine(p.line) : null, class: onLine && p.line && p.file === file ? "clickable" : "" },
        file && p.file !== file ? h("span", { class: "mono" }, p.file) : null,
        p.line ? h("span", { class: "mono" }, `${p.line}`) : null,
        p.path && p.path.length ? h("span", { class: "mono muted" }, pathKey(p.path)) : null,
        p.message,
      ),
    ),
  );
}

// ---------------------------------------------------------------- 片段库 (snippets)

const KIND_TITLE = { match: "匹配", action: "动作", combo: "组合" };

async function snippetsPage(main, life) {
  let lists = { match: [], action: [], combo: [] };
  let open = null; // {kind, name, ...detail, edit}
  const columns = h("div", { class: "columns" });
  const detail = h("div", { class: "detail" });
  main.append(h("header", { class: "bar" }, h("h1", {}, "片段库")), columns, detail);
  life.dirty = () => Boolean(open && open.dirty);

  async function load() {
    const result = await api("GET", "/api/snippets");
    if (life.ended) return;
    if (!result.ok) return failed(result);
    lists = result.data;
    renderColumns();
  }

  function renderColumns() {
    columns.replaceChildren(
      ...["match", "action", "combo"].map((kind) =>
        h(
          "div",
          { class: "column" },
          h("h2", {}, KIND_TITLE[kind]),
          h(
            "ul",
            { class: "nav-list" },
            (lists[kind] || []).map((s) =>
              h(
                "li",
                { class: open && open.kind === kind && open.name === s.name ? "active" : "", onclick: () => show(kind, s.name) },
                h("span", { class: `chip ${kind}` }, s.name),
                spacer(),
                s.source === "user" ? h("span", { class: "dot user", title: s.replaces_builtin ? "自定义（覆盖内置）" : "自定义" }) : null,
              ),
            ),
          ),
        ),
      ),
    );
  }

  async function show(kind, name, { force = false } = {}) {
    if (!force && open && open.dirty && !confirm("有未保存的修改，确定放弃？")) return;
    const result = await api("GET", `/api/snippets/${kind}/${enc(name)}`);
    if (life.ended) return;
    if (!result.ok) return failed(result);
    open = { ...result.data, dirty: false, saving: false };
    renderColumns();
    renderDetail();
  }

  function renderDetail() {
    if (!open) return detail.replaceChildren();
    const user = open.source === "user";
    const body = user
      ? h("textarea", {
          class: "yaml",
          spellcheck: "false",
          rows: Math.max(6, open.text.split("\n").length + 1),
          value: open.text,
          oninput: (e) => {
            open.text = e.target.value;
            open.dirty = true;
            saveButton.disabled = open.saving;
          },
        })
      : codeBlock(open.text, "yaml");
    const saveButton = h("button", { class: "primary", disabled: !open.dirty || open.saving, onclick: save }, "保存");
    replace(detail,
      h(
        "div",
        { class: "panel" },
        h("header", { class: "bar" }, h("h2", {}, `${open.kind}/${open.name}`), spacer(), h("button", { onclick: duplicate }, "复制为新片段"), user ? h("button", { class: "danger", onclick: remove }, "删除") : null, user ? saveButton : null),
        problemsList(open.problems),
        body,
      ),
    );
  }

  async function save() {
    const saving = open;
    if (saving.saving) return;
    saving.saving = true;
    renderDetail();
    const sent = saving.text;
    const result = await api("PUT", `/api/snippets/${saving.kind}/${enc(saving.name)}`, { text: sent, version: saving.version });
    saving.saving = false;
    if (life.ended || open !== saving) return;
    renderDetail();
    if (result.status === 422) {
      open.problems = result.data.problems;
      return renderDetail();
    }
    if (result.status === 409) return conflict(() => show(saving.kind, saving.name, { force: true }));
    if (!result.ok) return failed(result);
    notice("已保存", "ok");
    if (open.text !== sent) {
      // Text typed while the save was on its way stays unsaved.
      open.version = result.data.version;
      renderDetail();
    } else {
      await show(saving.kind, saving.name, { force: true });
    }
    load();
  }

  async function duplicate() {
    const source = open;
    const name = (prompt("新片段名称", `${source.name}-copy`) || "").trim();
    if (!name) return;
    const result = await api("PUT", `/api/snippets/${source.kind}/${enc(name)}`, { text: source.text, version: null });
    if (life.ended) return;
    if (!result.ok) return failed(result);
    await load();
    // The copy holds any edits; the original stays as saved.
    await show(source.kind, name, { force: true });
  }

  async function remove() {
    if (!confirm(`删除片段 ${open.kind}/${open.name}？`)) return;
    const result = await api("DELETE", `/api/snippets/${open.kind}/${enc(open.name)}`, { version: open.version });
    if (life.ended) return;
    if (result.status === 422) {
      open.problems = result.data.problems;
      return renderDetail();
    }
    if (result.status === 409 && /changed|removed/.test(result.data.error || "")) {
      return conflict(() => show(open.kind, open.name, { force: true }));
    }
    if (!result.ok) return failed(result);
    const { kind, name } = open;
    open = null;
    await load();
    // A built-in of the same name shows again.
    if ((lists[kind] || []).some((s) => s.name === name)) await show(kind, name, { force: true });
    else renderDetail();
  }

  await load();
}

// ---------------------------------------------------------------- 脚本 (scripts)

async function scriptsPage(main, life) {
  const aside = h("aside", { class: "side" });
  const view = h("section", { class: "editor" });
  main.append(h("div", { class: "split" }, aside, view));
  const result = await api("GET", "/api/scripts");
  if (life.ended) return;
  if (!result.ok) return failed(result);
  let active = null;
  let asked = null;
  const groups = new Map();
  for (const { id } of result.data) {
    const group = id.split("/").slice(0, -1).join("/");
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(id);
  }

  function renderList() {
    aside.replaceChildren(
      h("h1", {}, "脚本"),
      [...groups].map(([group, ids]) =>
        h("div", {}, h("h3", { class: "muted" }, group), h("ul", { class: "nav-list" }, ids.map((id) => h("li", { class: id === active ? "active" : "", onclick: () => show(id) }, id.split("/").pop())))),
      ),
    );
  }

  async function show(id) {
    asked = id;
    const script = await api("GET", `/api/scripts/${id.split("/").map(enc).join("/")}`);
    if (life.ended || asked !== id) return;
    if (!script.ok) return failed(script);
    active = id;
    renderList();
    const lines = script.data.text.split("\n").length;
    view.replaceChildren(
      h("header", { class: "bar" }, h("h2", { class: "mono" }, id), spacer(), copyButton(() => script.data.text)),
      h("div", { class: "code-box" }, h("pre", { class: "gutter mono" }, Array.from({ length: lines }, (_, i) => `${i + 1}\n`).join("")), codeBlock(script.data.text, id.endsWith(".py") ? "python" : "yaml")),
    );
  }

  renderList();
  if (result.data.length) show(result.data[0].id);
}

// ---------------------------------------------------------------- 请求 (requests)

const MAX_ROWS = 500;
const REFINED = "这条规则已在规则页细化，句子不再改写它";
// A request log entry lists its terminal action first (reqlog.py); spec §6.
const TERMINAL_ACTIONS = ["respond", "redirect", "timeout", "disconnect"];

async function requestsPage(main, life) {
  const profile = life.profile;
  const demo = profile?.name === DEMO_PROFILE;
  async function launchDemo(event) {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await api("POST", "/api/demo/start", {});
      if (life.ended) return;
      if (!result.ok) return failed(result);
      const profiles = await api("GET", "/api/profiles");
      if (life.ended) return;
      if (!profiles.ok) return failed(profiles);
      profilesInWorkspace = profiles.data;
      route(result.data.name);
    } finally {
      button.disabled = false;
    }
  }
  const demoButton = () => h("button", { type: "button", onclick: launchDemo }, "体验本地演示");
  if (!profile) {
    main.append(h("section", { class: "journey landing" },
      h("p", { class: "eyebrow" }, "DEVTEST · 本地质量测试"),
      h("h1", {}, "让失败可控，让重试可验证"),
      h("p", {}, "连接应用，观察一次请求，再用它创建重试规则。无需修改应用代码。"),
      h("ol", { class: "journey-steps" }, ["连接应用", "从请求创建规则", "比较预期和实际"].map((label) => h("li", {}, label))),
      h("div", { class: "bar" }, h("a", { class: "action-link", href: "#/profiles" }, "新建配置"), demoButton()),
      h("p", { class: "muted" }, "演示仅使用内置的模拟订单，不会向你的应用发送请求。"),
    ));
    return;
  }
  const filter = { profile: profile.name, rule: "", status: "" };
  let run = upgradeRun(currentRun(profile.name));
  let runOnly = Boolean(run);
  let verdict = null;
  // Shown instead of the next-request forecast when the scene's rule is not what the
  // sentence says: the forecast would be wrong.
  let ruleNote = "";
  let draft = false;
  let pending = false;
  let sending = false;
  let counter = null;
  let rows = []; // newest first
  let paused = false;
  let held = []; // arrived while paused, oldest first
  let loading = null; // entries that arrive while the table reloads
  const expanded = new Set();

  const body = h("tbody");
  const pauseButton = h("button", { type: "button", onclick: () => setPaused(!paused) });
  const ruleInput = h("input", { class: "small", placeholder: "规则", onchange: (e) => ((filter.rule = e.target.value.trim()), reload()) });
  const statusInput = h("input", { class: "small", placeholder: "状态", onchange: (e) => ((filter.status = e.target.value.trim()), reload()) });

  // The counter panel: its picker and buttons stay put; only the table is redrawn.
  let counterProfile = "";
  const resetAll = h("button", { disabled: true, onclick: () => reset({}) }, "全部重置");
  const counterTable = h("div");
  const counters = h("details", { class: "advanced-journal" }, h("summary", {}, "高级 · 筛选与计数"),
    h("div", { class: "bar" }, ruleInput, statusInput, pauseButton),
    h("aside", { class: "counters" }, h("header", { class: "bar" }, h("h2", {}, "规则计数"), spacer(), resetAll), counterTable));
  const recipe = h("div");
  const summary = h("section", { class: "run-summary", "aria-live": "polite" });
  const empty = h("p", { class: "journal-empty muted" });
  const intro = h("section", { class: "journey" },
    h("p", { class: "eyebrow" }, demo ? "演示数据 · 模拟订单" : "本地质量测试"),
    h("h1", {}, "重试测试"),
    h("p", {}, demo ? "先发送一条模拟订单请求，再从记录创建规则。" : "先让应用通过代理发出一次请求，再从记录创建规则。"),
    h("ol", { class: "journey-steps" }, ["观察请求", "从请求创建规则", "验证重试结果"].map((label) => h("li", {}, label))),
    h("div", { class: "bar" }, demo ? sendButton() : h("a", { class: "action-link", href: "#/profiles" }, "连接应用"),
      h("button", { type: "button", onclick: () => showRecipe() }, "手动配置场景"), demo ? null : demoButton()));
  const switchHistory = h("button", { type: "button", hidden: !run, onclick: () => {
    runOnly = !runOnly;
    if (runOnly) filter.rule = ruleInput.value = filter.status = statusInput.value = "";
    expanded.clear();
    reload();
  } });

  main.append(
    intro,
    recipe,
    summary,
    h(
      "section",
      { class: "journal-card" },
      h("header", { class: "bar journal-heading" }, h("h2", {}, "请求记录"), spacer(), switchHistory),
      h(
        "div",
        { class: "table-box" },
        h("table", { class: "requests" }, h("thead", {}, h("tr", {}, ["时间", "方法", "请求路径", "注入", "状态", "耗时", "操作"].map((t) => h("th", {}, t)))), body),
        empty,
      ),
      counters,
    ),
  );

  life.dirty = () => draft && !pending;

  function sendButton() {
    return h("button", { type: "button", class: "primary", disabled: sending || pending, onclick: async (event) => {
      const button = event.currentTarget;
      if (sending || pending) return;
      sending = button.disabled = true;
      try {
        if (!counterProfile) {
          const ready = await api("POST", "/api/demo/start", {});
          if (life.ended) return;
          if (!ready.ok) return failed(ready);
        }
        const result = await api("POST", "/api/demo/send", {});
        if (life.ended) return;
        if (!result.ok) return failed(result);
        await reload();
        await refreshCounters();
      } finally {
        sending = button.disabled = false;
        if (!life.ended) renderRun();
      }
    } }, "发送测试请求");
  }

  // The sentence (spec §8.2): "METHOD path: <when> <fault>, then pass through".
  function showRecipe(entry = null, existing = null) {
    const rulesets = demo ? profile.rulesets.filter((name) => name === DEMO_PROFILE) : profile.rulesets;
    if (!rulesets.length) return notice("这个代理没有规则列表。请在代理页的「编辑 YAML」里添加 rulesets。");
    const scene = existing
      ? structuredClone({ ...existing, steps: existing.steps })
      : { method: demo ? "GET" : entry?.method ?? "GET", path: demo ? DEMO_PATH : entry ? httpURL(entry.url)?.pathname || "" : "",
          prefix: false, mode: "first", n: 2, steps: [{ fault: "status", value: 503, times: 2 }], recovered: 200, set: rulesets[0] };
    const path = h("input", { required: true, name: "path", readonly: demo, value: scene.path, placeholder: "/v1/orders", "aria-label": "请求路径" });
    const method = h("input", { required: true, name: "method", readonly: demo, value: scene.method, "aria-label": "请求方法" });
    const prefix = h("input", { type: "checkbox", name: "prefix", checked: scene.prefix, disabled: demo });
    const set = select(rulesets, existing?.set ?? rulesets[0], () => {}, { name: "set", disabled: Boolean(existing), "aria-label": "规则列表" });
    const number = (name, label, value, spec) => h("input", {
      name, type: "number", required: true, value, min: spec.min, max: spec.max, step: spec.integer ? 1 : "any", "aria-label": label, class: "small",
    });
    const recovered = number("recovered", "预期上游状态码", scene.recovered, { min: 100, max: 599, integer: true });
    const sentence = h("div", { class: "recipe-sentence" });
    const submit = h("button", { type: "submit", class: "primary" }, "保存规则并开始本轮");
    const cancel = h("button", { type: "button", onclick: () => { draft = false; recipe.replaceChildren(); } }, "取消");

    // A step's fault and its one value: a fault change keeps nothing but the new default.
    function faultControls(step, i) {
      const f = FAULTS[step.fault];
      const kind = select(Object.entries(FAULTS).map(([key, x]) => [key, x.label]), step.fault, (fault) => {
        step.fault = fault;
        step.value = FAULTS[fault].param?.def ?? null;
        drawSentence();
      }, { name: `fault-${i}`, "aria-label": "故障" });
      if (!f.param) return [kind];
      if (f.choices) {
        return [kind, select(f.choices, step.value, (v) => (step.value = v), { name: `value-${i}`, "aria-label": "故障内容" })];
      }
      const value = number(`value-${i}`, f.param.label, step.value, f.param);
      value.addEventListener("input", (e) => (step.value = Number(e.target.value)));
      return [kind, value, f.param.unit || null].filter((x) => x != null);
    }

    function drawSentence() {
      const mode = MODES[scene.mode];
      const pick = select(Object.entries(MODES).map(([key, x]) => [key, x.label]), scene.mode, (value) => {
        scene.mode = value;
        scene.n = MODES[value].n?.def ?? scene.n;
        if (value === "first") scene.steps[0].times = scene.n;
        else scene.steps = [{ ...scene.steps[0], times: 1 }];
        drawSentence();
      }, { name: "mode", "aria-label": "什么时候" });
      const parts = [pick];
      if (mode.n) {
        const n = number("n", "次数或时长", scene.mode === "first" ? scene.steps[0].times : scene.n, { ...mode.n, integer: scene.mode !== "window" });
        n.addEventListener("input", (e) => {
          scene.n = Number(e.target.value);
          if (scene.mode === "first") scene.steps[0].times = scene.n;
        });
        parts.push(n, mode.n.unit);
      }
      const rows = [h("div", { class: "recipe-step" }, ...parts, ...faultControls(scene.steps[0], 0))];
      if (scene.mode === "first") {
        scene.steps.slice(1).forEach((step, k) => {
          const i = k + 1;
          const times = number(`times-${i}`, "次数", step.times, { min: 1, max: 99, integer: true });
          times.addEventListener("input", (e) => (step.times = Number(e.target.value)));
          rows.push(h("div", { class: "recipe-step" }, "然后", times, "次", ...faultControls(step, i),
            h("button", { type: "button", class: "icon x", title: "删除这一步", onclick: () => { scene.steps.splice(i, 1); drawSentence(); } }, "×")));
        });
        if (scene.steps.length < MAX_STEPS) {
          rows.push(h("button", { type: "button", class: "link", onclick: () => {
            scene.steps.push({ fault: "timeout", value: FAULTS.timeout.param.def, times: 1 });
            drawSentence();
          } }, "+ 再加一步"));
        }
      }
      rows.push(h("div", { class: "recipe-step" }, "放行的请求预期上游返回", recovered, "。"));
      replace(sentence, ...rows);
    }
    drawSentence();

    draft = true;
    recipe.replaceChildren(h("form", { class: "panel recipe", onsubmit: async (event) => {
      event.preventDefault();
      if (pending) return;
      const values = { ...scene, path: path.value.trim(), method: method.value.trim().toUpperCase(), prefix: prefix.checked, set: set.value, recovered: Number(recovered.value) };
      const inRange = (value, spec) => typeof value === "number" && Number.isFinite(value) && value >= spec.min && value <= spec.max && (!spec.integer || Number.isInteger(value));
      const stepsOk = values.steps.every((step) => {
        const f = FAULTS[step.fault];
        const valueOk = !f.param || (f.choices ? f.choices.some(([key]) => key === step.value) : inRange(step.value, f.param));
        return valueOk && inRange(step.times, { min: 1, max: 99, integer: true });
      });
      const nOk = !MODES[values.mode].n || inRange(values.n, { ...MODES[values.mode].n, integer: values.mode !== "window" });
      if (!/^\/[^?#\s]*$/.test(values.path) || !/^[A-Z][A-Z0-9-]*$/.test(values.method) || values.method === "CONNECT" ||
          !stepsOk || !nOk || !inRange(values.recovered, { min: 100, max: 599, integer: true })) {
        return notice("请检查方法、路径和各个数字：路径以 / 开头，次数为整数，数值在允许范围内。");
      }
      pending = submit.disabled = cancel.disabled = true;
      try {
        const result = await api("GET", `/api/rulesets/${enc(values.set)}`);
        if (life.ended) return;
        if (!result.ok) return failed(result);
        const { data, version, text } = result.data;
        if (!Array.isArray(data?.rules)) return notice("规则列表的 YAML 有错误，请先在规则页修复。");
        if (/(^|\s)#/m.test(text || "") && !confirm("保存会重新生成 YAML 并移除注释，继续？")) return;
        const previous = demo ? { rule: "retry-1" } :
          existing || (run?.set === values.set && run.path === values.path && run.method === values.method ? run : null);
        const i = previous ? data.rules.findIndex((item) => item?.id === previous.rule) : -1;
        // The sentence rewrites only a rule it can say in full; anything refined in the
        // rule editor (conditions, scope, stacked actions) stays as it is.
        if (i >= 0 && !sceneOf(data.rules[i])) {
          if (previous === run) setRuleNote(REFINED);
          return notice(`规则 ${previous.rule} 已在规则页细化，请在规则页调整。`);
        }
        let id = i >= 0 ? previous.rule : "retry-1";
        if (i < 0) {
          let n = 1;
          while (data.rules.some((rule) => rule?.id === id)) id = `retry-${++n}`;
        }
        const rule = { id, ...sceneRule(values) };
        const updated = data.rules.slice();
        // A new scene rule goes first: the first matching terminal rule wins (spec §3.3), so
        // the request just described is answered by it, as the newest stub is in WireMock.
        if (i >= 0) updated[i] = rule;
        else updated.unshift(rule);
        const saved = await api("PUT", `/api/rulesets/${enc(values.set)}`, { data: { ...data, rules: updated }, version });
        if (life.ended) return;
        if (!saved.ok) return failed(saved);
        run = { ...values, n: values.mode === "first" ? values.steps[0].times : values.n, rule: id, since: null };
        rememberRun(profile.name, run);
        ruleNote = "";
        draft = false;
        recipe.replaceChildren();
        if (saved.data.reloaded.some((item) => item.profile === profile.name && !item.ok)) {
          return notice("规则已保存，但代理没能重新加载。请在代理页重启后点「重新开始本轮」。");
        }
        await beginRun();
      } finally {
        pending = submit.disabled = cancel.disabled = false;
        if (!life.ended) render();
      }
    } },
      h("header", { class: "bar" }, h("h2", {}, entry ? "从请求创建规则" : existing ? "修改场景" : "新建场景"),
        spacer(), h("a", { href: `#/rules?set=${enc(set.value)}` }, "在规则页编辑")),
      h("div", { class: "recipe-target" },
        h("label", { class: "field" }, "方法", method), h("label", { class: "field" }, "路径", path),
        h("label", { class: "check" }, prefix, "包括子路径"),
        rulesets.length > 1 ? h("label", { class: "field" }, "规则列表", set) : null),
      sentence,
      h("p", { class: "muted" }, demo ? "此场景只测试内置模拟订单。结果不代表你的应用。" : "只带入方法和路径，不复制请求头和正文。放行时以真实上游的响应为准。"),
      h("div", { class: "bar" }, spacer(), cancel, submit),
    ));
    (demo ? sentence.querySelector("select") : path).focus();
  }

  // The scene's rule as saved: a sentence-sized edit made in the advanced editor updates
  // the scene; a refinement the sentence cannot say marks it advanced.
  let synced = 0;
  async function syncRule() {
    if (!run) return;
    const asked = run;
    const mine = ++synced;
    const result = await api("GET", `/api/rulesets/${enc(asked.set)}`);
    if (life.ended || mine !== synced || run !== asked || !result.ok) return;
    const rules = Array.isArray(result.data.data?.rules) ? result.data.data.rules : [];
    const saved = rules.find((rule) => rule?.id === asked.rule);
    const sentence = sceneOf(saved);
    if (sentence && ["method", "path", "prefix", "mode", "n", "steps"].some((key) => JSON.stringify(sentence[key]) !== JSON.stringify(run[key]))) {
      run = { ...run, ...sentence };
      rememberRun(profile.name, run);
      verdict = null;
      render();
    }
    setRuleNote(sentence ? "" : saved ? REFINED : `规则 ${asked.rule} 已不存在`);
  }

  function setRuleNote(text) {
    if (ruleNote === text) return;
    ruleNote = text;
    renderRun();
  }

  async function beginRun() {
    // Every scope: a rule refined to count per header still starts the round from zero.
    const result = await api("POST", `/api/profiles/${enc(profile.name)}/reset`, { rule: run.rule });
    if (life.ended) return;
    if (!result.ok) {
      if (result.status === 409) return notice("请先在连接页面启动当前配置，再点「开始重测」。");
      return failed(result);
    }
    // The proxy's own time of the reset: on the request log's clock, and no request decided
    // after the reset falls before it. The browser's clock only if a proxy does not say.
    const at = result.data?.at;
    run = { ...run, since: typeof at === "string" && !Number.isNaN(Date.parse(at)) ? at : new Date().toISOString() };
    rememberRun(profile.name, run);
    runOnly = true;
    counter = null;
    verdict = null;
    filter.rule = ruleInput.value = "";
    filter.status = statusInput.value = "";
    expanded.clear();
    setPaused(false);
    await reload();
    refreshCounters();
  }

  function inRun(entry) {
    const pathname = httpURL(entry.url)?.pathname;
    return run?.since && entry.profile === profile.name && entry.method === run.method &&
      (run.prefix ? pathname?.startsWith(run.path) : pathname === run.path) && Date.parse(entry.ts) >= Date.parse(run.since);
  }

  function renderRun() {
    if (!run) return;
    const actual = verdict?.actual.statuses ?? rows.filter(inRun).reverse().map(resultOf).filter((value) => value != null);
    const plan = expectedOf(run);
    const expected = plan ? plan.map((item) => item.expect) : null;
    // A request of this round answered by another rule makes the forecast wrong: one ahead
    // of the scene's rule (an earlier ruleset, or moved up in the rule editor) shadows it,
    // or one after it answers once the scene passes requests through (spec §3.3).
    const other = rows.find((entry) => inRun(entry) && (
      (Array.isArray(entry.shadowed) && entry.shadowed.some((s) => s?.rule === run.rule && s?.ruleset === run.set)) ||
      (entry.rule && entry.rule !== run.rule && TERMINAL_ACTIONS.includes(entry.actions?.[0]))));
    const next = ruleNote || (!run.since ? "启动代理后，点「重新开始本轮」。" : !counterProfile ? "代理没有运行" :
      `下一次请求：${nextOf(run, counter?.count ?? 0)}`);
    const title = verdict ? (verdict.matched ? (demo ? "演示通过" : "本轮通过") : verdict.complete ? "本轮未通过" : "日志不完整") : "本轮进度";
    const check = expected && h("button", { class: demo ? "" : "primary", type: "button", disabled: !run.since || pending || sending, onclick: async () => {
      const checked = run;
      // A path prefix is not something verify filters by: the scene's own rule is.
      const where = checked.prefix ? { rule: checked.rule } : { path: checked.path };
      const result = await api("POST", "/api/verify", { profile: profile.name, ...where, method: checked.method, since: checked.since, count: expected.length, statuses: expected.join(",") });
      if (life.ended || run !== checked) return;
      if (!result.ok) return failed(result);
      verdict = result.data;
      renderRun();
    } }, "检查本轮");
    const restart = h("button", { type: "button", disabled: pending || sending, onclick: async () => {
      pending = true;
      renderRun();
      try { await beginRun(); } finally { pending = false; if (!life.ended) renderRun(); }
    } }, "重新开始本轮");
    const steps = plan
      ? plan.map((item, i) => {
          const seen = actual[i];
          const state = seen == null ? "待发送" : seen === item.expect ? "✓ 符合" : `${resultLabel(seen)} · 不符`;
          return h("li", { class: seen == null ? "muted" : seen === item.expect ? "run-pass" : "bad-text" },
            h("span", {}, `第 ${i + 1} 次`), h("strong", {}, item.label), h("span", {}, state));
        })
      : actual.map((seen, i) => h("li", {}, h("span", {}, `第 ${i + 1} 次`), h("strong", {}, resultLabel(seen))));
    replace(summary,
      h("header", { class: "bar" }, h("div", {},
        h("div", { class: "eyebrow" }, demo ? "演示数据 · 不代表应用验证" : "本轮测试"),
        h("h1", {}, sceneText(run))),
        spacer(), h("button", { type: "button", disabled: pending || sending, onclick: () => showRecipe(null, run) }, "修改场景"), restart),
      h("div", { class: `round-state ${verdict ? verdict.matched ? "run-pass" : "bad-text" : ""}` },
        h("h2", {}, verdict?.matched ? `✓ ${title}` : title),
        h("span", {}, expected ? `${actual.length} / ${expected.length} 次请求` : `${actual.length} 次请求`)),
      expected ? h("div", { class: "run-grid" },
        h("div", {}, h("h3", {}, "预期"), h("strong", { class: "mono" }, expected.map(resultLabel).join(" → "))),
        h("div", {}, h("h3", {}, "实际"), h("strong", { class: "mono" }, actual.map(resultLabel).join(" → ") || (demo ? "等待模拟订单请求" : "等待应用发送请求"))),
      ) : null,
      h("ol", { class: "round-steps" }, steps),
      verdict?.matched ? null : other
        ? h("p", { class: "next-request bad-text" }, `本轮请求被规则 ${other.rule || "?"} 处理 `,
          h("a", { href: `#/rules?set=${enc(run.set)}` }, "调整规则"))
        : h("p", { class: "next-request" }, expected ? next : `${next}。按时间或随机注入，不能逐次预测，所以不做检查。`),
      h("div", { class: "bar run-actions" },
        run.since ? h("span", { class: "muted" }, `本轮开始 ${new Date(run.since).toLocaleTimeString()}`) :
          h("a", { href: "#/profiles" }, "打开代理页"),
        spacer(), demo && run.since && !verdict?.matched ? sendButton() : null,
        verdict?.matched ? null : check),
      h("details", { class: "run-advanced" }, h("summary", {}, "更多"),
        h("div", { class: "bar" }, h("a", { href: `#/rules?set=${enc(run.set)}` }, "在规则页编辑"),
          run.since && expected ? h("a", { href: "#/verify?run=1" }, "自定义检查与命令行") : null,
          demo ? null : demoButton())),
    );
  }

  function setPaused(value) {
    paused = value;
    if (!paused && held.length) {
      add(held);
      held = [];
    }
    pauseButton.textContent = paused ? `继续接收${held.length ? `（${held.length}）` : ""}` : "暂停接收";
    pauseButton.title = paused ? "继续" : "暂停";
  }

  // ``entries`` oldest first; an entry already shown (by id) is skipped.
  function add(entries) {
    const shown = new Set(rows.map((e) => e.id));
    const fresh = entries.filter((e) => !e.id || !shown.has(e.id));
    if (fresh.some(inRun)) verdict = null;
    rows = [...fresh.reverse(), ...rows].slice(0, MAX_ROWS);
    scheduleRender();
  }

  let reloads = 0;
  async function reload() {
    held = [];
    setPaused(paused);
    const query = new URLSearchParams({ limit: "200" });
    for (const [k, v] of Object.entries(filter)) if (v && (!runOnly || k === "profile")) query.set(k, v);
    const asked = query.toString();
    const mine = ++reloads;
    const arrived = (loading = []);
    const result = await api("GET", `/api/requests?${asked}`);
    if (life.ended || mine !== reloads) return;
    loading = null;
    if (!result.ok) return failed(result);
    rows = result.data.slice().reverse();
    add(arrived);
    render();
  }

  let renderTimer = null;
  function scheduleRender() {
    if (renderTimer !== null) return;
    renderTimer = setTimeout(() => {
      renderTimer = null;
      if (!life.ended) render();
    }, 50);
  }
  life.add(() => clearTimeout(renderTimer));

  function render() {
    const visible = runOnly ? rows.filter(inRun) : rows;
    body.replaceChildren(...visible.flatMap((entry, i) => rowOf(entry, i)));
    empty.hidden = Boolean(visible.length);
    empty.textContent = runOnly ? (demo ? "暂无本轮演示记录。" : "暂无本轮记录。请让应用重新执行同一操作。") :
      filter.status || filter.rule ? "没有符合条件的请求。" : "还没有记录。第一条请求出现后，点击「从请求创建规则」。";
    intro.hidden = Boolean(run);
    ruleInput.hidden = statusInput.hidden = pauseButton.hidden = Boolean(runOnly);
    switchHistory.hidden = !run;
    switchHistory.textContent = runOnly ? "查看历史请求" : "只看本轮";
    renderRun();
  }

  // The status column holds only an HTTP status; a request with none says so, and why on hover.
  function statusCell(entry) {
    const result = resultOf(entry);
    if (Number.isInteger(result)) {
      return h("td", { class: `status ${result >= 500 ? "bad" : result >= 400 ? "warn" : "ok"}` }, String(result));
    }
    return h("td", { class: "status bad", title: resultLabel(entry.outcome) }, "无响应");
  }

  function injectedCell(entry) {
    const injected = injectedOf(entry);
    return h("td", { class: `injected k-${injected.kind}`, title: injected.title }, injected.text);
  }

  function rowOf(entry, i) {
    const key = entry.id || `${entry.ts}-${i}`;
    const url = httpURL(entry.url);
    const canCreate = url && (!demo || (url.pathname === DEMO_PATH && entry.method === "GET"));
    const toggle = () => {
      const selected = expanded.has(key);
      expanded.clear();
      if (!selected) expanded.add(key);
      render();
    };
    const tr = h(
      "tr",
      { class: expanded.has(key) ? "open" : "", onclick: toggle },
      h("td", { class: "mono" }, shortTime(entry.ts)),
      h("td", { class: "mono" }, entry.method || ""),
      h("td", { class: "url mono", title: entry.url || "" }, url ? url.pathname + url.search : entry.url || ""),
      injectedCell(entry),
      statusCell(entry),
      h("td", { class: "num" }, entry.duration_ms !== undefined ? `${entry.duration_ms} ms` : ""),
      h("td", { class: "journal-actions" },
        h("button", { type: "button", "aria-expanded": String(expanded.has(key)), onclick: (event) => {
          event.stopPropagation();
          toggle();
        } }, "详情"),
        canCreate && !runOnly ? h("button", { type: "button", class: "create-from", onclick: (event) => {
          event.stopPropagation();
          showRecipe(entry);
        } }, "从请求创建规则") : null),
    );
    if (!expanded.has(key)) return [tr];
    const headers = (list) => (Array.isArray(list) ? list : []).map(([k, v]) => `${k}: ${v}`).join("\n");
    const section = (title, head, payload) =>
      h("div", { class: "msg" }, h("h3", {}, title), head ? h("pre", { class: "code" }, head) : null, payload ? h("pre", { class: "code body" }, payload) : null);
    return [
      tr,
      h(
        "tr",
        { class: "details" },
        h(
          "td",
          { colspan: 7 },
          h("div", { class: "bar" },
            h("strong", {}, "请求详情"), spacer(),
            h("code", {}, entry.url || ""),
            canCreate && runOnly ? h("button", { type: "button", onclick: () => showRecipe(entry) }, "从请求创建规则") : null,
          ),
          h(
            "div",
            { class: "msgs" },
            section("请求", headers(entry.req_headers), entry.req_body),
            section(entry.upstream_called ? `响应（上游 ${entry.upstream_status ?? ""}）` : "响应", headers(entry.resp_headers), entry.resp_body || entry.error),
            Array.isArray(entry.hits) && entry.hits.length
              ? section("规则", entry.hits.map(hitText).join("\n"), null)
              : null,
          ),
        ),
      ),
    ];
  }

  let namesAsked = 0;
  async function loadNames() {
    const mine = ++namesAsked;
    const result = await api("GET", "/api/profiles");
    if (life.ended || mine !== namesAsked || !result.ok) return;
    const running = result.data.some((p) => p.name === profile.name && p.status.state === "running");
    if (!running && counterProfile) {
      counterTable.replaceChildren();
    }
    counterProfile = running ? profile.name : "";
    renderRun();
    refreshCounters();
  }

  let countersAsked = 0;
  async function refreshCounters() {
    const mine = ++countersAsked;
    const asked = counterProfile;
    if (!asked) {
      resetAll.disabled = true;
      counterTable.replaceChildren();
      return;
    }
    const result = await api("GET", `/api/profiles/${enc(asked)}/state`);
    if (life.ended || mine !== countersAsked || asked !== counterProfile) return;
    const list = result.ok && Array.isArray(result.data.counters) ? result.data.counters : [];
    const next = list.find((entry) => entry.rule === run?.rule && entry.scope === "global") || null;
    if (counter?.count !== next?.count) {
      counter = next;
      renderRun();
    }
    resetAll.disabled = !list.length;
    counterTable.replaceChildren(
      result.ok
        ? h(
            "table",
            { class: "counters-table" },
            h("thead", {}, h("tr", {}, ["规则", "scope", "次数", "下一次", ""].map((t) => h("th", {}, t)))),
            h(
              "tbody",
              {},
              list.map((c) =>
                h(
                  "tr",
                  {},
                  h("td", {}, c.rule),
                  h("td", { class: "mono", title: c.scope }, c.scope),
                  h("td", { class: "num" }, c.count),
                  h("td", {}, nextText(c.next)),
                  h("td", {}, h("button", { type: "button", onclick: () => reset({ rule: c.rule, scope: c.scope }) }, "重置")),
                ),
              ),
            ),
          )
        : h("div", { class: "bad-text" }, (result.data && result.data.error) || ""),
    );
  }

  function nextText(next) {
    if (!next) return "";
    if (next.outcome === "triggered") return next.actions.join(" + ") || "—";
    return next.outcome;
  }

  async function reset(which) {
    const result = await api("POST", `/api/profiles/${enc(counterProfile)}/reset`, which);
    if (life.ended) return;
    if (!result.ok) return failed(result);
    refreshCounters();
  }

  life.source(`/api/events?profile=${enc(profile.name)}`, {
    request: (data) => {
      let entry;
      try {
        entry = JSON.parse(data);
      } catch {
        return;
      }
      if (!entry || typeof entry !== "object" || !entryMatches(entry, runOnly ? { profile: profile.name } : filter)) return;
      if (loading) loading.push(entry);
      else if (paused) {
        held = [...held, entry].slice(-MAX_ROWS);
        setPaused(true);
      } else add([entry]);
    },
    status: () => loadNames(),
  });
  life.every(2000, refreshCounters);
  setPaused(false);
  await loadNames();
  await reload();
  await syncRule();
}

// The page to go to when a page needs a profile and there is none.
function noProfiles(main) {
  main.append(h("div", { class: "empty" }, h("button", { class: "primary big", onclick: () => (location.hash = "#/profiles") }, "新建配置")));
}

// ---------------------------------------------------------------- 验收 (verify)

async function verifyPage(main, life) {
  const profile = life.profile?.name;
  const runContext = profile && life.query.has("run") ? currentRun(profile) : null;
  const runPlan = runContext ? expectedOf(runContext) : null;
  main.append(h("header", { class: "bar" }, h("h1", {}, "验收")));
  if (!profile) return noProfiles(main);
  const field = (name, label, props = {}) => h("label", { class: "field" }, h("span", {}, label), h("input", { name, ...props }));
  const result = h("div");
  const form = h(
    "form",
    { class: "panel verify", onsubmit: run },
    h("div", { class: "field" }, h("span", {}, "配置"), h("strong", {}, profile)),
    field("count", "次数", { type: "number", min: 0, value: runPlan ? runPlan.length : "" }),
    field("statuses", "状态序列", { placeholder: "503,503,200", value: runPlan ? runPlan.map((item) => item.expect).join(",") : "" }),
    field("min_interval", "最小间隔（秒）", { type: "number", min: 0, step: "any" }),
    field("since", "起点", { placeholder: "2026-12-12T03:00Z", value: runContext?.since || "" }),
    field("rule", "规则", { value: runContext?.prefix ? runContext.rule : "" }),
    field("scope", "scope", { placeholder: "global" }),
    field("method", "方法", { value: runContext?.method || "" }),
    field("path", "路径", { placeholder: "/orders", value: runContext && !runContext.prefix ? runContext.path : "" }),
    h("div", { class: "bar" }, spacer(), h("button", { class: "primary", type: "submit" }, "验收")),
  );
  main.append(form, result);

  async function run(event) {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form));
    const body = { profile };
    if (values.count !== "") body.count = Number(values.count);
    if (values.statuses.trim()) body.statuses = statusList(values.statuses);
    if (values.min_interval !== "") body.min_interval = Number(values.min_interval);
    for (const key of ["since", "rule", "scope", "method", "path"]) if (values[key].trim()) body[key] = values[key].trim();
    const response = await api("POST", "/api/verify", body);
    if (life.ended) return;
    if (!response.ok) return failed(response);
    const r = response.data;
    result.replaceChildren(
      h(
        "div",
        { class: `panel verdict ${r.matched ? "ok" : "bad"}` },
        h("div", { class: "big" }, r.matched ? "✓ 通过" : r.complete ? "✗ 未通过" : "✗ 日志不完整"),
        r.failures.length ? h("div", {}, `不符：${r.failures.join("、")}`) : null,
        r.incomplete_reasons.length ? h("div", { class: "warn-text" }, r.incomplete_reasons.join("、")) : null,
        h(
          "dl",
          {},
          h("dt", {}, "次数"),
          h("dd", { class: "mono" }, r.actual.count),
          h("dt", {}, "状态"),
          h("dd", { class: "mono" }, r.actual.statuses.join(", ")),
          h("dt", {}, "间隔"),
          h("dd", { class: "mono" }, r.actual.intervals_seconds.join(", ")),
        ),
        h("div", { class: "command" }, h("code", {}, r.command), copyButton(() => r.command)),
      ),
    );
  }
}

// ---------------------------------------------------------------- 日志 (logs)

const LIVE = ["requests.log", "mitmdump.log", "mitmdump.out"];
const MAX_LINES = 2000;

async function logsPage(main, life) {
  const profiles = await api("GET", "/api/profiles");
  if (life.ended) return;
  const names = profiles.ok ? profiles.data.map((p) => p.name) : [];
  if (!names.length) {
    main.append(h("header", { class: "bar" }, h("h1", {}, "日志")));
    return noProfiles(main);
  }
  let profile = names[0];
  let file = "requests.log";
  let following = true;
  let follower = null;
  let lines = [];
  let found = null; // search results, shown in place of the tail
  let generation = 0;

  const view = h("pre", { class: "log mono" });
  const tabs = h("div", { class: "segmented" });
  const followButton = h("button", { class: "icon", onclick: () => setFollow(!following) });
  const search = h("input", { type: "search", placeholder: "搜索", class: "small", onchange: (e) => find(e.target.value) });
  const history = h("div", { class: "history" });
  main.append(
    h("header", { class: "bar" }, h("h1", {}, "日志"), select(names, profile, (v) => ((profile = v), open())), tabs, spacer(), search, followButton),
    view,
    history,
  );

  function setFollow(on) {
    following = on;
    followButton.textContent = on ? "⏸" : "▶";
    followButton.title = on ? "暂停" : "跟随";
    if (on) draw();
  }

  async function open() {
    const mine = ++generation;
    if (follower) follower.close();
    follower = null;
    found = null;
    search.value = "";
    lines = [];
    view.replaceChildren();
    const listed = await api("GET", `/api/logs/${enc(profile)}`);
    if (life.ended || mine !== generation) return;
    const files = listed.ok ? listed.data : [];
    tabs.replaceChildren(
      ...LIVE.filter((f) => files.some((x) => x.name === f)).map((f) => h("button", { class: f === file ? "on" : "", onclick: () => ((file = f), open()) }, f)),
    );
    history.replaceChildren(
      h("h2", {}, "文件"),
      h(
        "table",
        {},
        h(
          "tbody",
          {},
          files.map((f) =>
            h("tr", {}, h("td", { class: "mono" }, f.name), h("td", { class: "num" }, bytes(f.size)), h("td", { class: "muted" }, new Date(f.modified * 1000).toLocaleString()), h("td", {}, h("a", { href: `/api/logs/${enc(profile)}/${enc(f.name)}?download=1` }, "下载"))),
          ),
        ),
      ),
    );
    if (!files.some((x) => x.name === file)) return;
    // Follow first, then read the tail: lines written in between come twice, not never.
    let streamed = [];
    const source = life.source(`/api/logs/${enc(profile)}/${enc(file)}/follow`, {
      line: (data) => {
        if (mine !== generation) return;
        if (streamed) streamed.push(data);
        else push([data]);
      },
    });
    follower = source;
    const result = await api("GET", `/api/logs/${enc(profile)}/${enc(file)}`);
    if (life.ended || mine !== generation) return;
    if (!result.ok) return failed(result);
    lines = result.data.lines.slice(-MAX_LINES);
    const early = streamed;
    streamed = null;
    push(early.slice(overlap(lines, early)));
    draw();
  }

  function push(more) {
    if (!more.length) return;
    lines.push(...more);
    if (lines.length > MAX_LINES) lines.splice(0, lines.length - MAX_LINES);
    if (following && !found) draw();
  }

  function draw() {
    view.textContent = (found || lines).join("\n");
    if (following && !found) view.scrollTop = view.scrollHeight;
  }

  let finds = 0;
  async function find(text) {
    const q = text.trim();
    const asked = ++finds;
    if (!q) {
      found = null;
      return draw();
    }
    const mine = generation;
    const result = await api("GET", `/api/logs/${enc(profile)}/${enc(file)}?q=${enc(q)}`);
    if (life.ended || mine !== generation || asked !== finds) return;
    if (!result.ok) return failed(result);
    found = result.data.lines.length ? result.data.lines : ["—"];
    draw();
  }

  setFollow(true);
  await open();
}

// ---------------------------------------------------------------- navigation

const PAGES = {
  profiles: ["配置", profilesPage],
  rules: ["规则", rulesPage],
  snippets: ["片段库", snippetsPage],
  scripts: ["脚本", scriptsPage],
  requests: ["请求", requestsPage],
  verify: ["验收", verifyPage],
  logs: ["日志", logsPage],
};

let life = null;
let shownHash = "";

function route(switchTo) {
  const [name, search] = location.hash.replace(/^#\/?/, "").split("?", 2);
  if (life?.dirty() && !confirm("有未保存的修改，确定离开？")) {
    history.replaceState(null, "", shownHash || "#/profiles");
    return false;
  }
  if (typeof switchTo === "string") {
    selectedProfile = switchTo;
    setWorkspaceProfiles(profilesInWorkspace);
  }
  const page = PAGES[name] ? name : "requests";
  shownHash = `#/${page}${search ? `?${search}` : ""}`;
  life && life.end();
  life = new Life();
  life.profile = profilesInWorkspace.find((p) => p.name === selectedProfile);
  life.query = new URLSearchParams(search);
  for (const link of document.querySelectorAll("nav a")) link.classList.toggle("active", link.dataset.page === page);
  document.querySelector("nav details").open = !PRIMARY_PAGES.includes(page);
  // Each page draws into its own element, so a page still loading when it is left draws
  // into an element no longer on screen.
  const root = h("div", { class: `page page-${page}` });
  document.getElementById("main").replaceChildren(root);
  const current = life;
  PAGES[page][1](root, life).catch((error) => current.ended || notice(String(error)));
  return true;
}

const PRIMARY_PAGES = ["requests", "profiles"];

async function start() {
  const nav = document.getElementById("nav");
  const link = (key) => h("a", { href: `#/${key}`, "data-page": key }, PAGES[key][0]);
  nav.replaceChildren(...PRIMARY_PAGES.map(link), h("details", {}, h("summary", {}, "高级"),
    Object.keys(PAGES).filter((key) => !PRIMARY_PAGES.includes(key)).map(link)));
  const profiles = await api("GET", "/api/profiles");
  setWorkspaceProfiles(profiles.ok ? profiles.data : []);
  window.addEventListener("hashchange", () => route());
  window.addEventListener("beforeunload", (e) => {
    if (life && life.dirty()) e.preventDefault();
  });
  route();
}

start();
