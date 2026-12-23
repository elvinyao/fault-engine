// Unit tests for the UI's pure helpers: `node --test tests/js/*.test.mjs` (test_v2_ui_static.py runs them).
import "./lang-zh.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  bytes,
  closestPath,
  entryMatches,
  formatValue,
  move,
  overlap,
  parseValue,
  pathKey,
  resultOf,
  sceneOf,
  sceneRule,
  sceneText,
  expectedOf,
  liveModes,
  nextOf,
  upgradeRun,
  newProxyPlan,
  resultLabel,
  injectedOf,
  hitText,
  MODES,
  shortTime,
  statusList,
  stepTitle,
  tokens,
} from "../../src/devtest/ui/static/lib.js";

test("parseValue reads what a form field holds", () => {
  assert.equal(parseValue(" 503 "), 503);
  assert.equal(parseValue("1.5"), 1.5);
  assert.equal(parseValue("true"), true);
  assert.equal(parseValue("null"), null);
  assert.equal(parseValue(""), "");
  assert.deepEqual(parseValue('["GET", "POST"]'), ["GET", "POST"]);
  assert.deepEqual(parseValue('{"a": 1}'), { a: 1 });
  assert.equal(parseValue("/orders"), "/orders");
  assert.equal(parseValue("[not json"), "[not json");
});

test("formatValue round-trips through parseValue", () => {
  for (const value of ["/x", "503", "true", "", 503, 0.25, true, null, ["a"], { b: [1, 2] }]) {
    assert.deepEqual(parseValue(formatValue(value)), value);
  }
  assert.equal(formatValue("503"), '"503"');
  assert.equal(formatValue(undefined), "");
});

test("closestPath finds the nearest field shown for a problem", () => {
  const known = new Set(["rules.0", "rules.0.sequence.1", ""]);
  assert.equal(closestPath(["rules", 0, "sequence", 1, "status"], known), "rules.0.sequence.1");
  assert.equal(closestPath(["rules", 0, "match", "path"], known), "rules.0");
  assert.equal(closestPath(["version"], known), "");
  assert.equal(closestPath(["x"], new Set()), null);
  assert.equal(pathKey(["rules", 2, "id"]), "rules.2.id");
});

test("resultOf and entryMatches agree with the server's filter", () => {
  const ok = { profile: "a", outcome: "response", status: 503, hits: [{ rule: "r" }] };
  const timeout = { profile: "b", outcome: "timeout", status: null, hits: [] };
  assert.equal(resultOf(ok), 503);
  assert.equal(resultOf(timeout), "timeout");
  assert.equal(resultOf({}), null);
  assert.ok(entryMatches(ok, { profile: "a", rule: "r", status: "5xx" }));
  assert.ok(entryMatches(ok, { status: "503" }));
  assert.ok(!entryMatches(ok, { status: "4xx" }));
  assert.ok(!entryMatches(ok, { profile: "b" }));
  assert.ok(!entryMatches(ok, { rule: "other" }));
  assert.ok(entryMatches(timeout, { status: "timeout" }));
  assert.ok(!entryMatches(timeout, { status: "5xx" }));
  assert.ok(entryMatches({ hits: "bad" }, {}));
  assert.ok(!entryMatches({ hits: "bad" }, { rule: "r" }));
});

test("small formatting helpers", () => {
  assert.equal(shortTime("2026-12-12T03:04:05.678Z"), "03:04:05.678");
  assert.equal(shortTime("x"), "x");
  assert.equal(shortTime(undefined), "");
  assert.equal(bytes(10), "10 B");
  assert.equal(bytes(2048), "2.0 KB");
  assert.equal(bytes(3 * 1024 * 1024), "3.0 MB");
  assert.equal(statusList(" 503, 503 ,,200 "), "503,503,200");
});

test("stepTitle names a step's card", () => {
  assert.equal(stepTitle({ action: "respond", status: 503 }), "respond");
  assert.equal(stepTitle({ use: "action/slow-3s" }), "action/slow-3s");
  assert.equal(stepTitle({ actions: [{ action: "delay_before" }, { use: "action/500-internal" }] }), "delay_before + action/500-internal");
  assert.equal(stepTitle(null), "?");
});

test("move reorders like a drop before the target", () => {
  assert.deepEqual(move(["a", "b", "c"], 0, 2), ["b", "a", "c"]);
  assert.deepEqual(move(["a", "b", "c"], 0, 3), ["b", "c", "a"]);
  assert.deepEqual(move(["a", "b", "c"], 2, 0), ["c", "a", "b"]);
  assert.deepEqual(move(["a", "b", "c"], 1, 1), ["a", "b", "c"]);
});

