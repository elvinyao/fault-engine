// The interface's languages (src/devtest/ui/static/i18n.js): Japanese by default, and every
// word the pages use has its Japanese and English. Nothing is stored here, so the scripts load
// in the default language.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { DEFAULT_LANG, LANGS, lang, serverText, t } from "../../src/devtest/ui/static/i18n.js";
import { EXAMPLES, FAULTS, MODES, exampleCommand, sceneText } from "../../src/devtest/ui/static/lib.js";
import { MESSAGES, SERVER_MESSAGES } from "../../src/devtest/ui/static/messages.js";
import { ruleText } from "../../src/devtest/ui/static/ruleform.js";

const STATIC = new URL("../../src/devtest/ui/static/", import.meta.url);
const SCRIPTS = ["app.js", "lib.js", "ruleform.js"].map((name) => [name, readFileSync(new URL(name, STATIC), "utf8")]);
const placeholders = (text) => [...new Set(text.match(/\{\d+\}/g) || [])].sort().join();

// Every t("…") key in the page scripts, with where it is.
function usedKeys() {
  const keys = new Map();
  for (const [name, source] of SCRIPTS) {
    for (const found of source.matchAll(/\bt\(\s*("(?:[^"\\]|\\.)*")/g)) keys.set(JSON.parse(found[1]), name);
  }
  return keys;
}

test("the default language is Japanese, with English and Chinese to pick", () => {
  assert.equal(DEFAULT_LANG, "ja");
  assert.equal(lang, "ja");
  assert.deepEqual(LANGS.map(([code]) => code), ["ja", "en", "zh"]);
});

test("every word the pages use has Japanese and English with the same blanks", () => {
  const keys = usedKeys();
  assert.ok(keys.size > 300, "the scan finds the scripts' words");
  for (const [key, file] of keys) {
    const entry = MESSAGES[key];
    assert.ok(entry, `${file}: no translation for ${JSON.stringify(key)}`);
    assert.ok(entry[0] && entry[1], `${file}: ${JSON.stringify(key)} lacks Japanese or English`);
    for (const text of entry) assert.equal(placeholders(text), placeholders(key), `${JSON.stringify(key)} -> ${text}`);
  }
  const unused = Object.keys(MESSAGES).filter((key) => !keys.has(key));
  assert.deepEqual(unused, [], "translations nothing uses");
});

test("no Chinese is left outside t() in the page scripts", () => {
  const cjk = /[一-鿿]/;
  for (const [name, source] of SCRIPTS) {
    const code = source
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .split("\n")
      .map((line) => line.replace(/^\s*\/\/.*$/, "").replace(/\s\/\/\s.*$/, "").replace(/\bt\(\s*"(?:[^"\\]|\\.)*"/g, "t(KEY"))
      .join("\n");
    const left = code.split("\n").filter((line) => cjk.test(line));
    assert.deepEqual(left, [], name);
  }
});

test("labels and sentences come out in Japanese", () => {
  assert.equal(FAULTS.status.label, "ステータスコードを返す");
  assert.equal(MODES.first.label, "最初の N 回");
  const scene = { method: "GET", path: "/get", prefix: false, mode: "first", n: 2, steps: [{ fault: "status", value: 503, times: 2 }] };
  assert.equal(sceneText(scene), "GET /get：最初の 2 回は503 を返す、その後は通過");
  const rule = { match: { methods: ["POST"], path: "/v1/orders" }, sequence: [{ action: "respond", status: 503, repeat: 2 }] };
  assert.equal(ruleText(rule), "POST /v1/orders：最初の 2 回は503 を返す、その後は通過");
  assert.equal(t("第 {0} 次", 3), "3 回目");
  assert.equal(t("not a known key {0}", 1), "not a known key 1", "an unknown key shows as written");
});

test("the server's English messages are shown in the page's language", () => {
  assert.equal(serverText("stop demo before deleting it"), "削除する前に demo を停止してください");
  assert.equal(serverText("ruleset main is used by a, b"), "ルール一覧 main は a, b が使っています");
  assert.equal(serverText("history_lost"), "記録の一部がローテーションで消えました");
  assert.equal(serverText("something new"), "something new", "unknown messages pass through");
  for (const [pattern, ...texts] of SERVER_MESSAGES) {
    assert.equal(texts.length, 3, String(pattern));
    const groups = new RegExp(`${pattern.source}|`).exec("").length - 1;
    for (const text of texts) {
      for (const n of text.match(/\{(\d+)\}/g) || []) assert.ok(Number(n.slice(1, -1)) < groups, `${pattern} ${text}`);
    }
  }
});

test("examples: each has a curl for the current proxy and says what to expect", () => {
  assert.deepEqual(EXAMPLES.map((e) => e.id), ["retry", "slow", "timeout"]);
  const reverse = { reverse: "https://httpbin.org", port: 18001 };
  assert.equal(
    exampleCommand(EXAMPLES[0], reverse, "/get"),
    'for i in 1 2 3; do curl -sS -o /dev/null -w "%{http_code}\\n" http://127.0.0.1:18001/get; done',
  );
  assert.match(exampleCommand(EXAMPLES[2], reverse, "/get"), /--max-time 15 -w "%\{http_code\} %\{time_total\}s\\n"/);
  assert.match(exampleCommand(EXAMPLES[1], { forward: true, port: 18002 }, "/get"), /-x http:\/\/127\.0\.0\.1:18002 http:\/\/httpbin\.org\/get/);
  for (const example of EXAMPLES) {
    assert.ok(example.expect.length >= 1 && example.title);
    // The sentence can say every example, so "use this example" fills it in full.
    assert.ok(example.scene.steps.every((step) => step.fault in FAULTS) && example.scene.mode in MODES);
  }
});
