import js from "@eslint/js";

const eslintConfig = [
  {
    ignores: [".next/**", "node_modules/**", "next-env.d.ts"],
  },
  js.configs.recommended,
  {
    rules: {
      "no-unused-vars": ["error", { varsIgnorePattern: "^[A-Z]" }],
    },
  },
  {
    files: ["app/**/*.js"],
    languageOptions: {
      parserOptions: {
        ecmaFeatures: { jsx: true },
      },
      globals: {
        FormData: "readonly",
        Headers: "readonly",
        Response: "readonly",
        URL: "readonly",
        fetch: "readonly",
        process: "readonly",
        setTimeout: "readonly",
        clearTimeout: "readonly",
        TextDecoder: "readonly",
        window: "readonly",
      },
    },
  },
  {
    files: ["next.config.mjs", "eslint.config.mjs"],
    languageOptions: {
      globals: {
        process: "readonly",
      },
    },
  },
  {
    files: ["middleware.js"],
    languageOptions: {
      globals: {
        btoa: "readonly",
        crypto: "readonly",
        Headers: "readonly",
        process: "readonly",
        URL: "readonly",
      },
    },
  },
];

export default eslintConfig;