test("tokens keep every character and colour the obvious parts", () => {
  const py = 'def f(x):  # note\n    return "s" + 12\n';
  const parts = tokens(py, "python");
  assert.equal(parts.map(([, t]) => t).join(""), py);
  const kinds = Object.fromEntries(parts.filter(([k]) => k).map(([k, t]) => [t, k]));
  assert.equal(kinds.def, "kw");
  assert.equal(kinds["# note"], "com");
  assert.equal(kinds['"s"'], "str");
  assert.equal(kinds["12"], "num");
  const yaml = "rules:\n  - id: r  # c\n    status: 503\n";
  const yparts = tokens(yaml, "yaml");
  assert.equal(yparts.map(([, t]) => t).join(""), yaml);
  assert.ok(yparts.some(([k, t]) => k === "key" && t.startsWith("rules")));
  assert.ok(yparts.some(([k, t]) => k === "com" && t === "# c"));
  assert.ok(yparts.some(([k, t]) => k === "num" && t === "503"));
});

test("overlap finds how much of a stream the tail already shows", () => {
  assert.equal(overlap(["a", "b", "c"], ["b", "c", "d"]), 2);
  assert.equal(overlap(["a", "b"], ["c"]), 0);
  assert.equal(overlap([], ["a"]), 0);
  assert.equal(overlap(["a", "b"], ["a", "b"]), 2);
  assert.equal(overlap(["x", "x"], ["x", "y"]), 1);
});

test("sceneOf reads back only a rule the request page's sentence can say in full", () => {
  const rule = {
    id: "retry-1", match: { methods: ["GET"], path_regex: "/v1/x\\.2" },
    sequence: [{ action: "respond", status: 503, repeat: 2 }], after_sequence: "passthrough",
  };
  const first = { method: "GET", path: "/v1/x.2", prefix: false, mode: "first", n: 2, steps: [{ fault: "status", value: 503, times: 2 }] };
  assert.deepEqual(sceneOf(rule), first);
  assert.deepEqual(sceneOf({ ...rule, enabled: true, after_sequence: undefined }), first);
  assert.equal(sceneOf({ ...rule, sequence: [{ action: "respond", status: 503 }] }).steps[0].times, 1);
  assert.deepEqual(sceneOf({ ...rule, sequence: [...rule.sequence, { action: "timeout", seconds: 10 }] }).steps[1], { fault: "timeout", value: 10, times: 1 });
  for (const refined of [
    { ...rule, scope: "header:X-Run" },
    { ...rule, trigger: { start_at: 2 } },
    { ...rule, enabled: false },
    { ...rule, after_sequence: "cycle" },
    { ...rule, match: { ...rule.match, headers: { "X-Tenant": "t1" } } },
    { ...rule, match: [rule.match] },
    { ...rule, match: { ...rule.match, path_regex: "/v1/orders/\\d+" } },
    { ...rule, match: { ...rule.match, methods: ["GET", "POST"] } },
    { ...rule, sequence: [{ ...rule.sequence[0], headers: { "Retry-After": "1" } }] },
    { ...rule, sequence: [{ use: "action/503-retry-after" }] },
    { ...rule, sequence: [{ actions: [{ action: "delay_before", seconds: 1 }, { action: "respond", status: 503 }] }] },
    { ...rule, sequence: Array(4).fill(rule.sequence[0]) },
    { ...rule, trigger: { start_at: 2, every_nth: 3 }, after_sequence: "repeat_last", sequence: [{ action: "timeout", seconds: 1 }] },
    { ...rule, trigger: { every_nth: 3 }, after_sequence: "repeat_last" },
    undefined,
    "retry-1",
  ]) {
    assert.equal(sceneOf(refined), null, JSON.stringify(refined));
  }
});

test("sceneRule and sceneOf round-trip every mode and fault", () => {
  const base = { method: "POST", path: "/v1/orders", prefix: false, recovered: 200 };
  const values = { status: 429, timeout: 5, disconnect: null, delay: 2, slow_body: 512, truncate: null, malform: "empty", redirect: null };
  for (const [fault, value] of Object.entries(values)) {
    for (const mode of Object.keys(MODES)) {
      const n = mode === "first" ? 2 : mode === "random" ? 25 : 3;
      const scene = { ...base, prefix: mode === "every", mode, n, steps: [{ fault, value, times: mode === "first" ? 2 : 1 }] };
      const back = sceneOf({ id: "x", ...sceneRule(scene) });
      const { recovered, ...said } = scene;
      assert.deepEqual(back, mode === "always" ? (({ n: _, ...rest }) => rest)(said) : said, `${fault} ${mode}`);
    }
  }
  assert.deepEqual(sceneRule({ ...base, prefix: true, mode: "window", n: 30, steps: [{ fault: "timeout", value: 10, times: 1 }] }), {
    match: { methods: ["POST"], path: "/v1/orders*" },
    trigger: { window: { fail_for: 30 } }, sequence: [{ action: "timeout", seconds: 10 }], after_sequence: "repeat_last",
  });
});

