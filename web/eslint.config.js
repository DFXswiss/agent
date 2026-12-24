// ESLint flat configuration. Rules follow the DFX `app` repository (typescript-eslint recommended, unused names
// allowed only with a leading underscore) plus the React hooks rules; formatting is Prettier's job.
import js from '@eslint/js';
import prettier from 'eslint-config-prettier';
import reactHooks from 'eslint-plugin-react-hooks';
import globals from 'globals';
import tseslint from 'typescript-eslint';
import i18n from './eslint/i18n.js';

/** What a shared spec does not name: it would answer a request itself, start a browser or leave the request guard. */
const GUARDED_NAMES = [
  ...['route', 'unroute', 'unrouteAll', 'routeFromHAR', 'routeWebSocket'],
  ...['newCDPSession', 'browser', 'browserType', 'playwright', 'storageState', 'serviceWorkers'],
  ...['launch', 'launchPersistentContext', 'launchServer', 'connect', 'connectOverCDP', 'launchOptions', 'proxy'],
  ...['constructor', 'getBuiltinModule', 'tracing', 'staySignedIn', 'startNetFree'],
];

export default tseslint.config(
  { ignores: ['node_modules/', 'test-results/', 'environment-results/', 'playwright-report/', 'e2e/.probe/'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ['src/**/*.{ts,tsx}', 'tests/**/*.{ts,tsx}'],
    plugins: { 'react-hooks': reactHooks },
    rules: {
      ...reactHooks.configs.recommended.rules,
    },
  },
  {
    languageOptions: {
      ecmaVersion: 2023,
      sourceType: 'module',
      globals: { ...globals.browser, ...globals.node },
    },
    rules: {
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_', caughtErrorsIgnorePattern: '^_' },
      ],
      'no-restricted-syntax': [
        'error',
        {
          selector: "MemberExpression[object.type='MetaProperty'][property.name='env'] > Identifier[name='MODE']",
          message: 'No test-only code paths (06-web.md section 13).',
        },
        {
          // the bundler moves such an import() into an async function that the integrity check cannot read (HOT-47)
          selector:
            "CallExpression[callee.object.type='ImportExpression'][callee.property.name='then'] > :function > ObjectPattern",
          message: 'Take the lazily loaded module as a plain parameter, not destructured (06-web.md section 10.2).',
        },
      ],
    },
  },
  {
    // UI texts only from the message catalogs (06-web.md section 2.5, WEB-13).
    files: ['src/ui/**/*.tsx'],
    plugins: { i18n },
    rules: { 'i18n/no-literal-text': 'error' },
  },
  {
    // src/core is framework-free (06-web.md section 2.2).
    files: ['src/core/**/*.ts'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            { group: ['react', 'react-*', 'react/*', '**/ui/**'], message: 'src/core must stay framework-free.' },
          ],
        },
      ],
    },
  },
  {
    // The shared specs also run against the running systems, where they only read (07-testing.md section 6.1): they take
    // everything from the fixtures and helpers named here, and go around the request guard nowhere.
    files: ['e2e/shared/**/*.ts'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              regex: '^(?!\\.\\./(fixtures/(environment|headers)|helpers/(layout-checks|look|navigate))\\.ts$)',
              message: 'A shared spec imports only the fixtures and helpers that read (07-testing.md section 6.1).',
            },
          ],
        },
      ],
      'no-restricted-globals': [
        'error',
        ...['fetch', 'globalThis', 'global', 'process', 'require', 'eval', 'Function', 'Reflect'],
        ...['EventSource', 'WebSocket', 'Worker', 'SharedWorker'],
      ],
      'no-restricted-syntax': [
        'error',
        { selector: 'ImportExpression', message: 'A shared spec loads nothing at run time.' },
        {
          selector:
            ':matches(MemberExpression, Property)[computed=true] > :matches(TemplateLiteral, TSAsExpression):matches(.property, .key)',
          message: 'A shared spec writes the name of a member as it is, so that the rule below can read it.',
        },
        // each name as `a.name`, `{ name }` and `a['name']`
        ...['name', 'value'].map((attribute) => ({
          selector: `:matches(MemberExpression > .property, Property > .key)[${attribute}=/^(${GUARDED_NAMES.join('|')})$/]`,
          message: 'A shared spec neither answers requests itself nor goes around the request guard.',
        })),
      ],
    },
  },
  prettier,
);
