// Runs the UI's script on a stand-in DOM with answers shaped like the server's (see
// src/devtest/ui/app.py), and walks every page: it renders, reacts to clicks and live
// events, and sends the requests the server expects. `node --test tests/js/*.test.mjs`.
import assert from "node:assert/strict";
import { after, before, test } from "node:test";

import { Event, FakeEventSource, install, settle } from "./fakedom.mjs";

const STATUS = {
  name: "a",
  state: "running",
  pid: 10,
  exit_code: null,
  ports: [18001],
  started_at: 1,
  ended_at: null,
  killed: false,
  output: "",
};
const RULESET = {
  version: 2,
  rules: [
    {
      id: "r",
      match: { path: "/fail", methods: ["POST"] },
      sequence: [
        { action: "respond", status: 503 },
        { repeat: 2, actions: [{ action: "delay_before", seconds: 1 }, { use: "action/500-internal" }] },
        { use: "action/slow-3s" },
      ],
      after_sequence: "repeat_last",
      trigger: { every_nth: 2 },
    },
    { id: "m", match: [{ path: "/a" }, { use: "match/writes" }], use: "combo/429-then-ok", enabled: false },
  ],
};
const RULESET_TEXT = "version: 2\nrules:\n  - id: r\n";
const ENTRY = {
  ts: "2026-12-12T03:04:05.678Z",
  id: "e1",
  profile: "a",
  mode: "reverse",
  method: "POST",
  url: "http://127.0.0.1:18001/fail",
  rule: "r",
  actions: ["respond"],
  hits: [{ rule: "r", scope: "global", count: 1, outcome: "triggered", step: 0, actions: ["respond"] }],
  status: 503,
  outcome: "response",
  duration_ms: 3,
  upstream_called: false,
  req_headers: [["host", "x"]],
  req_body: "<script>alert(1)</script>",
  resp_headers: [["content-type", "text/plain"]],
  resp_body: "fail",
};
const PROBLEM = { file: "rules/main.yaml", path: ["rules", 0, "sequence", 0, "status"], line: 9, message: "status must be 100-599" };

let profileState = "running";
let profileMore = {}; // more fields of profile a in the list
let putRuleset = [];
let rulesetText = RULESET_TEXT;
let rulesetData = RULESET;
let recentEntries = [ENTRY];
// "METHOD path" -> promise: the fake server holds that answer until the promise settles.
const holds = new Map();
// Lets a test hold an answer, then release it.
function hold(key) {
  let release;
  holds.set(key, new Promise((resolve) => (release = resolve)));
  return () => {
    holds.delete(key);
    release();
  };
}

// A test may answer some requests itself.
let answerOverride = null;

async function respond(method, url, body) {
  const pending = holds.get(`${method} ${url.split("?")[0]}`);
  if (pending) await pending;
  return (answerOverride || answer)(method, url, body);
}

function answer(method, url) {
  const path = url.split("?")[0];
  const query = new URLSearchParams(url.split("?")[1] || "");
  const key = `${method} ${path}`;
  switch (key) {
    case "GET /api/profiles":
      return [200, [{ name: "a", valid: true, modes: [{ reverse: "http://up", port: 18001 }], rulesets: ["main"], status: { ...STATUS, state: profileState }, command: "mitmdump --mode reverse:http://up@18001", ...profileMore }]];
    case "GET /api/profiles/a":
      return [200, { name: "a", text: "name: a\n", version: "v1", data: { name: "a" }, profile: {}, problems: [], status: STATUS, command: "mitmdump" }];
    case "PUT /api/profiles/a":
      // Saved with another port: the process still answers on the one it started with.
      profileMore = { modes: [{ reverse: "http://up", port: 18077 }], running_modes: [{ reverse: "http://up", port: 18001 }], restart_needed: true };
      return [200, { version: "v2", restart_needed: true }];
    case "POST /api/profiles/a/stop":
      profileState = "stopped";
      return [200, { ...STATUS, state: "stopped" }];
    case "POST /api/profiles/a/start":
      return [409, { error: "port 18001 is busy", output: "Address already in use" }];
    case "GET /api/templates":
      return [200, [{ name: "reverse-single", text: "name: reverse-single\nmodes:\n  - reverse: https://api.example.com\n    port: 18001\n", modes: [{ reverse: "https://api.example.com", port: 18001 }] }]];
    case "POST /api/profiles":
      return [201, { name: "b", version: "v1", ruleset: "b", ruleset_existed: false }];
    case "GET /api/rulesets":
      return [200, [{ name: "main", rules: 2, profiles: ["a"], problems: [] }]];
    case "POST /api/rulesets":
      return [201, { name: "new", version: "v" }];
    case "GET /api/rulesets/main":
      return [200, { name: "main", text: rulesetText, version: "v1", data: structuredClone(rulesetData), rules: [], problems: [] }];
    case "POST /api/rulesets/main/check":
      return [200, { text: RULESET_TEXT, data: structuredClone(RULESET), rules: null, problems: [PROBLEM] }];
    case "PUT /api/rulesets/main":
      return putRuleset.shift() || [200, { version: "v2", reloaded: [{ profile: "a", ok: true, result: {} }] }];
    case "GET /api/snippets":
      return [200, { match: [{ name: "writes", source: "builtin", replaces_builtin: false }], action: [{ name: "slow-3s", source: "user", replaces_builtin: true }, { name: "500-internal", source: "builtin", replaces_builtin: false }], combo: [{ name: "429-then-ok", source: "builtin", replaces_builtin: false }] }];
    case "GET /api/snippets/action/slow-3s":
      return [200, { kind: "action", name: "slow-3s", source: "user", text: "action: delay_before\nseconds: 3\n", version: "s1", data: {}, problems: [] }];
    case "GET /api/snippets/match/writes":
      return [200, { kind: "match", name: "writes", source: "builtin", text: "methods: [POST, PUT]\n", version: null, data: {}, problems: [] }];
    case "PUT /api/snippets/match/writes-copy":
    case "PUT /api/snippets/action/slow-3s":
      return [200, { version: "s2" }];
    case "GET /api/snippets/match/writes-copy":
      return [200, { kind: "match", name: "writes-copy", source: "user", text: "methods: [POST, PUT]\n", version: "c1", data: {}, problems: [] }];
    case "GET /api/scripts":
      return [200, [{ id: "addon/fault.py" }, { id: "snippets/builtin/action/slow-3s.yaml" }]];
    case "GET /api/scripts/addon/fault.py":
      return [200, { id: "addon/fault.py", text: "from devtest.addon import DevtestAddon\n\naddons = [DevtestAddon()]  # one\n" }];
    case "GET /api/scripts/snippets/builtin/action/slow-3s.yaml":
      return [200, { id: "x", text: "action: delay_before\n" }];
    case "GET /api/requests":
      return [200, recentEntries];
    case "GET /api/profiles/a/state":
      return [200, { counters: [{ rule: "r", scope: "global", count: 2, position: 1, age_seconds: 1, next: { scope_kind: "global", count: 3, outcome: "triggered", position: 1, step: 1, actions: ["delay_before", "respond"] } }], counters_total: 1 }];
    case "POST /api/profiles/a/reset":
      return [200, { removed: 1 }];
    case "POST /api/verify":
      return [200, { matched: false, complete: true, incomplete_reasons: [], failures: ["count"], actual: { count: 1, statuses: [503], intervals_seconds: [] }, unreadable_lines: 0, files: [], command: "devtest verify --data=/d --profile=a --count=2" }];
    case "GET /api/logs/a":
      return [200, [{ name: "requests.log", size: 120, modified: 1765500000 }, { name: "requests.log.1", size: 10485760, modified: 1765400000 }]];
    case "GET /api/logs/a/requests.log":
      return query.get("q") ? [200, { lines: ["found it"], truncated: false }] : [200, { lines: ["line 1", "line 2"], size: 14 }];
    default:
      return [404, { error: `no fake for ${key}` }];
  }
}

