// Interface language (spec §8.1): Japanese by default, English and Chinese on request.
// The Chinese text in the page scripts is the key; MESSAGES holds [Japanese, English] and,
// rarely, a third Chinese text when the key itself is not what Chinese readers see.
// The choice is kept in this browser (localStorage "devtest.lang"); changing it reloads the
// page, so labels built when a script loads are built again in the new language.

import { MESSAGES, SERVER_MESSAGES } from "./messages.js";

export const LANGS = [
  ["ja", "日本語"],
  ["en", "English"],
  ["zh", "中文"],
];
export const DEFAULT_LANG = "ja";
const KEY = "devtest.lang";
const COLUMN = { ja: 0, en: 1, zh: 2 };

function storage() {
  try {
    return globalThis.window?.localStorage ?? globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

function storedLang() {
  try {
    const value = JSON.parse(storage()?.getItem(KEY) ?? "null");
    return LANGS.some(([code]) => code === value) ? value : null;
  } catch {
    return null;
  }
}

export const lang = storedLang() || DEFAULT_LANG;

// Keeps the choice; the caller reloads the page.
export function setLang(code) {
  if (!LANGS.some(([c]) => c === code)) return false;
  try {
    storage()?.setItem(KEY, JSON.stringify(code));
  } catch {
    return false;
  }
  return true;
}

function fill(text, args) {
  return text.replace(/\{(\d+)\}/g, (all, i) => (Number(i) < args.length ? String(args[Number(i)]) : all));
}

// t("第 {0} 次", 3): the text in the current language, with {0}, {1}… filled in.
export function t(key, ...args) {
  const entry = MESSAGES[key];
  const text = entry?.[COLUMN[lang]] ?? key;
  return fill(text, args);
}

// A message the server sent (English) in the current language, when it is one we know.
export function serverText(message) {
  if (typeof message !== "string") return message;
  for (const [pattern, ...texts] of SERVER_MESSAGES) {
    const found = pattern.exec(message);
    if (found) return fill(texts[COLUMN[lang]], found.slice(1));
  }
  return message;
}
