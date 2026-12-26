import react from '@vitejs/plugin-react';
const WEB = '/workspace/repos/dfxswiss/agent/web';
const STUB = '/root/shots/vitest-stub.js';
// The worlds of the UI tests stand in the test files themselves: in this page only, each test file also exports its
// top-level names as `fx`, and its mounts take German where they name no language. No file of the client changes.
const fixtures = {
  name: 'fixtures',
  enforce: 'pre',
  transform(code, id) {
    const file = id.split('?')[0];
    if (!file.startsWith(`${WEB}/tests/ui/`) || !/\.tsx?$/.test(file)) return null;
    const german = code
      .replaceAll("createI18n('en')", "createI18n('de')")
      .replaceAll("= 'en')", "= 'de')")
      .replaceAll("= 'en',", "= 'de',")
      .replaceAll("?? 'en'", "?? 'de'");
    if (!file.endsWith('.test.tsx')) return german;
    const names = [...german.matchAll(/^(?:async )?(?:function|const) (\w+)/gm)].map((match) => match[1]);
    return `${german}\nexport const fx = { ${[...new Set(names)].join(', ')} };\n`;
  },
};
export default {
  root: '/root/shots',
  publicDir: `${WEB}/public`,
  define: { 'import.meta.env.VITE_PLATFORM_ROOT_KEY': '"A"' },
  css: { postcss: WEB },
  resolve: {
    alias: [
      { find: /^vitest$/, replacement: STUB },
      { find: /^node:(fs|path|url)$/, replacement: STUB },
      { find: '@web', replacement: `${WEB}/src` },
      { find: '@tests', replacement: `${WEB}/tests` },
    ],
    dedupe: ['react', 'react-dom', 'react-router-dom', '@testing-library/react'],
  },
  plugins: [fixtures, react()],
  server: { host: '127.0.0.1', port: 5199, strictPort: true, fs: { strict: false }, hmr: false, watch: null },
};