let env;
const failures = [];

// A guard prompt that no test expects fails the test; tests that expect one call asking().
const unexpected = (question) => {
  throw new Error(`unexpected confirm: ${question}`);
};

before(async () => {
  env = install({ respond });
  globalThis.confirm = unexpected;
  process.on("unhandledRejection", (e) => failures.push(e));
  await import("../../src/devtest/ui/static/app.js");
  await settle();
});

after(() => {
  env.go("#/snippets"); // a page with no timers, so the test process can end
});

const main = () => env.byId.main;
const notice = () => env.byId.notice.textContent;
const all = (selector) => main().querySelectorAll(selector);
const byText = (selector, text) => all(selector).find((el) => el.textContent.trim() === text);

// Typing fires "input" on each key and "change" when the field loses focus.
function change(el, value, type) {
  el.value = value;
  for (const t of type ? [type] : ["input", "change"]) el.dispatchEvent(new Event(t, { bubbles: true }));
}

// Live rows are drawn in batches; wait for one.
const batch = () => new Promise((resolve) => setTimeout(resolve, 80));

// Moves to a page as a new test starts, leaving whatever the last test left unsaved.
async function open(hash) {
  globalThis.confirm = (question) => /离开/.test(question) || unexpected(question);
  env.go(hash);
  globalThis.confirm = unexpected;
  await settle();
  assert.deepEqual(failures, []);
}

test("navigation prioritizes requests and configuration and keeps advanced pages accessible", async () => {
  const links = env.byId.nav.querySelectorAll("a");
  assert.deepEqual(links.map((a) => a.textContent), ["请求", "代理", "规则", "预设", "日志"]);
  await open("#/rules");
  assert.equal(env.byId.nav.querySelector("a.active").textContent, "规则");
  assert.ok(env.byId.nav.querySelector(".nav-sep"), "the advanced pages follow a rule, with no heading");
});

test("profiles: a row per profile, connection, details, save, stop and a failed start", async () => {
  await open("#/profiles");
  const row = main().querySelector(".row-head");
  assert.match(row.textContent, /a/);
  assert.match(row.textContent, /18001/);
  assert.match(main().querySelector(".connection").textContent, /18001/);
  assert.ok(row.querySelector(".dot.ok"));
  assert.match(main().querySelector(".connection .command").textContent, /curl -i http:\/\/127\.0\.0\.1:18001/);
  assert.ok(!main().textContent.includes("null"));
  row.click();
  await settle();
  assert.match(main().querySelector(".connection details .command").textContent, /mitmdump --mode/);
  const area = main().querySelector("textarea.yaml");
  change(area, "name: a\nmodes: []\n", "input");
  byText("button", "保存").click();
  await settle();
  const put = env.calls.findLast((c) => c.method === "PUT");
  assert.deepEqual(put.body, { text: "name: a\nmodes: []\n", version: "v1" });
  await open("#/requests");
  await open("#/profiles"); // the mark and the address do not depend on the open editor
  assert.equal(main().querySelector(".row-head .warn-text").getAttribute("title"), "需重启");
  assert.match(main().querySelector(".row-head .ports").textContent, /18001/);
  assert.match(main().querySelector(".connection .command").textContent, /127\.0\.0\.1:18001/);

  byText("button", "停止").click();
  await settle();
  assert.equal(main().querySelector(".row-head .warn-text"), null, "nothing runs: nothing to restart");
  assert.match(main().querySelector(".connection .command").textContent, /127\.0\.0\.1:18077/);
  profileMore = {};
  assert.ok(env.calls.some((c) => c.url === "/api/profiles/a/stop"));
  byText("button", "启动").click();
  await settle();
  assert.match(main().querySelector(".error-box").textContent, /Address already in use/);
  profileState = "running";
});

test("profiles: live status events update the dot", async () => {
  await open("#/profiles");
  const [events] = FakeEventSource.open("/api/events");
  events.emit("status", JSON.stringify({ ...STATUS, state: "exited", exit_code: 1 }));
  assert.ok(main().querySelector(".dot.bad"));
});

test("profiles: new proxy offers three ways to connect, with a default name", async () => {
  await open("#/profiles");
  byText("button", "新建代理").click();
  await settle();
  const form = main().querySelector("form.create");
  const kinds = all("form.create .kinds button");
  assert.deepEqual(kinds.map((b) => b.querySelector("span").textContent), ["改 Base URL（反向代理）", "设置 HTTP 代理（正向代理）", "只记录不注入"]);
  assert.deepEqual(kinds.map((b) => b.getAttribute("aria-checked")), ["true", "false", "false"]);
  const name = form.querySelector('input[aria-label="代理名称"]');
  for (const origin of ["", "https://api.example.com", "https://real.test/path"]) {
    const start = env.calls.length;
    change(form.querySelector("textarea"), origin);
    form.dispatchEvent(new Event("submit"));
    await settle();
    assert.equal(env.calls.length, start, "invalid origin must not be submitted");
  }
  change(form.querySelector("textarea"), "http://127.0.0.1:9000\n");
  assert.equal(name.placeholder, "127.0.0.1");
  form.dispatchEvent(new Event("submit"));
  await settle();
  let post = env.calls.findLast((c) => c.method === "POST" && c.url === "/api/profiles");
  assert.deepEqual(post.body, { template: "reverse-single", name: "127.0.0.1", origins: ["http://127.0.0.1:9000"] });
  assert.match(env.byId.notice.textContent, /已创建「b」并设为当前代理/);

  byText("button", "新建代理").click();
  await settle();
  all("form.create .kinds button").find((b) => b.dataset.kind === "forward").click();
  assert.ok(main().querySelector("form.create textarea").closest("label").hidden, "a forward proxy needs no address");
  main().querySelector("form.create").dispatchEvent(new Event("submit"));
  await settle();
  post = env.calls.findLast((c) => c.method === "POST" && c.url === "/api/profiles");
  assert.deepEqual(post.body, { template: "forward-http", name: "forward", origins: [] });
});

test("profiles: a new proxy asks before it takes over rules an earlier one left", async () => {
  answerOverride = (method, url, body) =>
    method === "POST" && url === "/api/profiles" && !body.rules
      ? [409, { error: "ruleset b already holds rules", existing_rules: 2 }]
      : answer(method, url, body);
  const posts = () => env.calls.filter((c) => c.method === "POST" && c.url === "/api/profiles");
  try {
    for (const [choice, rules] of [["沿用这些规则", "keep"], ["从空规则开始", "new"]]) {
      await open("#/profiles");
      byText("button", "新建代理").click();
      await settle();
      const form = main().querySelector("form.create");
      const leftover = form.querySelector(".leftover");
      assert.ok(leftover.hidden);
      const name = form.querySelector('input[aria-label="代理名称"]');
      change(form.querySelector("textarea"), "http://127.0.0.1:9000");
      change(name, "b", "input");
      form.dispatchEvent(new Event("submit"));
      await settle();
      assert.ok(!leftover.hidden);
      assert.match(leftover.textContent, /同名的规则列表里还有 2 条规则/);
      change(name, "c", "input");
      assert.ok(leftover.hidden, "the question was about the other name");
      change(name, "b", "input");
      form.dispatchEvent(new Event("submit"));
      await settle();
      byText("button", choice).click();
      await settle();
      assert.deepEqual(posts().at(-1).body, { template: "reverse-single", name: "b", origins: ["http://127.0.0.1:9000"], rules });
      assert.equal(main().querySelector("form.create"), null);
    }
  } finally {
    answerOverride = null;
  }
});

