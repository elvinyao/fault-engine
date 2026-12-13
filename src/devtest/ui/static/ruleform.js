// The rules page's fixed form (spec §8.4): what each fault asks for, in the glossary's
// words, and the one-sentence summary of a rule. Pure: the page draws it, tests read it.

import { pathOf } from "./lib.js";

const isMapping = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);

// Field kinds: number (integer?, min, max), duration (seconds as a number, or "30s"), text,
// multiline, choice ([value, label]), bool, lines (a list of strings), map (an object, one
// "name: value" per line), json (any JSON value). ``def`` fills a field the fault needs;
// ``optional`` fields are added with "+ 参数".
const SECONDS = { type: "duration", unit: "秒" };
const TARGET = { key: "target", label: "改", type: "choice", choices: [["response", "响应头"], ["request", "请求头"]], optional: true };

export const ACTION_SPECS = {
  respond: { label: "返回状态码", fields: [
    { key: "status", label: "状态码", type: "number", integer: true, min: 200, max: 599, def: 503 },
    { key: "headers", label: "响应头", type: "map", optional: true },
    { key: "body", label: "正文", type: "multiline", optional: true },
    { key: "json_body", label: "JSON 正文", type: "json", optional: true },
  ] },
  timeout: { label: "超时", fields: [{ key: "seconds", label: "挂起", ...SECONDS, def: 30 }] },
  disconnect: { label: "断开连接", fields: [
    { key: "mode", label: "方式", type: "choice", choices: [["reset", "连接重置"], ["close", "正常关闭"]], optional: true },
  ] },
  redirect: { label: "重定向", fields: [
    { key: "loop", label: "指回自身", type: "bool", def: true },
    { key: "location", label: "跳转到", type: "text", optional: true },
    { key: "status", label: "状态码", type: "choice", choices: [[301, "301"], [302, "302"], [303, "303"], [307, "307"], [308, "308"]], optional: true },
  ] },
  passthrough: { label: "放行", fields: [] },
  delay_before: { label: "慢响应", modifier: true, fields: [
    { key: "seconds", label: "先等", ...SECONDS, def: 3 },
    { key: "jitter", label: "随机浮动", ...SECONDS, optional: true },
  ] },
  delay_after: { label: "响应后再等", modifier: true, fields: [
    { key: "seconds", label: "再等", ...SECONDS, def: 1 },
    { key: "jitter", label: "随机浮动", ...SECONDS, optional: true },
  ] },
  slow_body: { label: "很慢地发送正文", modifier: true, fields: [
    { key: "bytes_per_second", label: "每秒", type: "number", integer: true, min: 1, max: 1_000_000_000, unit: "字节", def: 1024 },
    { key: "first_byte_delay", label: "第一个字节前等", ...SECONDS, optional: true },
  ] },
  truncate: { label: "只发部分正文", modifier: true, fields: [
    { key: "after_percent", label: "发到", type: "number", min: 0, max: 100, unit: "%", def: 50, optional: true },
    { key: "after_bytes", label: "发到", type: "number", integer: true, min: 0, unit: "字节", optional: true },
    { key: "mode", label: "然后", type: "choice", choices: [["close", "断开连接"], ["length_mismatch", "声明的长度大于实际"]], optional: true },
  ] },
  malform: { label: "坏数据", modifier: true, fields: [
    { key: "kind", label: "改成", type: "choice", choices: [["invalid_json", "坏 JSON"], ["empty", "空正文"], ["wrong_content_type", "错误的内容类型"]], def: "invalid_json" },
    { key: "content_type", label: "内容类型", type: "text", optional: true, when: (a) => a.kind === "wrong_content_type" },
  ] },
  set_header: { label: "改请求头或响应头", modifier: true, fields: [
    TARGET,
    { key: "name", label: "名称", type: "text", def: "X-Devtest" },
    { key: "value", label: "值", type: "text", def: "1" },
  ] },
  remove_header: { label: "删请求头或响应头", modifier: true, fields: [
    TARGET,
    { key: "name", label: "名称", type: "text", def: "X-Devtest" },
  ] },
  patch_json: { label: "改写 JSON 字段", modifier: true, fields: [
    { key: "remove", label: "删除字段", type: "lines", def: ["$.id"] },
    { key: "set", label: "设置字段", type: "map", optional: true },
    { key: "retype", label: "改类型", type: "map", optional: true },
  ] },
};

