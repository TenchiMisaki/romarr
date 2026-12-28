import globals from "globals";

const rules = {
  "no-undef": "error",
  "no-unreachable": "error",
  "no-dupe-keys": "error",
  "no-duplicate-case": "error",
  "no-constant-condition": ["error", { checkLoops: false }],
};

export default [
  {
    files: ["desktop/chrome/**/*.js", "desktop/chrome-companion/**/*.js"],
    languageOptions: { globals: { ...globals.browser, ...globals.webextensions } },
    rules,
  },
  // Classic extension scripts deliberately load these shared helpers first.
  {
    files: ["desktop/chrome-companion/app.js", "desktop/chrome-companion/background.js", "desktop/chrome-companion/popup.js"],
    languageOptions: { globals: { ROMarrScanner: "readonly" } },
  },
  {
    files: ["desktop/chrome/navigation.js", "desktop/chrome/popup.js"],
    languageOptions: { globals: { serverProfile: "readonly" } },
  },
  {
    files: ["desktop/chrome/navigation.js", "desktop/chrome-companion/background.js"],
    languageOptions: { globals: { importScripts: "readonly" } },
  },
  // The standalone helpers also expose guarded CommonJS exports for Node tests.
  {
    files: ["desktop/chrome/validation.js", "desktop/chrome-companion/scanner.js"],
    languageOptions: { globals: { module: "readonly" } },
  },
  {
    files: [".github/openrabbit/**/*.mjs"],
    languageOptions: { globals: globals.node },
    rules,
  },
];