test("workspace keeps a selected profile in browser storage and scopes the journal", async () => {
  const first = answer("GET", "/api/profiles")[1][0];
  const second = { ...first, name: "b", rulesets: [], modes: [{ forward: true, port: 18002 }], status: { ...first.status, name: "b", state: "stopped" } };
  answerOverride = (method, url) => url === "/api/profiles" ? [200, [first, second]] : answer(method, url);
  try {
    await open("#/profiles");
    const picker = () => env.byId.workspace.querySelector("select");
    const current = () => main().querySelector(".row.current .row-head strong").textContent;
    change(picker(), "b");
    await settle();
    assert.equal(JSON.parse(env.window.localStorage.getItem("devtest.profile")), "b");
    // Spec §8: every profile keeps its row (name, ports, state, start and stop).
    const heads = all(".row-head");
    assert.deepEqual(heads.map((head) => head.querySelector("strong").textContent), ["a", "b"]);
    assert.match(heads[0].textContent, /18001/);
    assert.match(heads[1].textContent, /18002/);
    assert.ok(heads.every((head) => head.querySelector("button.start, button.stop")));
    assert.equal(current(), "b");
    assert.equal(all(".connection-mode").length, 1, "only the current profile shows how to connect");
    const connect = main().querySelector(".row.current .connection-mode").textContent;
    assert.match(connect, /18002/);
    // The CA comes from the UI the browser is on, whatever its port; any client OS.
    assert.ok(connect.includes("curl -o devtest-ca.pem http://127.0.0.1:8123/ca.pem"), connect);
    assert.doesNotMatch(main().textContent, /Mac|macOS|:8000/);
    byText("button", "设为当前").click();
    await settle();
    assert.equal(picker().value, "a");
    assert.equal(current(), "a");
    change(picker(), "b");
    await settle();
    await open("#/requests");
    assert.equal(picker().value, "b");
    assert.ok(env.calls.some(({ url }) => url === "/api/requests?limit=200&profile=b"));
  } finally {
    // Back to profile a even when an assertion failed, so later tests start from it.
    const picker = env.byId.workspace.querySelector("select");
    if (picker && picker.value !== "a") {
      change(picker, "a");
      await settle();
    }
    answerOverride = null;
  }
});

test("rules: each rule says who, when and what in fixed fields, edits and saves data", async () => {
  await open("#/rules");
  assert.equal(main().querySelector("aside.side"), null, "no rule-list column");
  const cards = all(".card");
  assert.equal(cards.length, 2);
  assert.ok(cards[1].classList.contains("disabled"));
  assert.match(cards[0].querySelector(".summary").textContent, /^POST \/fail：每 2 次有一次，前 1 次返回 503，然后 2 次先等 1 秒再预设 500-internal，然后 1 次预设 slow-3s，之后一直这样$/);
  assert.deepEqual(cards[0].querySelectorAll("h3").map((x) => x.textContent), ["哪些请求", "什么时候", "做什么"]);
  assert.deepEqual(cards[0].querySelectorAll("select.action").map((s) => s.value), ["respond", "delay_before", "use:action/500-internal", "use:action/slow-3s"]);
  assert.equal(cards[1].querySelectorAll(".condition").length, 2);
  assert.ok(byText(".or", "或"));

  // Edit a field, toggle a rule, add a step, then save the data.
  change(cards[0].querySelector('[data-path="rules.0.sequence.0.status"] input'), "429");
  assert.match(cards[0].querySelector(".summary").textContent, /前 1 次返回 429/, "the summary follows the edit");
  cards[1].querySelector(".switch input").checked = true;
  cards[1].querySelector(".switch input").dispatchEvent(new Event("change"));
  await settle();
  byText("button", "+ 步骤").click();
  await settle();
  byText("button", "保存").click();
  await settle();
  const put = env.calls.findLast((c) => c.method === "PUT");
  const expected = structuredClone(RULESET);
  expected.rules[0].sequence[0].status = 429;
  expected.rules[0].sequence.push({ action: "respond", status: 503 });
  delete expected.rules[1].enabled;
  assert.deepEqual(put.body, { data: expected, version: "v1" });
  assert.match(notice(), /已保存/);
});

test("rules: a problem marks its field and steps move with buttons", async () => {
  await open("#/rules");
  assert.ok(byText("button", "保存").disabled, "nothing to save yet");
  change(all(".card")[0].querySelector('[data-path="rules.0.sequence.0.status"] input'), "999");
  putRuleset.push([422, { error: "invalid", problems: [PROBLEM] }]);
  byText("button", "保存").click();
  await settle();
  assert.match(main().querySelector(".problems").textContent, /status must be/);
  const bad = main().querySelector(".bad");
  assert.ok(bad, "the field with the problem is marked");
  assert.equal(bad.closest("[data-path]").getAttribute("data-path"), "rules.0.sequence.0.status");
  const faults = () => all(".card")[0].querySelectorAll(".steps > .step").filter((s) => !s.classList.contains("add")).map((s) => s.querySelector("select.action").value);
  all(".card")[0].querySelectorAll('[data-move="down"]')[0].click();
  assert.deepEqual(faults(), ["delay_before", "respond", "use:action/slow-3s"]);
  all(".card")[0].querySelectorAll('[data-move="up"]')[2].click();
  assert.deepEqual(faults(), ["delay_before", "use:action/slow-3s", "respond"]);
  assert.equal(main().querySelector(".palette"), null, "no drag palette");
});

test("rules: switching a fault keeps the parameters both have; presets come from the same list", async () => {
  rulesetData = { version: 2, rules: [{ id: "x", sequence: [{ action: "timeout", seconds: 5, repeat: 2 }] }] };
  try {
    await openRules();
    const fault = () => all(".card")[0].querySelector("select.action");
    change(fault(), "delay_before");
    assert.equal(all(".card")[0].querySelector('[data-path="rules.0.sequence.0.seconds"] input').value, "5");
    change(fault(), "malform");
    assert.equal(all(".card")[0].querySelector('[data-path="rules.0.sequence.0.content_type"]'), null, "only for the wrong content type");
    change(all(".card")[0].querySelector('[data-path="rules.0.sequence.0.kind"] select'), "wrong_content_type");
    change(all(".card")[0].querySelector(".action-row select.adder"), "content_type");
    change(all(".card")[0].querySelector('[data-path="rules.0.sequence.0.content_type"] input'), "text/html");
    byText("button", "保存").click();
    await settle();
    assert.deepEqual(env.calls.findLast((c) => c.method === "PUT").body.data.rules[0].sequence,
      [{ action: "malform", kind: "wrong_content_type", content_type: "text/html", repeat: 2 }]);
    change(fault(), "use:action/slow-3s");
    byText("button", "保存").click();
    await settle();
    assert.deepEqual(env.calls.findLast((c) => c.method === "PUT").body.data.rules[0].sequence, [{ use: "action/slow-3s", repeat: 2 }]);
  } finally {
    rulesetData = RULESET;
  }
});

