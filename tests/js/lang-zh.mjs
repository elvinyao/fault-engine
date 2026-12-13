// Imported first by the tests that read the Chinese words: the scripts pick their language
// when they load (see src/devtest/ui/static/i18n.js), and these tests check Chinese.
globalThis.window ??= {};
globalThis.window.localStorage ??= {
  store: new Map([["devtest.lang", JSON.stringify("zh")]]),
  getItem(key) {
    return this.store.get(key) ?? null;
  },
  setItem(key, value) {
    this.store.set(key, String(value));
  },
};
