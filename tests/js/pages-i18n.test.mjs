// The pages in Japanese, the default: words, the language picker, the server's messages and
// the usage examples on the requests page. `node --test tests/js/*.test.mjs`.
import assert from "node:assert/strict";
import { before, test } from "node:test";

import { Event, install, settle } from "./fakedom.mjs";

const STATUS = { name: "a", state: "running", pid: 10, exit_code: null, ports: [18001], started_at: 1, ended_at: null, killed: false, output: "" };
let rules = [];

function answer(method, url, body) {
  const key = `${method} ${url.split("?")[0]}`;
  switch (key) {
    case "GET /api/profiles":
      return [200, [{ name: "a", valid: true, modes: [{ reverse: "https://httpbin.org", port: 18001 }], rulesets: ["main"], status: STATUS, command: "mitmdump" }]];
    case "GET /api/snippets":
      return [200, { match: [], action: [], combo: [] }];
    case "GET /api/requests":
      return [200, []];
    case "GET /api/rulesets":
      return [200, [{ name: "main", rules: rules.length, profiles: ["a"], problems: [] }]];
    case "GET /api/rulesets/main":
      return [200, { name: "main", text: "version: 2\n", version: "v1", data: { version: 2, rules: structuredClone(rules) }, rules: [], problems: [] }];
    case "PUT /api/rulesets/main":
      rules = body.data.rules;
      return [200, { version: "v2", reloaded: [{ profile: "a", ok: true, result: {} }] }];
    case "POST /api/profiles/a/reset":
      return [200, { removed: 0 }];
    case "GET /api/profiles/a/state":
      return [200, { counters: [], counters_total: 0 }];
    case "GET /api/logs/a":
      return [200, [{ name: "requests.log", size: 1, modified: 1765500000 }]];
    case "GET /api/logs/a/requests.log":
      return [404, { error: "log file not found" }];
    default:
      return [404, { error: `no fake for ${key}` }];
  }
}

let env;
const main = () => env.byId.main;
const byText = (selector, text) => main().querySelectorAll(selector).find((el) => el.textContent.trim() === text);

async function open(hash) {
  env.go(hash);
  await settle();
}

before(async () => {
  env = install({ respond: answer, lang: null });
  globalThis.confirm = () => true;
  await import("../../src/devtest/ui/static/app.js");
  await settle();
});

test("with no choice stored the pages are in Japanese", async () => {
  assert.equal(globalThis.document.documentElement.lang, "ja");
  assert.deepEqual(env.byId.nav.querySelectorAll("a").map((a) => a.textContent), ["リクエスト", "プロキシ", "ルール", "プリセット", "ログ"]);
  assert.ok(env.byId.nav.querySelector(".nav-sep"), "the advanced pages follow a rule, with no heading");
  const picker = env.byId.workspace.querySelector("select.language");
  assert.equal(picker.value, "ja");
  assert.deepEqual(picker.options.map((o) => o.textContent), ["日本語", "English", "中文"]);
  assert.equal(env.byId.workspace.querySelector("label.workspace-picker select").getAttribute("aria-label"), "現在のプロキシ");
});

test("the server's messages are shown in Japanese", async () => {
  await open("#/logs");
  assert.match(env.byId.notice.textContent, /ログファイルが見つかりません/);
});

test("requests: an example fills the sentence, saves its rule and says what to expect", async () => {
  await open("#/requests");
  const panel = main().querySelector("section.examples");
  assert.ok(!main().querySelector("section.intro").hidden, "shown while no round runs");
  assert.match(panel.querySelector("h2").textContent, /例/);
  assert.equal(main().querySelectorAll("section.intro p").length, 0, "the layout explains; no guide paragraphs");
  const cards = panel.querySelectorAll("article.example");
  assert.deepEqual(cards.map((c) => c.getAttribute("data-example")), ["retry", "slow", "timeout"]);
  assert.equal(
    cards[0].querySelector("code.example-command").textContent,
    'for i in 1 2 3; do curl -sS -o /dev/null -w "%{http_code}\\n" http://127.0.0.1:18001/get; done',
  );
  assert.match(cards[0].textContent, /1・2 回目：503/);
  cards[0].querySelector(".bar button").click();
  const form = main().querySelector("form.recipe");
  assert.equal(form.querySelector('input[name="path"]').value, "/get");
  assert.equal(form.querySelector('input[name="method"]').value, "GET");
  assert.equal(form.querySelector('select[name="mode"]').value, "first");
  form.dispatchEvent(new Event("submit"));
  await settle();
  assert.deepEqual(rules[0], {
    id: "retry-1", match: { methods: ["GET"], path: "/get" },
    sequence: [{ action: "respond", status: 503, repeat: 2 }], after_sequence: "passthrough",
  });
  assert.match(main().querySelector(".run-summary h1").textContent, /GET \/get：最初の 2 回は503 を返す、その後は通過/);
  assert.match(main().querySelector(".next-request").textContent, /次のリクエスト：503 を返す/);

  cards[2].querySelector(".bar button").click();

  const timeout = main().querySelector("form.recipe");
  assert.equal(timeout.querySelector('select[name="fault-0"]').value, "timeout");
  assert.equal(timeout.querySelector('input[name="value-0"]').value, 5);
});

test("picking another language keeps it in this browser and reloads the page", async () => {
  const picker = env.byId.workspace.querySelector("select.language");
  picker.value = "en";
  picker.dispatchEvent(new Event("change", { bubbles: true }));
  assert.equal(globalThis.window.localStorage.getItem("devtest.lang"), JSON.stringify("en"));
  assert.equal(globalThis.location.reloads, 1);
  await open("#/snippets"); // a page with no timers, so the test process can end
});