test("rules: conditions, when, stacking and more options are all fixed controls", async () => {
  await open("#/rules");
  const card = () => all(".card")[0];
  change(card().querySelector('.field.path select'), "prefix");
  change(card().querySelector(".condition select.adder"), "use");
  change(card().querySelector(".condition select.adder"), "headers");
  change(card().querySelector('[data-path="rules.0.match.headers"] textarea'), "x-tenant: t1");
  assert.equal(card().querySelector('[data-path="rules.0.trigger.every_nth"] input').value, "2");
  change(card().querySelector('[data-path="rules.0.trigger.start_at"] input'), "3");
  change(card().querySelector('[data-path="rules.0.trigger.probability"] input'), "25");
  change(card().querySelector('[data-path="rules.0.trigger.window"] select'), "fail_for");
  byText("button", "+ 叠加").click();
  change(card().querySelector('.more [data-path="rules.0.scope"] select'), "header");
  const phase = card().querySelector('.more [data-path="rules.0.phase"] input');
  phase.checked = true;
  phase.dispatchEvent(new Event("change"));
  assert.match(card().querySelector(".summary").textContent, /^POST \/fail 及子路径（预设 writes，另有条件）：最初 30 秒内，第 3 次起，每 2 次有一次，约 25% 的请求，前 1 次先等 1 秒再返回 503/);
  byText("button", "保存").click();
  await settle();
  const rule = env.calls.findLast((c) => c.method === "PUT").body.data.rules[0];
  assert.deepEqual(rule.match, { path: "/fail*", methods: ["POST"], use: "match/writes", headers: { "x-tenant": "t1" } });
  assert.deepEqual(rule.trigger, { every_nth: 2, start_at: 3, probability: 0.25, window: { fail_for: 30 } });
  assert.deepEqual(rule.sequence[0], { actions: [{ action: "respond", status: 503 }, { action: "delay_before", seconds: 1 }] });
  assert.equal(rule.scope, "header:X-Test-Id");
  assert.equal(rule.phase, "response");
});

test("rules: YAML view goes through the server's check", async () => {
  await open("#/rules");
  main().querySelector(".sets li").click();
  await settle();
  byText("button", "YAML").click();
  await settle();
  assert.equal(main().querySelector("textarea.yaml").value, RULESET_TEXT);
  change(main().querySelector("textarea.yaml"), "version: 2\nrules: []\n", "input");
  byText("button", "表单").click();
  await settle();
  const check = env.calls.findLast((c) => c.url === "/api/rulesets/main/check");
  assert.deepEqual(check.body, { text: "version: 2\nrules: []\n" });
  assert.equal(all(".card").length, 2);
});

test("snippets: three columns, user snippets edit and copy", async () => {
  await open("#/snippets");
  assert.deepEqual(all(".column h2").map((e) => e.textContent), ["匹配", "故障", "组合"]);
  assert.ok(main().querySelector(".dot.user"));
  byText(".chip", "slow-3s").click();
  await settle();
  change(main().querySelector("textarea.yaml"), "action: delay_before\nseconds: 4\n", "input");
  byText("button", "保存").click();
  await settle();
  assert.deepEqual(env.calls.findLast((c) => c.method === "PUT").body, { text: "action: delay_before\nseconds: 4\n", version: "s1" });
  byText(".chip", "writes").click();
  await settle();
  assert.ok(main().querySelector("pre.code"), "builtin snippets are read-only");
  byText("button", "复制为新预设").click();
  await settle();
  const put = env.calls.findLast((c) => c.method === "PUT");
  assert.equal(put.url, "/api/snippets/match/writes-copy");
  assert.equal(put.body.version, null);
});

test("snippets: presets in sub-folders are grouped by folder and opened by their path", async () => {
  const nested = { kind: "action", name: "elvin/http/retry 503", source: "user", text: "action: respond\nstatus: 503\n", version: "n1", data: {}, problems: [] };
  answerOverride = (method, url) => {
    if (method === "GET" && url === "/api/snippets") {
      return [200, { match: [], combo: [], action: [
        { name: "500-internal", source: "builtin", replaces_builtin: false },
        { name: "elvin/http/retry 503", folder: "elvin/http", source: "user", replaces_builtin: false },
        { name: "elvin/slow", folder: "elvin", source: "user", replaces_builtin: false },
      ] }];
    }
    if (url === "/api/snippets/action/elvin/http/retry%20503") return [200, nested];
    return answer(method, url);
  };
  try {
    await open("#/snippets");
    const rows = all(".column")[1].querySelectorAll("li").map((li) => [li.className, li.textContent.trim()]);
    assert.deepEqual(rows, [
      ["", "500-internal"],
      ["folder", "elvin/"],
      ["nested", "slow"],
      ["folder", "elvin/http/"],
      ["nested", "retry 503"],
    ]);
    byText(".chip", "retry 503").click();
    await settle();
    assert.equal(env.calls.findLast((c) => c.method === "GET").url, "/api/snippets/action/elvin/http/retry%20503");
    assert.match(main().querySelector(".detail h2").textContent, /elvin\/http\/retry 503$/);
  } finally {
    answerOverride = null;
  }
});

test("snippets: the addon's source is highlighted and read-only under its fold", async () => {
  await open("#/snippets");
  const fold = main().querySelector("details.sources");
  assert.equal(fold.querySelector("pre.code"), null, "read only when opened");
  fold.open = true;
  fold.dispatchEvent(new Event("toggle"));
  await settle();
  assert.ok(main().querySelector(".t-kw"));
  assert.equal(all("details.sources pre.code").length, 1, "the addon only: presets show on their own");
  assert.match(main().querySelector("pre.code").textContent, /DevtestAddon/);
  assert.equal(all("textarea").length, 0);
});

test("requests: table, live rows, filters, pause and counters", async () => {
  await open("#/requests");
  const rows = () => all("tbody tr").filter((r) => !r.classList.contains("details") && r.closest("table.requests"));
  assert.equal(rows().length, 1);
  assert.match(rows()[0].textContent, /03:04:05.678/);
  rows()[0].click();
  // The body is shown as text, never as markup.
  assert.ok(main().textContent.includes("<script>alert(1)</script>"));
  const [events] = FakeEventSource.open("/api/events");
  events.emit("request", JSON.stringify({ ...ENTRY, id: "e2", status: 200 }));
  await batch();
  assert.equal(rows().length, 2);
  main().querySelector('input[placeholder="状态"]').value = "5xx";
  main().querySelector('input[placeholder="状态"]').dispatchEvent(new Event("change"));
  await settle();
  assert.equal(env.calls.findLast((c) => c.url.startsWith("/api/requests")).url, "/api/requests?limit=200&profile=a&status=5xx");
  events.emit("request", JSON.stringify({ ...ENTRY, id: "e3", status: 200 }));
  await batch();
  assert.equal(rows().length, 1, "a live row that does not match the filter is left out");
  byText("button", "暂停接收").click();
  events.emit("request", JSON.stringify({ ...ENTRY, id: "e4" }));
  await batch();
  assert.equal(rows().length, 1);
  assert.ok(byText("button", "继续接收（1）"));
  byText("button", "继续接收（1）").click();
  await batch();
  assert.equal(rows().length, 2);

  await new Promise((resolve) => setTimeout(resolve, 2100)); // the counter poll
  const counter = main().querySelector(".counters-table tbody tr");
  assert.match(counter.textContent, /全部请求.*慢响应 \+ 返回状态码/);
  counter.querySelector("button").click();
  await settle();
  assert.deepEqual(env.calls.findLast((c) => c.url === "/api/profiles/a/reset").body, { rule: "r", scope: "global" });
  byText("button", "全部重置").click();
  await settle();
  assert.deepEqual(env.calls.findLast((c) => c.url === "/api/profiles/a/reset").body, {});
});

