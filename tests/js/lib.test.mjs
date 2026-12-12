// Unit tests for the UI's pure helpers: `node --test tests/js/*.test.mjs` (test_v2_ui_static.py runs them).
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
  retrySentence,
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

test("retrySentence reads back only a rule the request page's sentence can say in full", () => {
  const rule = {
    id: "retry-1", match: { methods: ["GET"], path_regex: "/v1/x\\.2" },
    sequence: [{ action: "respond", status: 503, repeat: 2 }], after_sequence: "passthrough",
  };
  assert.deepEqual(retrySentence(rule), { method: "GET", path: "/v1/x.2", times: 2, status: 503 });
  assert.deepEqual(retrySentence({ ...rule, enabled: true, after_sequence: undefined }), { method: "GET", path: "/v1/x.2", times: 2, status: 503 });
  assert.equal(retrySentence({ ...rule, sequence: [{ action: "respond", status: 503 }] }).times, 1);
  for (const refined of [
    { ...rule, scope: "header:X-Run" },
    { ...rule, trigger: { start_at: 2 } },
    { ...rule, enabled: false },
    { ...rule, after_sequence: "cycle" },
    { ...rule, match: { ...rule.match, headers: { "X-Tenant": "t1" } } },
    { ...rule, match: [rule.match] },
    { ...rule, match: { ...rule.match, path_regex: "/v1/orders/\\d+" } },
    { ...rule, match: { ...rule.match, methods: ["GET", "POST"] } },
    { ...rule, sequence: [...rule.sequence, { action: "timeout", seconds: 10 }] },
    { ...rule, sequence: [{ ...rule.sequence[0], headers: { "Retry-After": "1" } }] },
    { ...rule, sequence: [{ use: "action/503-retry-after" }] },
    undefined,
    "retry-1",
  ]) {
    assert.equal(retrySentence(refined), null, JSON.stringify(refined));
  }
});