export const AFTER_CHOICES = [["passthrough", "放行"], ["repeat_last", "停在最后一步"], ["cycle", "从头循环"]];
export const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"];
export const PATH_KINDS = [["any", "所有路径"], ["exact", "等于"], ["prefix", "开头是"], ["glob", "通配 *"], ["regex", "正则"]];
export const TRIGGER_FIELDS = [
  { key: "start_at", label: "从第", type: "number", integer: true, min: 1, unit: "次起" },
  { key: "every_nth", label: "每", type: "number", integer: true, min: 1, unit: "次注入一次" },
  { key: "probability", label: "随机", type: "percent", min: 0, max: 100, unit: "%" },
  { key: "seed", label: "随机种子", type: "number", integer: true, min: 0 },
];
// "+ 条件": what a condition may add beyond methods and path. Response conditions only show
// when the rule injects after the response.
export const CONDITION_FIELDS = [
  { key: "host", label: "主机", type: "text" },
  { key: "listener", label: "端口", type: "ports" },
  { key: "query", label: "查询参数", type: "map" },
  { key: "headers", label: "请求头", type: "map" },
  { key: "body", label: "请求正文", type: "body" },
  { key: "response.status", label: "响应状态", type: "statuses", response: true },
  { key: "response.headers", label: "响应头", type: "map", response: true },
  { key: "response.body", label: "响应正文", type: "body", response: true },
  { key: "use", label: "匹配预设", type: "preset" },
];
export const BODY_KINDS = [["contains", "包含"], ["regex", "正则"], ["json", "JSON 字段等于"]];

// A fault switched to another keeps the parameters both have (the seconds, say) and takes the
// new fault's defaults for the rest.
export function switchAction(action, to) {
  const spec = ACTION_SPECS[to];
  const next = { action: to };
  for (const field of spec.fields) {
    const kept = action && field.key in action && (field.type !== "choice" || field.choices.some(([c]) => c === action[field.key]));
    if (kept) next[field.key] = action[field.key];
    else if (field.def !== undefined) next[field.key] = structuredClone(field.def);
  }
  return next;
}

// ---------------------------------------------------------------- summary

const UNITS = { ms: "毫秒", s: "秒", m: "分钟", h: "小时" };
const seconds = (value) => {
  if (typeof value === "number") return `${value} 秒`;
  const m = /^(\d+(?:\.\d+)?)(ms|s|m|h)$/.exec(String(value ?? "").trim());
  return m ? `${m[1]} ${UNITS[m[2]]}` : `${value ?? "?"} `;
};

export function actionText(action) {
  if (!isMapping(action)) return "?";
  if (typeof action.use === "string") return `预设 ${action.use.replace(/^action\//, "")}`;
  switch (action.action) {
    case "respond": return `返回 ${action.status ?? "?"}`;
    case "timeout": return `挂起 ${seconds(action.seconds)}后超时`;
    case "disconnect": return action.mode === "close" ? "正常关闭连接" : "断开连接";
    case "redirect": return action.loop ? "循环重定向" : `重定向到 ${action.location ?? "?"}`;
    case "passthrough": return "放行";
    case "delay_before": return `先等 ${seconds(action.seconds)}`;
    case "delay_after": return `响应后再等 ${seconds(action.seconds)}`;
    case "slow_body": return `每秒只发 ${action.bytes_per_second ?? "?"} 字节`;
    case "truncate": return action.after_bytes != null ? `只发 ${action.after_bytes} 字节正文` : `只发 ${action.after_percent ?? "?"}% 正文`;
    case "malform": return ({ invalid_json: "返回坏 JSON", empty: "返回空正文", wrong_content_type: "返回错误的内容类型" })[action.kind] ?? "坏数据";
    case "set_header": return `${action.target === "request" ? "改请求头" : "改响应头"} ${action.name ?? ""}`.trim();
    case "remove_header": return `${action.target === "request" ? "删请求头" : "删响应头"} ${action.name ?? ""}`.trim();
    case "patch_json": return "改写 JSON 字段";
    default: return String(action.action ?? "?");
  }
}