test("logs: tail, follow, search and history", async () => {
  await open("#/logs");
  const log = main().querySelector("pre.log");
  assert.equal(log.textContent, "line 1\nline 2");
  const [follow] = FakeEventSource.open("/api/logs/a/requests.log/follow");
  follow.emit("line", "line 3");
  assert.equal(log.textContent, "line 1\nline 2\nline 3");
  change(main().querySelector('input[type="search"]'), "found");
  await settle();
  assert.equal(log.textContent, "found it");
  const links = all(".history a").map((a) => a.getAttribute("href"));
  assert.deepEqual(links, ["/api/logs/a/requests.log?download=1", "/api/logs/a/requests.log.1?download=1"]);
  assert.match(main().querySelector(".history").textContent, /10.0 MB/);
});

test("leaving a page closes its live streams", async () => {
  await open("#/requests");
  assert.equal(FakeEventSource.open("/api/events").length, 1);
  await open("#/snippets");
  assert.equal(FakeEventSource.open("/api/").length, 0);
  assert.deepEqual(failures, []);
});

// A confirm() that answers `yes` and records what was asked.
function asking(yes) {
  const asked = [];
  globalThis.confirm = (question) => (asked.push(question), yes);
  return asked;
}

async function openRules() {
  await open("#/rules");
  main().querySelector(".sets li").click();
  await settle();
}

const statusField = () => all(".card")[0].querySelector('[data-path="rules.0.sequence.0.status"] input');

test("rules: a multi-line value gets a text box and keeps its lines", async () => {
  rulesetData = { version: 2, rules: [{ id: "x", sequence: [{ action: "respond", status: 500, body: "a\nb" }] }] };
  try {
    await openRules();
    const body = all(".card")[0].querySelector('[data-path="rules.0.sequence.0.body"] textarea');
    assert.ok(body, "a textarea, not an input");
    assert.equal(body.value, "a\nb");
    change(body, "a\nb\nc");
    byText("button", "保存").click();
    await settle();
    assert.deepEqual(env.calls.findLast((c) => c.method === "PUT").body.data.rules[0].sequence[0], { action: "respond", status: 500, body: "a\nb\nc" });
  } finally {
    rulesetData = RULESET;
  }
});

test("rules: a save that lost a race asks to reload", async () => {
  await openRules();
  change(statusField(), "418");
  putRuleset.push([409, { error: "the file changed since it was read; reload it first" }]);
  const asked = asking(true);
  const before = env.calls.filter((c) => c.url === "/api/rulesets/main" && c.method === "GET").length;
  byText("button", "保存").click();
  await settle();
  assert.equal(asked.length, 1, "asked once; the reload does not ask again about the same edit");
  assert.match(asked[0], /文件已在别处修改/);
  assert.equal(env.calls.filter((c) => c.url === "/api/rulesets/main" && c.method === "GET").length, before + 1);
  assert.equal(statusField().value, "503", "reloaded from the server");
  asking(true);
});

test("rules: declining the reload keeps the edit", async () => {
  await openRules();
  change(statusField(), "418");
  putRuleset.push([409, { error: "the file changed since it was read; reload it first" }]);
  asking(false);
  byText("button", "保存").click();
  await settle();
  assert.equal(statusField().value, "418");
  assert.match(notice(), /保存前需要重新加载/);
  asking(true);
});

test("rules: saving from the form warns before dropping comments", async () => {
  rulesetText = "# keep me\nversion: 2\n";
  try {
    await openRules();
    change(statusField(), "418");
    const asked = asking(false);
    const puts = env.calls.filter((c) => c.method === "PUT").length;
    byText("button", "保存").click();
    await settle();
    assert.match(asked[0], /注释/);
    assert.equal(env.calls.filter((c) => c.method === "PUT").length, puts, "nothing was saved");
  } finally {
    rulesetText = RULESET_TEXT;
    globalThis.confirm = unexpected;
  }
});

test("rules: an unsaved edit holds the page until the user agrees to leave", async () => {
  await openRules();
  change(statusField(), "418");
  const asked = asking(false);
  env.go("#/snippets");
  await settle();
  assert.match(asked[0], /未保存/);
  assert.equal(env.location.hash, "#/rules");
  assert.ok(main().querySelector(".card"), "still on the rules page");
  asking(true);
  env.go("#/snippets");
  await settle();
  assert.equal(all(".card").length, 0);
});

test("rules: a rule that recent requests show as shadowed is marked", async () => {
  recentEntries = [{ ...ENTRY, shadowed: [{ rule: "m", ruleset: "main" }, { rule: "r", ruleset: "other" }] }];
  try {
    await openRules();
    const [first, second] = all(".card");
    assert.equal(first.querySelector(".shadowed"), null, "same id, other ruleset");
    assert.ok(second.querySelector(".shadowed"));
  } finally {
    recentEntries = [ENTRY];
  }
});

test("profiles: status events while the editor loads leave one editor that keeps typing", async () => {
  await open("#/profiles");
  const start = env.calls.length;
  const release = hold("GET /api/profiles/a");
  main().querySelector(".row-head").click();
  await settle();
  const [events] = FakeEventSource.open("/api/events");
  events.emit("status", JSON.stringify({ ...STATUS, state: "stopping" }));
  events.emit("status", JSON.stringify({ ...STATUS, state: "running" }));
  release();
  await settle();
  assert.equal(env.calls.slice(start).filter((c) => c.method === "GET" && c.url === "/api/profiles/a").length, 1);
  const area = main().querySelector("textarea.yaml");
  change(area, "name: a\n# typing\n", "input");
  events.emit("status", JSON.stringify({ ...STATUS, state: "exited", exit_code: 0 }));
  await settle();
  assert.equal(all("textarea.yaml").length, 1);
  assert.equal(main().querySelector("textarea.yaml"), area, "the same box");
  assert.equal(area.value, "name: a\n# typing\n");
  assert.ok(main().querySelector(".dot.off, .dot.bad"));
  asking(true);
});

test("leaving a page before it has loaded draws nothing of it and leaves no stream", async () => {
  const release = hold("GET /api/logs/a/requests.log");
  env.go("#/logs");
  await settle();
  env.go("#/profiles");
  release();
  await settle();
  assert.equal(main().children.length, 1);
  assert.equal(main().querySelector("h1").textContent, "代理");
  assert.equal(FakeEventSource.open("/api/logs/").length, 0);
  assert.equal(main().querySelectorAll("pre.log").length, 0);
});

