// The rules page's fixed form (spec §8.4): what each fault asks for, in the glossary's
// words, and the one-sentence summary of a rule. Pure: the page draws it, tests read it.

import { t } from "./i18n.js";
import { pathOf } from "./lib.js";

const isMapping = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);

// Field kinds: number (integer?, min, max), duration (seconds as a number, or "30s"), text,
// multiline, choice ([value, label]), bool, lines (a list of strings), map (an object, one
// "name: value" per line), json (any JSON value). ``def`` fills a field the fault needs;
// ``optional`` fields are added with "+ 参数".
const SECONDS = { type: "duration", unit: t("秒") };
const TARGET = { key: "target", label: t("改"), type: "choice", choices: [["response", t("响应头")], ["request", t("请求头")]], optional: true };

export const ACTION_SPECS = {
  respond: { label: t("返回状态码"), fields: [
    { key: "status", label: t("状态码"), type: "number", integer: true, min: 200, max: 599, def: 503 },
    { key: "headers", label: t("响应头"), type: "map", optional: true },
    { key: "body", label: t("正文"), type: "multiline", optional: true },
    { key: "json_body", label: t("JSON 正文"), type: "json", optional: true },
  ] },
  timeout: { label: t("超时"), fields: [{ key: "seconds", label: t("挂起"), ...SECONDS, def: 30 }] },
  disconnect: { label: t("断开连接"), fields: [
    { key: "mode", label: t("方式"), type: "choice", choices: [["reset", t("连接重置")], ["close", t("正常关闭")]], optional: true },
  ] },
  redirect: { label: t("重定向"), fields: [
    { key: "loop", label: t("指回自身"), type: "bool", def: true },
    { key: "location", label: t("跳转到"), type: "text", optional: true },
    { key: "status", label: t("状态码"), type: "choice", choices: [[301, "301"], [302, "302"], [303, "303"], [307, "307"], [308, "308"]], optional: true },
  ] },
  passthrough: { label: t("放行"), fields: [] },
  delay_before: { label: t("慢响应"), modifier: true, fields: [
    { key: "seconds", label: t("先等"), ...SECONDS, def: 3 },
    { key: "jitter", label: t("随机浮动"), ...SECONDS, optional: true },
  ] },
  delay_after: { label: t("响应后再等"), modifier: true, fields: [
    { key: "seconds", label: t("再等"), ...SECONDS, def: 1 },
    { key: "jitter", label: t("随机浮动"), ...SECONDS, optional: true },
  ] },
  slow_body: { label: t("很慢地发送正文"), modifier: true, fields: [
    { key: "bytes_per_second", label: t("每秒"), type: "number", integer: true, min: 1, max: 1_000_000_000, unit: t("字节"), def: 1024 },
    { key: "first_byte_delay", label: t("第一个字节前等"), ...SECONDS, optional: true },
  ] },
  truncate: { label: t("只发部分正文"), modifier: true, fields: [
    { key: "after_percent", label: t("发到"), type: "number", min: 0, max: 100, unit: "%", def: 50, optional: true },
    { key: "after_bytes", label: t("发到"), type: "number", integer: true, min: 0, unit: t("字节"), optional: true },
    { key: "mode", label: t("然后"), type: "choice", choices: [["close", t("断开连接")], ["length_mismatch", t("声明的长度大于实际")]], optional: true },
  ] },
  malform: { label: t("坏数据"), modifier: true, fields: [
    { key: "kind", label: t("改成"), type: "choice", choices: [["invalid_json", t("坏 JSON")], ["empty", t("空正文")], ["wrong_content_type", t("错误的内容类型")]], def: "invalid_json" },
    { key: "content_type", label: t("内容类型"), type: "text", optional: true, when: (a) => a.kind === "wrong_content_type" },
  ] },
  set_header: { label: t("改请求头或响应头"), modifier: true, fields: [
    TARGET,
    { key: "name", label: t("名称"), type: "text", def: "X-Devtest" },
    { key: "value", label: t("值"), type: "text", def: "1" },
  ] },
  remove_header: { label: t("删请求头或响应头"), modifier: true, fields: [
    TARGET,
    { key: "name", label: t("名称"), type: "text", def: "X-Devtest" },
  ] },
  patch_json: { label: t("改写 JSON 字段"), modifier: true, fields: [
    { key: "remove", label: t("删除字段"), type: "lines", def: ["$.id"] },
    { key: "set", label: t("设置字段"), type: "map", optional: true },
    { key: "retype", label: t("改类型"), type: "map", optional: true },
  ] },
};