test("expectedOf, nextOf and sceneText say a scene in words", () => {
  const scene = {
    method: "GET", path: "/a", prefix: false, mode: "first", n: 2, recovered: 200,
    steps: [{ fault: "status", value: 503, times: 2 }, { fault: "timeout", value: 10, times: 1 }, { fault: "delay", value: 3, times: 1 }],
  };
  assert.deepEqual(expectedOf(scene).map((x) => x.expect), [503, 503, "timeout", 200, 200]);
  assert.equal(sceneText(scene), "GET /a：前 2 次返回 503，然后 1 次挂起 10 秒后超时，然后 1 次先等 3 秒再转发，之后放行");
  assert.equal(nextOf(scene, 2), "挂起 10 秒后超时");
  assert.equal(nextOf(scene, 4), "放行");
  const every = { ...scene, mode: "every", n: 3, steps: [{ fault: "disconnect", value: null, times: 1 }] };
  assert.deepEqual(expectedOf(every).map((x) => x.expect), [200, 200, "reset"]);
  assert.equal(nextOf(every, 2), "断开连接");
  assert.equal(nextOf(every, 1), "放行");
  const from = { ...every, mode: "from" };
  assert.deepEqual(expectedOf(from).map((x) => x.expect), [200, 200, "reset", "reset"]);
  assert.equal(expectedOf({ ...every, mode: "window" }), null);
  assert.equal(expectedOf({ ...every, mode: "random", n: 25 }), null);
  assert.equal(resultLabel("timeout"), "超时");
  assert.equal(resultLabel(503), "503");
  assert.deepEqual(upgradeRun({ times: 2, status: 503, path: "/a" }), { path: "/a", prefix: false, mode: "first", n: 2, steps: [{ fault: "status", value: 503, times: 2 }] });
});

test("injectedOf names what a request got, in the glossary's words", () => {
  const hit = { rule: "r", scope: "global", count: 2, outcome: "triggered", step: 0, actions: ["respond"] };
  assert.deepEqual(injectedOf({ rule: "r", actions: ["respond"], status: 503, hits: [hit] }), { text: "返回 503 · 第 2 次", kind: "status", title: "规则：r" });
  assert.equal(injectedOf({ rule: "r", actions: ["timeout"], status: null, outcome: "timeout", hits: [hit] }).text, "超时 · 第 2 次");
  assert.equal(injectedOf({ rule: "r", actions: ["slow_body", "truncate"], status: 200, hits: [] }).text, "很慢地发送正文 + 只发部分正文");
  assert.equal(injectedOf({ rule: "r", actions: ["slow_body"], status: 200 }).kind, "slow");
  assert.deepEqual(injectedOf({ rule: null, actions: [], status: 200, hits: [{ ...hit, outcome: "not_nth", step: null }] }), { text: "放行", kind: "pass", title: "" });
  assert.equal(injectedOf({}).text, "放行");
  assert.equal(hitText(hit), "r  第 2 次  已注入  第 1 步");
  assert.equal(hitText({ ...hit, outcome: "not_nth", step: null, scope: "header:t1" }), "r  第 2 次  不是要注入的那一次  按 header:t1 计数");
  assert.equal(hitText({ ...hit, step: null }), "r  第 2 次  步骤已走完，放行");
});

test("newProxyPlan: picks the template, checks the addresses and names the proxy", () => {
  assert.deepEqual(newProxyPlan("reverse", "https://api.shop.test\n", "", ["api.shop.test"]),
    { template: "reverse-single", origins: ["https://api.shop.test"], name: "api.shop.test-2" });
  assert.deepEqual(newProxyPlan("reverse", "https://a.test\nhttp://b.test:8080", "mine"),
    { template: "reverse-multi", origins: ["https://a.test", "http://b.test:8080"], name: "mine" });
  assert.match(newProxyPlan("reverse", "https://a.test\nhttps://b.test\nhttps://c.test").error, /最多填 2 个/);
  assert.match(newProxyPlan("reverse", "https://a.test/v1").error, /不带路径/);
  assert.match(newProxyPlan("reverse", "").error, /请填写/);
  assert.deepEqual(newProxyPlan("record", "https://a.test"), { template: "log-only", origins: ["https://a.test"], name: "a.test-record" });
  assert.match(newProxyPlan("record", "https://a.test\nhttps://b.test").error, /只能填 1 个/);
  assert.deepEqual(newProxyPlan("forward", "ignored", "", ["forward"]), { template: "forward-http", origins: [], name: "forward-2" });
});

test("liveModes: a running proxy answers where it was started, not where its file says", () => {
  const modes = [{ port: 18077 }];
  const running_modes = [{ port: 18001 }];
  assert.equal(liveModes({ modes, running_modes, status: { state: "running" } }), running_modes);
  assert.equal(liveModes({ modes, running_modes, status: { state: "exited" } }), modes);
  assert.equal(liveModes({ modes, running_modes: null, status: { state: "running" } }), modes);
});