test("logs: opening twice quickly keeps only the latest view and one stream", async () => {
  await open("#/logs");
  const release = hold("GET /api/logs/a/requests.log");
  const select = main().querySelector("select");
  select.dispatchEvent(new Event("change", { bubbles: true }));
  select.dispatchEvent(new Event("change", { bubbles: true }));
  await settle();
  release();
  await settle();
  assert.equal(FakeEventSource.open("/api/logs/a/requests.log/follow").length, 1);
  assert.equal(main().querySelectorAll("pre.log").length, 1);
  assert.equal(main().querySelector("pre.log").textContent, "line 1\nline 2");
});

test("logs: lines that arrive while the tail loads are not shown twice", async () => {
  const release = hold("GET /api/logs/a/requests.log");
  env.go("#/logs");
  await settle();
  const [follow] = FakeEventSource.open("/api/logs/a/requests.log/follow");
  follow.emit("line", "line 2");
  follow.emit("line", "line 3");
  release();
  await settle();
  assert.equal(main().querySelector("pre.log").textContent, "line 1\nline 2\nline 3");
});

test("requests: the table says what was injected and names a missing response", async () => {
  recentEntries = [
    { ...ENTRY, id: "t", actions: ["timeout"], status: null, outcome: "timeout", resp_headers: undefined, resp_body: undefined },
    { ...ENTRY, id: "p", rule: null, actions: [], hits: [], status: 200, upstream_called: true },
    ENTRY,
  ];
  try {
    await open("#/requests");
    const rows = all("table.requests tbody tr").filter((r) => !r.classList.contains("details"));
    assert.deepEqual(all("table.requests th").map((th) => th.textContent), ["时间", "方法", "请求路径", "注入", "状态", "耗时", ""]);
    assert.deepEqual(rows.map((r) => r.querySelector("td.injected").textContent), ["返回 503 · 第 1 次", "放行", "超时 · 第 1 次"]);
    assert.deepEqual(rows.map((r) => r.querySelector("td.status").textContent), ["503", "200", "无响应"]);
    assert.equal(rows[2].querySelector("td.status").getAttribute("title"), "超时");
    byText("button", "详情").click();
    await settle();
    assert.match(main().querySelector("tr.details").textContent, /r  第 1 次  已注入  第 1 步/);
  } finally {
    recentEntries = [ENTRY];
  }
});

test("requests: when loads overlap, the latest filter wins and no live row is lost", async () => {
  await open("#/requests");
  const rows = () => all("tbody tr").filter((r) => !r.classList.contains("details") && r.closest("table.requests"));
  // The first load (5xx) answers after the second (2xx).
  answerOverride = async (method, url) => {
    if (url.includes("status=5xx")) {
      await new Promise((resolve) => setTimeout(resolve, 40));
      return [200, [ENTRY]];
    }
    if (url.includes("status=2xx")) return [200, [{ ...ENTRY, id: "ok", status: 200 }]];
    return answer(method, url);
  };
  try {
    const status = main().querySelector('input[placeholder="状态"]');
    change(status, "5xx");
    change(status, "2xx");
    const [events] = FakeEventSource.open("/api/events");
    events.emit("request", JSON.stringify({ ...ENTRY, id: "live", status: 204 }));
    await new Promise((resolve) => setTimeout(resolve, 60));
    await batch();
    assert.deepEqual(failures, []);
    assert.deepEqual(rows().map((r) => r.querySelector("td.status").textContent), ["204", "200"]);
  } finally {
    answerOverride = null;
  }
});

test("profiles: text typed while a save is on its way stays unsaved", async () => {
  await open("#/profiles");
  main().querySelector(".row-head").click();
  await settle();
  const area = () => main().querySelector("textarea.yaml");
  change(area(), "name: a\n", "input");
  const release = hold("PUT /api/profiles/a");
  byText("button", "保存").click();
  await settle();
  change(area(), "name: a\n# more\n", "input");
  release();
  await settle();
  assert.equal(area().value, "name: a\n# more\n");
  assert.equal(byText("button", "保存").disabled, false);
  const asked = asking(false);
  env.go("#/snippets");
  await settle();
  assert.match(asked[0], /未保存/);
  asking(true);
  env.go("#/snippets");
  await settle();
  globalThis.confirm = unexpected;
});

test("profiles: a file that fails to load is not asked for again on every status event", async () => {
  await open("#/profiles");
  const start = env.calls.length;
  answerOverride = (method, url) => (method === "GET" && url === "/api/profiles/a" ? [500, { error: "boom" }] : answer(method, url));
  try {
    main().querySelector(".row-head").click();
    await settle();
    const [events] = FakeEventSource.open("/api/events");
    events.emit("status", JSON.stringify({ ...STATUS, state: "exited", exit_code: 0 }));
    events.emit("status", JSON.stringify({ ...STATUS, state: "running" }));
    await settle();
    assert.equal(env.calls.slice(start).filter((c) => c.method === "GET" && c.url === "/api/profiles/a").length, 1);
  } finally {
    answerOverride = null;
  }
});

test("requests: create a retry scene and verify all matching statuses in this round", async () => {
  const old = { ...ENTRY, url: "http://127.0.0.1:18001/v1/x.2?debug=1" };
  recentEntries = [old];
  try {
    await open("#/requests");
    assert.equal(byText("button", "发送测试请求"), undefined, "only synthetic demo can send");
    byText("button", "从请求创建规则").click();
    const form = main().querySelector("form.recipe");
    assert.equal(form.querySelector('input[name="path"]').value, "/v1/x.2");
    assert.equal(form.querySelector('input[name="method"]').value, "POST");
    assert.equal(form.querySelector('select[name="set"]'), null, "one rule list: no list to pick");
    change(form.querySelector('input[name="n"]'), "1");
    change(form.querySelector('input[name="value-0"]'), "429");
    form.dispatchEvent(new Event("submit"));
    await settle();
    const rules = env.calls.findLast((c) => c.method === "PUT").body.data.rules;
    assert.deepEqual(rules.map((rule) => rule.id), ["retry-1", "r", "m"], "the newest scene rule comes first");
    assert.deepEqual(rules[0], {
      id: "retry-1", match: { methods: ["POST"], path: "/v1/x.2" },
      sequence: [{ action: "respond", status: 429, repeat: 1 }], after_sequence: "passthrough",
    });
    assert.match(main().querySelector(".next-request").textContent, /下一次请求：返回 429/);
    assert.match(main().querySelector(".run-summary h1").textContent, /POST \/v1\/x\.2：前 1 次返回 429，之后放行/);
    const [events] = FakeEventSource.open("/api/events");
    const entry = (id, more) => JSON.stringify({ ...old, id, ts: new Date().toISOString(), ...more });
    events.emit("request", entry("one", { rule: "retry-1", status: 429 }));
    events.emit("request", entry("other", { method: "GET", status: 404 }));
    events.emit("request", entry("two", { rule: null, status: 200 }));
    await batch();
    assert.equal(all("table.requests tbody tr").length, 2);
    assert.deepEqual(all(".round-steps li strong").map((s) => s.textContent), ["返回 429", "放行"]);
    assert.deepEqual(all(".round-steps li .state").map((s) => s.textContent), ["✓", "✓"]);
    assert.equal(all(".round-steps .run-pass").length, 2);
    byText("button", "检查本轮").click();
    await settle();
    const payload = env.calls.findLast((c) => c.url === "/api/verify").body;
    assert.deepEqual(payload, { profile: "a", path: "/v1/x.2", method: "POST", since: payload.since, count: 2, statuses: "429,200" });
    assert.ok(Date.parse(payload.since) > Date.parse(old.ts));
    const custom = main().querySelector("details.custom form.verify");
    for (const [name, value] of [["path", "/v1/x.2"], ["since", payload.since], ["method", "POST"], ["rule", ""], ["count", "2"], ["statuses", "429,200"]]) {
      assert.equal(custom.querySelector(`input[name="${name}"]`).value, value);
    }
    change(custom.querySelector('input[name="min_interval"]'), "0.5");
    custom.dispatchEvent(new Event("submit"));
    await settle();
    assert.deepEqual(env.calls.findLast((c) => c.url === "/api/verify").body, { ...payload, min_interval: 0.5 });
    assert.match(main().querySelector(".custom-check").textContent, /未通过/);
    assert.match(main().querySelector(".custom-check .command").textContent, /devtest verify/);
    byText("button", "重新开始本轮").click();
    await settle();
    assert.deepEqual(env.calls.findLast((c) => c.url === "/api/profiles/a/reset").body, { rule: "retry-1" }, "every scope of the scene's rule");
    assert.equal(all("table.requests tbody tr").length, 0);
  } finally {
    recentEntries = [ENTRY];
  }
});