export const AFTER_CHOICES = [["passthrough", t("放行")], ["repeat_last", t("停在最后一步")], ["cycle", t("从头循环")]];
export const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"];
export const PATH_KINDS = [["any", t("所有路径")], ["exact", t("等于")], ["prefix", t("开头是")], ["glob", t("通配 *")], ["regex", t("正则")]];
export const TRIGGER_FIELDS = [
  { key: "start_at", label: t("从第"), type: "number", integer: true, min: 1, unit: t("次起") },
  { key: "every_nth", label: t("每"), type: "number", integer: true, min: 1, unit: t("次注入一次") },
  { key: "probability", label: t("随机"), type: "percent", min: 0, max: 100, unit: "%" },
  { key: "seed", label: t("随机种子"), type: "number", integer: true, min: 0 },
];
// "+ 条件": what a condition may add beyond methods and path. Response conditions only show
// when the rule injects after the response.
export const CONDITION_FIELDS = [
  { key: "host", label: t("主机"), type: "text" },
  { key: "listener", label: t("端口"), type: "ports" },
  { key: "query", label: t("查询参数"), type: "map" },
  { key: "headers", label: t("请求头"), type: "map" },
  { key: "body", label: t("请求正文"), type: "body" },
  { key: "response.status", label: t("响应状态"), type: "statuses", response: true },
  { key: "response.headers", label: t("响应头"), type: "map", response: true },
  { key: "response.body", label: t("响应正文"), type: "body", response: true },
  { key: "use", label: t("匹配预设"), type: "preset" },
];
export const BODY_KINDS = [["contains", t("包含")], ["regex", t("正则")], ["json", t("JSON 字段等于")]];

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

const UNITS = { ms: t("毫秒"), s: t("秒"), m: t("分钟"), h: t("小时") };
const seconds = (value) => {
  if (typeof value === "number") return t("{0} 秒", value);
  const m = /^(\d+(?:\.\d+)?)(ms|s|m|h)$/.exec(String(value ?? "").trim());
  return m ? `${m[1]} ${UNITS[m[2]]}` : `${value ?? "?"} `;
};