// "先等 2 秒再返回 503": modifiers before the terminal, joined with 再.
export function stepText(step) {
  if (!isMapping(step)) return "?";
  if (Array.isArray(step.actions)) {
    const modifiers = step.actions.filter((a) => isMapping(a) && ACTION_SPECS[a.action]?.modifier);
    const others = step.actions.filter((a) => !modifiers.includes(a));
    return [...modifiers, ...others].map(actionText).join("再");
  }
  return actionText(step);
}

function whoText(match) {
  const list = match === undefined ? [{}] : Array.isArray(match) ? match : [match];
  return list.map((condition) => {
    if (!isMapping(condition)) return "?";
    const { methods, path, path_regex, use, ...more } = condition;
    const how = Array.isArray(methods) && methods.length ? methods.join("/") : "所有方法";
    const where = pathOf({ path, path_regex }) ?? { kind: "any" };
    const at = { any: "所有路径", exact: where.path, prefix: `${where.path} 及子路径`, glob: where.path, regex: `路径匹配 ${where.path}` }[where.kind];
    const extra = [typeof use === "string" ? `预设 ${use.replace(/^match\//, "")}` : null, Object.keys(more).length ? "另有条件" : null].filter(Boolean);
    return `${how} ${at}${extra.length ? `（${extra.join("，")}）` : ""}`;
  }).join(" 或 ");
}

function whenText(trigger) {
  if (!isMapping(trigger)) return "";
  const parts = [];
  if (isMapping(trigger.window)) {
    const w = trigger.window;
    if (w.fail_for !== undefined) parts.push(`最初 ${seconds(w.fail_for)}内`);
    if (isMapping(w.cycle)) parts.push(`开 ${seconds(w.cycle.on)}、关 ${seconds(w.cycle.off)}循环`);
  }
  if (Number.isInteger(trigger.start_at) && trigger.start_at > 1) parts.push(`第 ${trigger.start_at} 次起`);
  if (Number.isInteger(trigger.every_nth) && trigger.every_nth > 1) parts.push(`每 ${trigger.every_nth} 次有一次`);
  if (typeof trigger.probability === "number" && trigger.probability < 1) parts.push(`约 ${Math.round(trigger.probability * 1000) / 10}% 的请求`);
  return parts.join("，");
}

// "POST /v1/orders 及子路径：第 3 次起，每次先等 2 秒再返回 503".
export function ruleText(rule) {
  if (!isMapping(rule)) return "?";
  return `${whoText(rule.match)}：${doText(rule)}`;
}

// A preset's one line: who it picks, what it does, or a combo's when and what.
export function presetText(kind, data) {
  if (!isMapping(data)) return "";
  if (kind === "match") return whoText(data);
  if (kind === "action") return stepText(data);
  return doText(data);
}

// What a rule does and when, without who it picks.
function doText(rule) {
  const when = whenText(rule.trigger);
  const steps = Array.isArray(rule.sequence) ? rule.sequence : [];
  let what;
  if (typeof rule.use === "string" && !steps.length) {
    what = `组合预设 ${rule.use.replace(/^combo\//, "")}`;
  } else if (!steps.length) {
    what = "还没有步骤";
  } else {
    const after = rule.after_sequence ?? "passthrough";
    const times = (step) => (isMapping(step) && Number.isInteger(step.repeat) ? step.repeat : 1);
    if (steps.length === 1 && times(steps[0]) === 1 && after !== "passthrough") {
      // Sampled ("每 2 次有一次", "约 25% 的请求") reads on into the step with no comma.
      const sampled = (Number.isInteger(rule.trigger?.every_nth) && rule.trigger.every_nth > 1) ||
        (typeof rule.trigger?.probability === "number" && rule.trigger.probability < 1);
      if (sampled) return `${when}${stepText(steps[0])}`;
      what = `每次${stepText(steps[0])}`;
    } else {
      what = steps.map((step, i) => `${i ? "然后" : "前"} ${times(step)} 次${stepText(step)}`).join("，");
      what += { passthrough: "，之后放行", repeat_last: "，之后一直这样", cycle: "，之后从头循环" }[after] ?? "";
    }
  }
  return `${when ? `${when}，` : ""}${what}`;
}