test("requests: a scene sentence says other faults, extra steps, every nth and a path prefix", async () => {
  try {
    await sceneFromFixture();
    byText("button", "修改场景").click();
    let form = main().querySelector("form.recipe");
    change(form.querySelector('input[name="n"]'), "1");
    byText("button", "+ 再加一步").click();
    form = main().querySelector("form.recipe");
    assert.equal(form.querySelector('select[name="fault-1"]').value, "timeout");
    change(form.querySelector('input[name="value-1"]'), "5");
    change(form.querySelector('input[name="times-1"]'), "2");
    byText("button", "+ 再加一步").click();
    change(main().querySelector('select[name="fault-2"]'), "disconnect");
    assert.equal(byText("button", "+ 再加一步"), undefined, "three steps at most");
    main().querySelector("form.recipe").dispatchEvent(new Event("submit"));
    await settle();
    let saved = env.calls.findLast((c) => c.method === "PUT").body.data.rules[0];
    assert.deepEqual(saved.sequence, [
      { action: "respond", status: 503, repeat: 1 },
      { action: "timeout", seconds: 5, repeat: 2 },
      { action: "disconnect", mode: "reset", repeat: 1 },
    ]);
    assert.deepEqual(all(".round-steps li strong").map((s) => s.textContent), ["返回 503", "挂起 5 秒后超时", "挂起 5 秒后超时", "断开连接", "放行"]);

    byText("button", "修改场景").click();
    form = main().querySelector("form.recipe");
    change(form.querySelector('select[name="mode"]'), "every");
    form = main().querySelector("form.recipe");
    assert.equal(form.querySelector('select[name="fault-1"]'), null, "one fault for every nth");
    change(form.querySelector('input[name="n"]'), "3");
    change(form.querySelector('select[name="fault-0"]'), "timeout");
    form.querySelector('input[name="prefix"]').checked = true;
    form.dispatchEvent(new Event("submit"));
    await settle();
    saved = env.calls.findLast((c) => c.method === "PUT").body.data.rules[0];
    assert.deepEqual(saved, {
      id: "retry-1", match: { methods: ["POST"], path: "/fail*" },
      trigger: { every_nth: 3 }, sequence: [{ action: "timeout", seconds: 30 }], after_sequence: "repeat_last",
    });
    assert.match(main().querySelector(".run-summary h1").textContent, /POST \/fail 及子路径：每 3 次有一次挂起 30 秒后超时/);
    byText("button", "检查本轮").click();
    await settle();
    const payload = env.calls.findLast((c) => c.url === "/api/verify").body;
    assert.deepEqual(payload, { profile: "a", rule: "retry-1", method: "POST", since: payload.since, count: 3, statuses: "200,200,timeout" });

    byText("button", "修改场景").click();
    form = main().querySelector("form.recipe");
    change(form.querySelector('select[name="mode"]'), "random");
    main().querySelector("form.recipe").dispatchEvent(new Event("submit"));
    await settle();
    assert.equal(byText("button", "检查本轮"), undefined);
    assert.match(main().querySelector(".next-request").textContent, /不做检查/);
  } finally {
    rulesetData = RULESET;
  }
});

// Starts a scene from the fixture request (POST /fail), whatever round an earlier test left.
async function sceneFromFixture() {
  await open("#/requests");
  const history = byText("button", "查看历史请求");
  if (history && history.textContent === "查看历史请求") {
    history.click();
    await settle();
  }
  all("button.create-from")[0].click();
  main().querySelector("form.recipe").dispatchEvent(new Event("submit"));
  await settle();
}

const RETRY = {
  id: "retry-1",
  match: { methods: ["POST"], path_regex: "/fail" },
  sequence: [{ action: "respond", status: 503, repeat: 2 }],
  after_sequence: "passthrough",
};

test("requests: changing a scene never rewrites a rule refined in the advanced editor", async () => {
  try {
    await sceneFromFixture();
    // The user then refines the rule on the rules page.
    const refined = {
      ...RETRY,
      match: { ...RETRY.match, headers: { "X-Tenant": "t1" } },
      scope: "header:X-Run",
      trigger: { start_at: 2 },
      sequence: [...RETRY.sequence, { action: "timeout", seconds: 10 }],
    };
    rulesetData = { version: 2, rules: [refined] };
    await open("#/requests");
    assert.match(main().querySelector(".next-request").textContent, /规则页细化/);
    const puts = env.calls.filter((c) => c.method === "PUT").length;
    byText("button", "修改场景").click();
    const form = main().querySelector("form.recipe");
    change(form.querySelector('input[name="n"]'), "3");
    form.dispatchEvent(new Event("submit"));
    await settle();
    assert.equal(env.calls.filter((c) => c.method === "PUT").length, puts, "the refined rule is not saved over");
    assert.match(notice(), /规则页/);
    byText("button", "重新开始本轮").click();
    await settle();
    assert.deepEqual(env.calls.findLast((c) => c.url === "/api/profiles/a/reset").body, { rule: "retry-1" });
  } finally {
    rulesetData = RULESET;
  }
});

test("requests: a scene follows sentence-sized edits made in the advanced editor", async () => {
  try {
    await sceneFromFixture();
    rulesetData = { version: 2, rules: [{ ...RETRY, sequence: [{ action: "respond", status: 500, repeat: 3 }] }] };
    await open("#/requests");
    assert.deepEqual(all(".round-steps li strong").map((s) => s.textContent), ["返回 500", "返回 500", "返回 500", "放行"]);
    byText("button", "修改场景").click();
    const form = main().querySelector("form.recipe");
    assert.equal(String(form.querySelector('input[name="n"]').value), "3");
    change(form.querySelector('input[name="value-0"]'), "502");
    form.dispatchEvent(new Event("submit"));
    await settle();
    const saved = env.calls.findLast((c) => c.method === "PUT").body.data.rules;
    assert.deepEqual(saved, [{ ...RETRY, match: { methods: ["POST"], path: "/fail" }, sequence: [{ action: "respond", status: 502, repeat: 3 }] }]);
  } finally {
    rulesetData = RULESET;
  }
});

