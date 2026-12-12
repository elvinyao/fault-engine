// Pure helpers for the UI: no DOM, so they run under node's test runner too.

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

// {method, path, times, status} when ``rule`` is exactly what the request page's sentence
// says ("METHOD path: the first n times return status, then pass through"), else null: a rule
// refined in the advanced editor is never rewritten from the sentence.
export function retrySentence(rule) {
  if (!isMapping(rule)) return null;
  const { id, match, sequence, after_sequence = "passthrough", enabled = true, ...rest } = rule;
  if (typeof id !== "string" || Object.keys(rest).length || after_sequence !== "passthrough" || enabled !== true) return null;
  if (!isMapping(match)) return null;
  const { methods, path_regex, ...conditions } = match;
  if (Object.keys(conditions).length || !Array.isArray(methods) || methods.length !== 1 || typeof methods[0] !== "string") return null;
  if (typeof path_regex !== "string") return null;
  const path = path_regex.replace(/\\(.)/g, "$1");
  if (escapePath(path) !== path_regex) return null;
  if (!Array.isArray(sequence) || sequence.length !== 1 || !isMapping(sequence[0])) return null;
  const { action, status, repeat = 1, ...more } = sequence[0];
  if (Object.keys(more).length || action !== "respond" || !Number.isInteger(status) || !Number.isInteger(repeat)) return null;
  return { method: methods[0], path, times: repeat, status };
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