export function actionText(action) {
  if (!isMapping(action)) return "?";
  if (typeof action.use === "string") return t("预设 {0}", action.use.replace(/^action\//, ""));
  switch (action.action) {
    case "respond": return t("返回 {0}", action.status ?? "?");
    case "timeout": return t("挂起 {0}后超时", seconds(action.seconds));
    case "disconnect": return action.mode === "close" ? t("正常关闭连接") : t("断开连接");
    case "redirect": return action.loop ? t("循环重定向") : t("重定向到 {0}", action.location ?? "?");
    case "passthrough": return t("放行");
    case "delay_before": return t("先等 {0}", seconds(action.seconds));
    case "delay_after": return t("响应后再等 {0}", seconds(action.seconds));
    case "slow_body": return t("每秒只发 {0} 字节", action.bytes_per_second ?? "?");
    case "truncate": return action.after_bytes != null ? t("只发 {0} 字节正文", action.after_bytes) : t("只发 {0}% 正文", action.after_percent ?? "?");
    case "malform": return ({ invalid_json: t("返回坏 JSON"), empty: t("返回空正文"), wrong_content_type: t("返回错误的内容类型") })[action.kind] ?? t("坏数据");
    case "set_header": return (action.target === "request" ? t("改请求头 {0}", action.name ?? "") : t("改响应头 {0}", action.name ?? "")).trim();
    case "remove_header": return (action.target === "request" ? t("删请求头 {0}", action.name ?? "") : t("删响应头 {0}", action.name ?? "")).trim();
    case "patch_json": return t("改写 JSON 字段");
    default: return String(action.action ?? "?");
  }
}

// "先等 2 秒再返回 503": modifiers before the terminal, joined with 再.
export function stepText(step) {
  if (!isMapping(step)) return "?";
  if (Array.isArray(step.actions)) {
    const modifiers = step.actions.filter((a) => isMapping(a) && ACTION_SPECS[a.action]?.modifier);
    const others = step.actions.filter((a) => !modifiers.includes(a));
    return [...modifiers, ...others].map(actionText).join(t("再"));
  }
  return actionText(step);
}

function whoText(match) {
  const list = match === undefined ? [{}] : Array.isArray(match) ? match : [match];
  return list.map((condition) => {
    if (!isMapping(condition)) return "?";
    const { methods, path, path_regex, use, ...more } = condition;
    const how = Array.isArray(methods) && methods.length ? methods.join("/") : t("所有方法");
    const where = pathOf({ path, path_regex }) ?? { kind: "any" };
    const at = { any: t("所有路径"), exact: where.path, prefix: t("{0} 及子路径", where.path), glob: where.path, regex: t("路径匹配 {0}", where.path) }[where.kind];
    const extra = [typeof use === "string" ? t("预设 {0}", use.replace(/^match\//, "")) : null, Object.keys(more).length ? t("另有条件") : null].filter(Boolean);
    return t("{0} {1}{2}", how, at, extra.length ? t("（{0}）", extra.join(t("，"))) : "");
  }).join(t(" 或 "));
}

function whenText(trigger) {
  if (!isMapping(trigger)) return "";
  const parts = [];
  if (isMapping(trigger.window)) {
    const w = trigger.window;
    if (w.fail_for !== undefined) parts.push(t("最初 {0}内", seconds(w.fail_for)));
    if (isMapping(w.cycle)) parts.push(t("开 {0}、关 {1}循环", seconds(w.cycle.on), seconds(w.cycle.off)));
  }
  if (Number.isInteger(trigger.start_at) && trigger.start_at > 1) parts.push(t("第 {0} 次起", trigger.start_at));
  if (Number.isInteger(trigger.every_nth) && trigger.every_nth > 1) parts.push(t("每 {0} 次有一次", trigger.every_nth));
  if (typeof trigger.probability === "number" && trigger.probability < 1) parts.push(t("约 {0}% 的请求", Math.round(trigger.probability * 1000) / 10));
  return parts.join(t("，"));
}

// "POST /v1/orders 及子路径：第 3 次起，每次先等 2 秒再返回 503".
export function ruleText(rule) {
  if (!isMapping(rule)) return "?";
  return t("{0}：{1}", whoText(rule.match), doText(rule));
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
    what = t("组合预设 {0}", rule.use.replace(/^combo\//, ""));
  } else if (!steps.length) {
    what = t("还没有步骤");
  } else {
    const after = rule.after_sequence ?? "passthrough";
    const times = (step) => (isMapping(step) && Number.isInteger(step.repeat) ? step.repeat : 1);
    if (steps.length === 1 && times(steps[0]) === 1 && after !== "passthrough") {
      // Sampled ("每 2 次有一次", "约 25% 的请求") reads on into the step with no comma.
      const sampled = (Number.isInteger(rule.trigger?.every_nth) && rule.trigger.every_nth > 1) ||
        (typeof rule.trigger?.probability === "number" && rule.trigger.probability < 1);
      if (sampled) return t("{0}{1}", when, stepText(steps[0]));
      what = t("每次{0}", stepText(steps[0]));
    } else {
      what = steps.map((step, i) => (i ? t("然后 {0} 次{1}", times(step), stepText(step)) : t("前 {0} 次{1}", times(step), stepText(step)))).join(t("，"));
      what += { passthrough: t("，之后放行"), repeat_last: t("，之后一直这样"), cycle: t("，之后从头循环") }[after] ?? "";
    }
  }
  return when ? t("{0}，{1}", when, what) : what;
}
