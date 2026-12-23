// Pure helpers for the UI: no DOM, so they run under node's test runner too.

import { t } from "./i18n.js";

// A form field holds text. Numbers, booleans, null and JSON lists or mappings become
// values; anything else stays a string (as YAML would read most of it).
export function parseValue(text) {
  const t = text.trim();
  if (t === "") return "";
  if (t === "true") return true;
  if (t === "false") return false;
  if (t === "null") return null;
  if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t);
  if (/^[[{"]/.test(t)) {
    try {
      return JSON.parse(t);
    } catch {
      return text;
    }
  }
  return text;
}

export function formatValue(value) {
  if (typeof value === "string") {
    // A string that would read back as something else is shown quoted.
    const back = parseValue(value);
    return back === value ? value : JSON.stringify(value);
  }
  if (value === undefined) return "";
  return JSON.stringify(value);
}

// "rules.0.sequence.1" for a problem's path list.
export function pathKey(path) {
  return path.map(String).join(".");
}

export function escapePath(path) {
  return path.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

const isMapping = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);

// ---------------------------------------------------------------- scenes (spec §8.2)
// The request page's sentence: "METHOD path: <when> <fault>, then pass through". A scene is
// {method, path, prefix, mode, n, steps: [{fault, value, times}], recovered}; ``n`` and a
// step's ``times`` are used only where the mode has them.

// Faults the sentence offers. ``step`` builds the rule's action from the fault's one value,
// ``value`` reads it back (undefined: not this fault), and ``expect`` is the result a client
// sees (null: the upstream's own status, for faults that change a real response).
export const FAULTS = {
  status: {
    label: t("返回状态码"),
    param: { label: t("状态码"), def: 503, min: 200, max: 599, integer: true },
    step: (v) => ({ action: "respond", status: v }),
    value: (a) => (a.action === "respond" && Object.keys(a).length === 2 && Number.isInteger(a.status) ? a.status : undefined),
    expect: (v) => v,
    text: (v) => t("返回 {0}", v),
  },
  timeout: {
    label: t("超时"),
    param: { label: t("挂起"), def: 30, min: 0.1, max: 3600, unit: t("秒") },
    step: (v) => ({ action: "timeout", seconds: v }),
    value: (a) => (a.action === "timeout" && Object.keys(a).length === 2 && typeof a.seconds === "number" ? a.seconds : undefined),
    expect: () => "timeout",
    text: (v) => t("挂起 {0} 秒后超时", v),
  },
  disconnect: {
    label: t("断开连接"),
    step: () => ({ action: "disconnect", mode: "reset" }),
    value: (a) => (a.action === "disconnect" && Object.keys(a).length === 2 && a.mode === "reset" ? null : undefined),
    expect: () => "reset",
    text: () => t("断开连接"),
  },
  delay: {
    label: t("慢响应"),
    param: { label: t("先等"), def: 3, min: 0.1, max: 3600, unit: t("秒") },
    step: (v) => ({ action: "delay_before", seconds: v }),
    value: (a) => (a.action === "delay_before" && Object.keys(a).length === 2 && typeof a.seconds === "number" ? a.seconds : undefined),
    expect: () => null,
    text: (v) => t("先等 {0} 秒再转发", v),
  },
  slow_body: {
    label: t("很慢地发送正文"),
    param: { label: t("每秒"), def: 1024, min: 1, max: 1_000_000_000, unit: t("字节"), integer: true },
    step: (v) => ({ action: "slow_body", bytes_per_second: v }),
    value: (a) => (a.action === "slow_body" && Object.keys(a).length === 2 && Number.isInteger(a.bytes_per_second) ? a.bytes_per_second : undefined),
    expect: () => null,
    text: (v) => t("每秒只发 {0} 字节正文", v),
  },
  truncate: {
    label: t("只发一半正文"),
    step: () => ({ action: "truncate", after_percent: 50 }),
    value: (a) => (a.action === "truncate" && Object.keys(a).length === 2 && a.after_percent === 50 ? null : undefined),
    expect: () => null,
    text: () => t("只发一半正文后断开"),
  },
  malform: {
    label: t("坏数据"),
    choices: [["invalid_json", t("坏 JSON")], ["empty", t("空正文")], ["wrong_content_type", t("返回 HTML")]],
    param: { def: "invalid_json" },
    step: (v) => ({ action: "malform", kind: v }),
    value: (a) => (a.action === "malform" && Object.keys(a).length === 2 && ["invalid_json", "empty", "wrong_content_type"].includes(a.kind) ? a.kind : undefined),
    expect: () => null,
    text: (v) => ({ invalid_json: t("返回坏 JSON"), empty: t("返回空正文"), wrong_content_type: t("返回 HTML 代替 JSON") })[v],
  },
  redirect: {
    label: t("循环重定向"),
    step: () => ({ action: "redirect", loop: true }),
    value: (a) => (a.action === "redirect" && Object.keys(a).length === 2 && a.loop === true ? null : undefined),
    expect: () => 302,
    text: () => t("重定向回自己（循环）"),
  },
};

// When the fault happens. ``n`` is the mode's one number (absent for "always").
export const MODES = {
  first: { label: t("前 N 次"), n: { def: 2, min: 1, max: 99, unit: t("次") } },
  from: { label: t("从第 N 次起"), n: { def: 3, min: 2, max: 99, unit: t("次") } },
  every: { label: t("每 N 次一次"), n: { def: 3, min: 2, max: 99, unit: t("次") } },
  window: { label: t("持续 N 秒"), n: { def: 30, min: 1, max: 3600, unit: t("秒") } },
  always: { label: t("每次") },
  random: { label: t("随机 N%"), n: { def: 25, min: 1, max: 99, unit: "%" } },
};

export const MAX_STEPS = 3;

// Usage examples on the requests page: a scene to put in the sentence, how many requests to
// send, and what each one should show. ``exampleCommand`` writes the curl to send them.
export const EXAMPLES = [
  {
    id: "retry",
    title: t("重试：前 2 次返回 503，第 3 次放行"),
    scene: { mode: "first", n: 2, steps: [{ fault: "status", value: 503, times: 2 }] },
    runs: 3,
    expect: [t("第 1、2 次：503"), t("第 3 次：上游的正常响应（如 200）")],
  },
  {
    id: "slow",
    title: t("慢响应：每次先等 3 秒再转发"),
    scene: { mode: "always", n: 2, steps: [{ fault: "delay", value: 3, times: 1 }] },
    runs: 3,
    timed: true,
    expect: [t("每次：200，耗时 3 秒多一点")],
  },
  {
    id: "timeout",
    title: t("超时后放行：第 1 次挂起 5 秒后断开，之后放行"),
    scene: { mode: "first", n: 1, steps: [{ fault: "timeout", value: 5, times: 1 }] },
    runs: 2,
    timed: true,
    maxTime: 15,
    expect: [t("第 1 次：约 5 秒后 curl 报 Empty reply from server，状态显示 000"), t("第 2 次：200")],
  },
];

// The curl for an example against a profile's mode ({port, reverse} or {port, forward}).
export function exampleCommand(example, mode, path) {
  const proxy = `http://127.0.0.1:${mode?.port ?? 18000}`;
  const target = mode && "forward" in mode ? `-x ${proxy} http://httpbin.org${path}` : `${proxy}${path}`;
  const format = example.timed ? '"%{http_code} %{time_total}s\\n"' : '"%{http_code}\\n"';
  const limit = example.maxTime ? ` --max-time ${example.maxTime}` : "";
  const one = `curl -sS -o /dev/null${limit} -w ${format} ${target}`;
  if (example.runs < 2) return one;
  const range = Array.from({ length: example.runs }, (_, i) => i + 1).join(" ");
  return `for i in ${range}; do ${one}; done`;
}

function faultOf(action) {
  if (!isMapping(action)) return null;
  for (const [fault, f] of Object.entries(FAULTS)) {
    const value = f.value(action);
    if (value !== undefined) return { fault, value };
  }
  return null;
}

export function stepOf(step) {
  return { ...FAULTS[step.fault].step(step.value) };
}

// How a match condition picks paths: {kind: "any" | "exact" | "prefix" | "glob" | "regex",
// path} from ``path`` (a glob) or ``path_regex``; a regex that only escapes a literal path, or
// adds .* to one, reads as exact or prefix. Null when the condition holds anything else.
export function pathOf(condition) {
  if (!isMapping(condition)) return null;
  const { path, path_regex, ...rest } = condition;
  if (Object.keys(rest).length) return null;
  if (path === undefined && path_regex === undefined) return { kind: "any", path: "" };
  if (typeof path === "string" && path_regex === undefined) {
    const star = path.indexOf("*");
    if (star === -1) return { kind: "exact", path };
    if (star === path.length - 1) return { kind: "prefix", path: path.slice(0, -1) };
    return { kind: "glob", path };
  }
  if (typeof path_regex !== "string" || path !== undefined) return null;
  let body = path_regex;
  let prefix = false;
  if (body.endsWith(".*") && !body.endsWith("\\.*")) {
    prefix = true;
    body = body.slice(0, -2);
  }
  const literal = body.replace(/\\(.)/g, "$1");
  if (escapePath(literal) === body && literal.startsWith("/")) return { kind: prefix ? "prefix" : "exact", path: literal };
  return { kind: "regex", path: path_regex };
}

// The rule the sentence saves (without its id).
export function sceneRule(scene) {
  // A path glob reads plainly on the rules page; a path holding a literal * needs a regex.
  const where = scene.path.includes("*")
    ? { path_regex: escapePath(scene.path) + (scene.prefix ? ".*" : "") }
    : { path: scene.path + (scene.prefix ? "*" : "") };
  const rule = { match: { methods: [scene.method], ...where } };
  if (scene.mode === "first") {
    rule.sequence = scene.steps.map((step) => ({ ...stepOf(step), repeat: step.times }));
    rule.after_sequence = "passthrough";
    return rule;
  }
  const trigger = {
    from: { start_at: scene.n },
    every: { every_nth: scene.n },
    window: { window: { fail_for: scene.n } },
    random: { probability: scene.n / 100 },
    always: null,
  }[scene.mode];
  if (trigger) rule.trigger = trigger;
  rule.sequence = [stepOf(scene.steps[0])];
  rule.after_sequence = "repeat_last";
  return rule;
}

// The scene a rule says, when the sentence can say all of it; else null, and the sentence
// never rewrites the rule (it was refined in the rule editor).
export function sceneOf(rule) {
  if (!isMapping(rule)) return null;
  const { id, match, sequence, trigger, after_sequence = "passthrough", enabled = true, ...rest } = rule;
  if (typeof id !== "string" || Object.keys(rest).length || enabled !== true) return null;
  if (!isMapping(match)) return null;
  const { methods, ...conditions } = match;
  if (!Array.isArray(methods) || methods.length !== 1 || typeof methods[0] !== "string") return null;
  const where = pathOf(conditions);
  if (!where || (where.kind !== "exact" && where.kind !== "prefix")) return null;
  const { path } = where;
  const prefix = where.kind === "prefix";
  if (!Array.isArray(sequence) || sequence.length < 1) return null;
  const steps = [];
  for (const item of sequence) {
    if (!isMapping(item)) return null;
    const { repeat = 1, ...action } = item;
    if (!Number.isInteger(repeat) || repeat < 1) return null;
    const found = faultOf(action);
    if (!found) return null;
    steps.push({ ...found, times: repeat });
  }
  const scene = { method: methods[0], path, prefix, steps };
  if (after_sequence === "passthrough" && trigger === undefined) {
    if (steps.length > MAX_STEPS) return null;
    return { ...scene, mode: "first", n: steps[0].times };
  }
  if (after_sequence !== "repeat_last" || steps.length !== 1 || steps[0].times !== 1) return null;
  if (trigger === undefined) return { ...scene, mode: "always" };
  if (!isMapping(trigger) || Object.keys(trigger).length !== 1) return null;
  const [[key, value]] = Object.entries(trigger);
  if (key === "start_at" && Number.isInteger(value) && value >= 2) return { ...scene, mode: "from", n: value };
  if (key === "every_nth" && Number.isInteger(value) && value >= 2) return { ...scene, mode: "every", n: value };
  if (key === "probability" && typeof value === "number" && value > 0 && value < 1) {
    return { ...scene, mode: "random", n: Math.round(value * 100) };
  }
  if (key === "window" && isMapping(value) && Object.keys(value).length === 1 && typeof value.fail_for === "number") {
    return { ...scene, mode: "window", n: value.fail_for };
  }
  return null;
}

// A round remembered by an older page: {times, status} meant "the first n times return status".
export function upgradeRun(run) {
  if (!isMapping(run) || Array.isArray(run.steps)) return run;
  const { times, status, ...rest } = run;
  return { ...rest, prefix: false, mode: "first", n: times, steps: [{ fault: "status", value: status, times }] };
}

// What each request of a round should get, as [{expect, label}]: ``expect`` is a status or an
// outcome (timeout, reset) as verify compares it, ``label`` says it in words. Null when the
// round has no fixed order (a time window or sampling).
export function expectedOf(scene) {
  const fault = (step) => {
    const f = FAULTS[step.fault];
    const expect = f.expect(step.value);
    return { expect: expect ?? scene.recovered, label: f.text(step.value), fault: true };
  };
  const pass = { expect: scene.recovered, label: t("放行"), fault: false };
  if (scene.mode === "first") {
    return [...scene.steps.flatMap((step) => Array(step.times).fill(fault(step))), pass];
  }
  if (scene.mode === "from") return [...Array(scene.n - 1).fill(pass), fault(scene.steps[0]), fault(scene.steps[0])];
  if (scene.mode === "every") return [...Array(scene.n - 1).fill(pass), fault(scene.steps[0])];
  if (scene.mode === "always") return Array(3).fill(fault(scene.steps[0]));
  return null;
}

// What the next request gets after ``count`` requests of this rule (counted from 0).
export function nextOf(scene, count) {
  const list = expectedOf(scene);
  if (scene.mode === "window") return t("{0} 秒内：{1}，之后放行", scene.n, FAULTS[scene.steps[0].fault].text(scene.steps[0].value));
  if (scene.mode === "random") return t("约 {0}% 的请求：{1}", scene.n, FAULTS[scene.steps[0].fault].text(scene.steps[0].value));
  if (scene.mode === "from") return count + 1 >= scene.n ? list[scene.n - 1].label : t("放行");
  if (scene.mode === "every") return (count + 1) % scene.n === 0 ? list[scene.n - 1].label : t("放行");
  if (scene.mode === "always") return list[0].label;
  return count < list.length - 1 ? list[count].label : t("放行");
}

// The scene in one line, for a rule's summary.
export function sceneText(scene) {
  const what = scene.steps.map((step, i) => {
    const text = FAULTS[step.fault].text(step.value);
    if (scene.mode !== "first") return text;
    return i ? t("然后 {0} 次{1}", step.times, text) : t("前 {0} 次{1}", step.times, text);
  }).join(t("，"));
  const when = {
    first: "",
    from: t("从第 {0} 次起每次", scene.n),
    every: t("每 {0} 次有一次", scene.n),
    window: t("第一次起 {0} 秒内每次", scene.n),
    always: t("每次"),
    random: t("约 {0}% 的请求", scene.n),
  }[scene.mode];
  const tail = scene.mode === "first" ? t("，之后放行") : scene.mode === "window" ? t("，之后放行") : "";
  return t("{0} {1}{2}：{3}{4}{5}", scene.method, scene.path, scene.prefix ? t(" 及子路径") : "", when, what, tail);
}

// A result as the page says it: a status stays a number; an outcome gets its Chinese name.
export function resultLabel(result) {
  if (result == null) return "";
  if (Number.isInteger(result)) return String(result);
  return ({ timeout: t("超时"), reset: t("断开"), closed: t("断开"), client_closed: t("客户端已断开"), error: t("出错") })[result] || String(result);
}

// Newest first by when each request started. A request is logged when it ends, so one that
// hung comes after the retry that followed it.
export function newestFirst(entries) {
  return [...entries].sort((a, b) => (Date.parse(b.ts) || 0) - (Date.parse(a.ts) || 0));
}

// The modes a proxy answers on now: those it was started with while it runs, whatever has
// been saved since; else those of its file.
export function liveModes(profile) {
  const live = ["running", "starting", "stopping"].includes(profile.status?.state);
  return (live && profile.running_modes) || profile.modes;
}

// The longest prefix of ``path`` that ``known`` holds: where to show a problem.
export function closestPath(path, known) {
  for (let n = path.length; n >= 0; n--) {
    const key = pathKey(path.slice(0, n));
    if (known.has(key)) return key;
  }
  return null;
}

export function resultOf(entry) {
  if (entry.outcome === "response") {
    return Number.isInteger(entry.status) ? entry.status : null;
  }
  return typeof entry.outcome === "string" ? entry.outcome : null;
}

// The same filter the server applies to /api/requests.
export function entryMatches(entry, { profile, rule, status }) {
  if (profile && entry.profile !== profile) return false;
  if (rule) {
    const hits = Array.isArray(entry.hits) ? entry.hits : [];
    if (!hits.some((h) => h && h.rule === rule)) return false;
  }
  if (status) {
    const actual = resultOf(entry);
    if (/^\dxx$/.test(status)) {
      return Number.isInteger(actual) && String(actual)[0] === status[0];
    }
    return String(actual) === status;
  }
  return true;
}

export function shortTime(ts) {
  // "2026-12-12T03:04:05.678Z" -> "03:04:05.678" (UTC as logged)
  const m = /T(\d\d:\d\d:\d\d(\.\d+)?)/.exec(ts || "");
  return m ? m[1] : ts || "";
}

export function bytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

// The equivalent of verify's ``--statuses`` text from a field: "503, 503,200" -> "503,503,200".
export function statusList(text) {
  return text
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean)
    .join(",");
}

// Syntax colouring as [kind, text] tokens; kind is "" for plain text.
const PY_KEYWORDS = new Set(
  (
    "False None True and as assert async await break class continue def del elif else " +
    "except finally for from global if import in is lambda nonlocal not or pass raise " +
    "return try while with yield match case"
  ).split(" "),
);

export function tokens(text, language) {
  return language === "python" ? pythonTokens(text) : yamlTokens(text);
}

function pythonTokens(text) {
  const out = [];
  const re =
    /("""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?)|(#[^\n]*)|(\b\d[\d_.]*\b)|([A-Za-z_]\w*)|([\s\S])/g;
  let m;
  while ((m = re.exec(text)) !== null) {
    if (m[1]) out.push(["str", m[1]]);
    else if (m[2]) out.push(["com", m[2]]);
    else if (m[3]) out.push(["num", m[3]]);
    else if (m[4]) out.push([PY_KEYWORDS.has(m[4]) ? "kw" : "", m[4]]);
    else out.push(["", m[5]]);
  }
  return merge(out);
}

function yamlTokens(text) {
  const out = [];
  for (const line of text.split(/(?<=\n)/)) {
    const m = /^(\s*(?:-\s+)?)([^\s#:][^#:]*?)(:)(\s|$)/.exec(line);
    let rest = line;
    if (m) {
      out.push(["", m[1]], ["key", m[2]], ["", m[3]]);
      rest = line.slice(m[1].length + m[2].length + 1);
    }
    const end = rest.endsWith("\n") ? rest.length - 1 : rest.length;
    const hash = commentStart(rest.slice(0, end));
    const value = hash >= 0 ? rest.slice(0, hash) : rest.slice(0, end);
    out.push(...scalarTokens(value));
    if (hash >= 0) out.push(["com", rest.slice(hash, end)]);
    out.push(["", rest.slice(end)]);
  }
  return merge(out.filter(([, t]) => t));
}

// A plain value after a key or dash: numbers, booleans and null in one colour, quoted text
// in another; anything else (lists, mappings, plain words) stays plain.
function scalarTokens(text) {
  const m = /^(\s*)(.*?)(\s*)$/s.exec(text);
  const [, lead, body, tail] = m;
  let kind = "";
  if (/^-?\d+(\.\d+)?$|^(true|false|null|~)$/.test(body)) kind = "num";
  else if (/^"(?:\\.|[^"\\])*"$|^'[^']*'$/.test(body)) kind = "str";
  return [["", lead], [kind, body], ["", tail]];
}

function commentStart(text) {
  let quote = null;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quote) {
      if (c === quote) quote = null;
    } else if (c === '"' || c === "'") {
      quote = c;
    } else if (c === "#" && (i === 0 || /\s/.test(text[i - 1]))) {
      return i;
    }
  }
  return -1;
}

function merge(list) {
  const out = [];
  for (const [kind, text] of list) {
    const last = out[out.length - 1];
    if (last && last[0] === kind) last[1] += text;
    else out.push([kind, text]);
  }
  return out;
}

// A one-line view of a sequence step for its card's title.
export function stepTitle(step) {
  if (step && typeof step === "object") {
    if (typeof step.use === "string") return step.use;
    if (typeof step.action === "string") return step.action;
    if (Array.isArray(step.actions)) {
      return step.actions.map((a) => (a && (a.use || a.action)) || "?").join(" + ");
    }
  }
  return "?";
}

// Move list[from] to position ``to`` (as counted before the move).
export function move(list, from, to) {
  const copy = list.slice();
  const [item] = copy.splice(from, 1);
  copy.splice(to > from ? to - 1 : to, 0, item);
  return copy;
}

// How many lines at the start of ``streamed`` the end of ``tail`` already holds. The logs
// page opens a file's stream before reading its tail, so the two overlap instead of
// leaving a gap; the overlap is shown once.
export function overlap(tail, streamed) {
  for (let k = Math.min(tail.length, streamed.length); k > 0; k--) {
    const start = tail.length - k;
    if (streamed.slice(0, k).every((line, i) => line === tail[start + i])) return k;
  }
  return 0;
}

// What a request's injected faults are called in the request table (spec decision 19):
// the terminal first, then modifiers, in the glossary's words; "放行" when nothing fired.
const ACTION_NAMES = {
  redirect: t("重定向"),
  timeout: t("超时"),
  disconnect: t("断开"),
  delay_before: t("慢响应"),
  delay_after: t("延迟收尾"),
  set_header: t("改请求头或响应头"),
  remove_header: t("删请求头或响应头"),
  patch_json: t("改写 JSON 字段"),
  slow_body: t("很慢地发送正文"),
  truncate: t("只发部分正文"),
  malform: t("坏数据"),
};
const ACTION_KIND = { respond: "status", redirect: "status", timeout: "cut", disconnect: "cut", delay_before: "slow", delay_after: "slow", slow_body: "slow", truncate: "body", malform: "body", patch_json: "body" };

export function injectedOf(entry) {
  const actions = Array.isArray(entry?.actions) ? entry.actions.filter((a) => typeof a === "string") : [];
  if (!actions.length) return { text: t("放行"), kind: "pass", title: "" };
  const names = actions.map((action) => (action === "respond"
    ? (Number.isInteger(entry.status) ? t("返回 {0}", entry.status) : t("返回状态码"))
    : ACTION_NAMES[action] ?? action));
  const hits = Array.isArray(entry.hits) ? entry.hits : [];
  const lead = hits.find((hit) => hit && hit.rule === entry.rule && hit.outcome === "triggered");
  const nth = Number.isInteger(lead?.count) ? t(" · 第 {0} 次", lead.count) : "";
  return { text: `${[...new Set(names)].join(" + ")}${nth}`, kind: ACTION_KIND[actions[0]] ?? "body", title: entry.rule ? t("规则：{0}", entry.rule) : "" };
}

// One matched rule of a request, for its details: which call it was and whether it fired.
const HIT_OUTCOMES = {
  triggered: t("已注入"),
  before_start: t("还没到开始的那一次"),
  not_nth: t("不是要注入的那一次"),
  window_off: t("不在注入的时间段内"),
  not_sampled: t("随机没有选中"),
};

export function hitOutcomeText(outcome) {
  return HIT_OUTCOMES[outcome] ?? String(outcome ?? "");
}

export function hitText(hit) {
  if (!hit || typeof hit !== "object") return "";
  const fired = hit.outcome === "triggered" && hit.step == null ? t("步骤已走完，放行") : HIT_OUTCOMES[hit.outcome] ?? hit.outcome;
  const parts = [hit.rule, t("第 {0} 次", hit.count), fired];
  if (Number.isInteger(hit.step) && hit.outcome === "triggered") parts.push(t("第 {0} 步", hit.step + 1));
  if (hit.scope && hit.scope !== "global") parts.push(t("按 {0} 计数", hit.scope));
  return parts.join("  ");
}

// ---------------------------------------------------------------- 新建代理 (spec decision 20)

export const NEW_PROXY_KINDS = [
  { kind: "reverse", label: t("改 Base URL（反向代理）") },
  { kind: "forward", label: t("设置 HTTP 代理（正向代理）") },
  { kind: "record", label: t("只记录不注入") },
];

const MAX_ORIGINS = { reverse: 2, record: 1 };

function originOf(line) {
  let url;
  try { url = new URL(line); } catch { return null; }
  if (!/^https?:\/\//i.test(line) || !["http:", "https:"].includes(url.protocol)) return null;
  if (url.username || url.password || url.pathname !== "/" || url.search || url.hash) return null;
  if (url.hostname === "api.example.com") return null; // the template's placeholder
  return url;
}

function freeName(base, taken) {
  const clean = base.replace(/[^a-zA-Z0-9_.-]+/g, "-").replace(/^[^a-zA-Z0-9]+/, "").slice(0, 60) || "proxy";
  if (!taken.has(clean)) return clean;
  for (let n = 2; ; n += 1) if (!taken.has(`${clean}-${n}`)) return `${clean}-${n}`;
}

// What to send to POST /api/profiles for a choice of the three kinds, or the problem to show.
export function newProxyPlan(kind, originsText, typedName, takenNames = []) {
  const lines = String(originsText ?? "").split("\n").map((s) => s.trim()).filter(Boolean);
  const taken = new Set(takenNames);
  if (kind === "forward") {
    return { template: "forward-http", origins: [], name: typedName?.trim() || freeName("forward", taken) };
  }
  if (!(kind in MAX_ORIGINS)) return { error: t("未知类型 {0}", kind) };
  if (!lines.length) return { error: t("请填写真实服务的地址，例如 https://api.mycompany.com") };
  const urls = lines.map(originOf);
  const bad = lines.find((_, i) => !urls[i]);
  if (bad) return { error: t("地址「{0}」不能用：请填 http:// 或 https:// 开头、不带路径的地址。", bad) };
  if (lines.length > MAX_ORIGINS[kind]) {
    return { error: kind === "record" ? t("只记录不注入只能填 1 个地址。") : t("最多填 2 个地址；更多的可以在创建后用「编辑 YAML」加。") };
  }
  const base = urls[0].hostname + (kind === "record" ? "-record" : "");
  return {
    template: kind === "record" ? "log-only" : lines.length > 1 ? "reverse-multi" : "reverse-single",
    origins: lines,
    name: typedName?.trim() || freeName(base, taken),
  };
}
