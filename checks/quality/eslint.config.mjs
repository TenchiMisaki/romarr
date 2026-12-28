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
  {
    files: [".github/openrabbit/**/*.mjs"],
    languageOptions: { globals: globals.node },
    rules,
  },
];