test("requests: a round lists requests in the order they started, not the order they ended", async () => {
  await sceneFromFixture();
  const [events] = FakeEventSource.open("/api/events");
  const start = Date.now() + 10;
  const entry = (id, ms, more) => JSON.stringify({ ...ENTRY, id, ts: new Date(start + ms).toISOString(), rule: "retry-1", ...more });
  // Two 503s, then the upstream's answer; the last one ended first.
  events.emit("request", entry("third", 2000, { rule: null, actions: [], hits: [], status: 200 }));
  events.emit("request", entry("first", 0, {}));
  events.emit("request", entry("second", 1000, {}));
  await batch();
  assert.deepEqual(all("table.requests td.status").map((td) => td.textContent), ["200", "503", "503"], "newest first");
  assert.deepEqual(all(".round-steps li .state").map((s) => s.textContent), ["✓", "✓", "✓"]);
  events.emit("request", entry("hung", 3000, { actions: ["timeout"], status: null, outcome: "timeout", client_left: true }));
  await batch();
  assert.equal(all("table.requests td.status")[0].getAttribute("title"), "超时 · 客户端先断开");
});

test("requests: a round starts when the proxy reset the counters, not on the browser clock", async () => {
  const at = "2026-12-12T05:00:00.000Z"; // the proxy's clock, unlike the browser's
  answerOverride = (method, url, body) =>
    method === "POST" && url === "/api/profiles/a/reset" ? [200, { removed: 1, at }] : answer(method, url, body);
  try {
    await sceneFromFixture();
    assert.match(main().querySelector(".run-actions").textContent, new RegExp(`本轮开始 ${new Date(at).toLocaleTimeString()}`));
    byText("button", "检查本轮").click();
    await settle();
    assert.equal(env.calls.findLast((c) => c.url === "/api/verify").body.since, at);
  } finally {
    answerOverride = null;
  }
});

for (const [label, answered] of [
  // The engine logs a rule whose terminal action lost to an earlier one (spec §3.3).
  ["an earlier rule shadows it", { rule: "early", actions: ["respond"], status: 500, shadowed: [{ rule: "retry-1", ruleset: "main" }] }],
  // After its failures the scene passes requests through, and a later rule may answer.
  ["a later rule answers after it", { rule: "late", actions: ["timeout"], status: null, outcome: "timeout" }],
]) {
  test(`requests: a scene says so instead of a forecast when ${label}`, async () => {
    await sceneFromFixture();
    const [events] = FakeEventSource.open("/api/events");
    const entry = (id, more) => JSON.stringify({ ...ENTRY, id, ts: new Date().toISOString(), ...more });
    // Its own rule, or a rule that only adds a delay, leaves the forecast alone.
    events.emit("request", entry(`${label}-own`, { rule: "retry-1", actions: ["respond"], status: 503 }));
    events.emit("request", entry(`${label}-delay`, { rule: "slow", actions: ["delay_before"], status: 200 }));
    await batch();
    assert.match(main().querySelector(".next-request").textContent, /下一次请求/);
    events.emit("request", entry(label, answered));
    await batch();
    const next = main().querySelector(".next-request");
    assert.match(next.textContent, new RegExp(`本轮请求被规则 ${answered.rule} 处理`));
    assert.doesNotMatch(next.textContent, /下一次请求/);
    assert.equal(next.querySelector("a").getAttribute("href"), "#/rules?set=main");
  });
}

test("demo: sends only the fixed synthetic request and reuses its demo rule", async () => {
  const name = "devtest-demo";
  const first = answer("GET", "/api/profiles")[1][0];
  const demo = { ...first, name, rulesets: [name, "main"] };
  const path = "/demo/orders";
  answerOverride = (method, url) => {
    if (url === "/api/profiles") return [200, [first, demo]];
    if (url === "/api/demo/start") return [200, { name }];
    if (url === "/api/demo/send") return [200, { status: 200 }];
    if (url === `/api/rulesets/${name}` && method === "GET") {
      // The demo rule as the sentence wrote it last time.
      const rule = { id: "retry-1", match: { methods: ["GET"], path_regex: path }, sequence: [{ action: "respond", status: 503, repeat: 2 }], after_sequence: "passthrough" };
      return [200, { version: "v", data: { version: 2, rules: [rule] } }];
    }
    if (url === `/api/rulesets/${name}`) return [200, { reloaded: [{ profile: name, ok: true }] }];
    if (url.startsWith(`/api/profiles/${name}/`)) return [200, { counters: [], removed: 0 }];
    if (url.startsWith("/api/requests?") && url.includes(`profile=${name}`)) {
      return [200, [{ ...ENTRY, profile: name, method: "GET", url: `http://127.0.0.1:8000${path}` }]];
    }
    return answer(method, url);
  };
  try {
    await open("#/requests");
    const launch = all(".run-advanced button").find((b) => b.textContent === "体验本地演示");
    assert.equal(launch.textContent, "体验本地演示");
    assert.ok(launch);
    launch.click();
    await settle();
    byText("button", "发送测试请求").click();
    await settle();
    assert.deepEqual(env.calls.findLast((c) => c.url === "/api/demo/send").body, {});
    byText("button", "从请求创建规则").click();
    const form = main().querySelector("form.recipe");
    assert.equal(form.querySelector('input[name="path"]').value, path);
    assert.equal(form.querySelector('input[name="path"]').getAttribute("readonly"), "");
    assert.equal(form.querySelector('select[name="set"]'), null, "the demo writes only its own rule list");
    form.dispatchEvent(new Event("submit"));
    await settle();
    assert.equal(env.calls.findLast((c) => c.method === "PUT").body.data.rules.length, 1);
    assert.equal(main().querySelector(".run-summary h1 .pill").textContent, "演示");
    assert.ok(all(".round-steps li").every((li) => li.classList.contains("pending")), "nothing sent yet");

    change(env.byId.workspace.querySelector("select"), "a");
    await settle();
  } finally {
    answerOverride = null;
  }
});

test("rules: going from an edited form to YAML warns about comments", async () => {
  rulesetText = "# keep me\nversion: 2\n";
  try {
    await openRules();
    change(statusField(), "418");
    const asked = asking(false);
    byText("button", "YAML").click();
    await settle();
    assert.match(asked[0], /注释/);
    assert.ok(main().querySelector(".card"), "still the form");
  } finally {
    rulesetText = RULESET_TEXT;
    asking(true);
    env.go("#/snippets");
    await settle();
    globalThis.confirm = unexpected;
  }
});

test("rules and snippets: switching away from an edit asks first", async () => {
  await openRules();
  change(statusField(), "418");
  let asked = asking(false);
  main().querySelector(".sets li").click();
  await settle();
  assert.match(asked[0], /未保存/);
  assert.equal(statusField().value, "418");
  asking(true);
  await open("#/snippets");
  byText(".chip", "slow-3s").click();
  await settle();
  change(main().querySelector("textarea.yaml"), "action: delay_before\n", "input");
  asked = asking(false);
  byText(".chip", "writes").click();
  await settle();
  assert.match(asked[0], /未保存/);
  assert.equal(main().querySelector("textarea.yaml").value, "action: delay_before\n");
  asking(true);
  env.go("#/snippets");
  await settle();
  globalThis.confirm = unexpected;
});

test("logs: a search asks the server once", async () => {
  await open("#/logs");
  const start = env.calls.length;
  // Enter in a search box fires "search" as well as "change".
  change(main().querySelector('input[type="search"]'), "found", "search");
  change(main().querySelector('input[type="search"]'), "found", "change");
  await settle();
  assert.equal(env.calls.slice(start).filter((c) => c.url.includes("?q=")).length, 1);
});
