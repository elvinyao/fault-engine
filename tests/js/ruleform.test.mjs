import "./lang-zh.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { pathOf } from "../../src/devtest/ui/static/lib.js";
import { ruleText, switchAction, stepText } from "../../src/devtest/ui/static/ruleform.js";

test("pathOf reads a condition's path as the form shows it", () => {
  assert.deepEqual(pathOf({}), { kind: "any", path: "" });
  assert.deepEqual(pathOf({ path: "/a" }), { kind: "exact", path: "/a" });
  assert.deepEqual(pathOf({ path: "/a*" }), { kind: "prefix", path: "/a" });
  assert.deepEqual(pathOf({ path: "/a/*/b" }), { kind: "glob", path: "/a/*/b" });
  assert.deepEqual(pathOf({ path_regex: "/x\\.2" }), { kind: "exact", path: "/x.2" });
  assert.deepEqual(pathOf({ path_regex: "/x\\.2.*" }), { kind: "prefix", path: "/x.2" });
  assert.deepEqual(pathOf({ path_regex: "/v1/\\d+" }), { kind: "regex", path: "/v1/\\d+" });
  assert.equal(pathOf({ path: "/a", host: "h" }), null);
});

test("ruleText says a rule in one sentence", () => {
  assert.equal(ruleText({
    id: "r", match: { methods: ["POST"], path: "/v1/orders*" }, trigger: { start_at: 3 },
    sequence: [{ actions: [{ action: "respond", status: 503 }, { action: "delay_before", seconds: 2 }] }], after_sequence: "repeat_last",
  }), "POST /v1/orders 及子路径：第 3 次起，每次先等 2 秒再返回 503");
  assert.equal(ruleText({ id: "a", sequence: [{ action: "timeout", seconds: 10, repeat: 2 }] }), "所有方法 所有路径：前 2 次挂起 10 秒后超时，之后放行");
  assert.equal(ruleText({ id: "b", match: [{ path: "/a" }, { use: "match/writes" }], use: "combo/429-then-ok" }), "所有方法 /a 或 所有方法 所有路径（预设 writes）：组合预设 429-then-ok");
  assert.equal(ruleText({ id: "c", match: { path_regex: "/v\\d+", headers: { a: "b" } }, trigger: { window: { cycle: { on: 10, off: "20s" } } }, sequence: [{ action: "disconnect" }], after_sequence: "cycle" }),
    "所有方法 路径匹配 /v\\d+（另有条件）：开 10 秒、关 20 秒循环，每次断开连接");
  assert.equal(ruleText({ id: "d", trigger: { probability: 0.25 }, sequence: [{ action: "malform", kind: "empty" }, { use: "action/slow-3s" }], after_sequence: "cycle" }),
    "所有方法 所有路径：约 25% 的请求，前 1 次返回空正文，然后 1 次预设 slow-3s，之后从头循环");
  assert.equal(ruleText({ id: "e", match: { methods: ["GET"], path: "/v1/items*" }, trigger: { every_nth: 2 }, sequence: [{ action: "respond", status: 503 }], after_sequence: "repeat_last" }),
    "GET /v1/items 及子路径：每 2 次有一次返回 503");
  assert.equal(ruleText({ id: "f", trigger: { probability: 0.25 }, sequence: [{ action: "disconnect" }], after_sequence: "repeat_last" }), "所有方法 所有路径：约 25% 的请求断开连接");
  assert.equal(stepText({ actions: [{ action: "slow_body", bytes_per_second: 10 }, { action: "truncate", after_percent: 50 }] }), "每秒只发 10 字节再只发 50% 正文");
});

test("switchAction keeps shared parameters and fills the new fault's defaults", () => {
  assert.deepEqual(switchAction({ action: "timeout", seconds: 5 }, "delay_before"), { action: "delay_before", seconds: 5 });
  assert.deepEqual(switchAction({ action: "timeout", seconds: 5 }, "respond"), { action: "respond", status: 503 });
  assert.deepEqual(switchAction({ action: "respond", status: 404, body: "x" }, "redirect"), { action: "redirect", loop: true });
  assert.deepEqual(switchAction({ action: "respond" }, "malform"), { action: "malform", kind: "invalid_json" });
});
