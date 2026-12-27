import { dirname } from 'node:path';
import react from '@vitejs/plugin-react';
const WEB = process.env.WEB ?? '/workspace/repos/dfxswiss/agent/web';
// The screens' tests keep the worlds they mount in functions of their own files: this hands them to `entry.tsx`. No test
// runs, because `vitest-stub.js` answers `describe` and `it` with nothing. The worlds speak German here.
const fixtures = {
  name: 'fixtures',
  enforce: 'pre',
  transform(code, id) {
    const file = id.split('?')[0];
    if (!file.startsWith(`${WEB}/tests/`)) return null;
    code = code.replaceAll('import.meta.dirname', JSON.stringify(dirname(file)));
    if (!file.startsWith(`${WEB}/tests/ui/`)) return code;
    let out = code.replace(/createI18n\((?:'en'|locale)\)/g, "createI18n('de')").replace(/^vi\.mock\(.*\);$/gm, '').replace(/^vi\.mock\([\s\S]*?^\}\);$/gm, '');
    if (file.endsWith('.test.tsx')) {
      const names = [...out.matchAll(/^(?:async )?(?:const|function|class) (\w+)/gm)].map((m) => m[1]);
      out += `\nexport const fixtures = { ${[...new Set(names)].join(', ')} };\n`;
    }
    return out;
  },
};
export default {
  root: import.meta.dirname,
  publicDir: `${WEB}/public`,
  define: { 'import.meta.env.VITE_PLATFORM_ROOT_KEY': '"A"' },
  css: { postcss: WEB },
  resolve: { alias: { 'node:fs': `${import.meta.dirname}/node-shim.js`, 'node:path': `${import.meta.dirname}/node-shim.js`, vitest: `${import.meta.dirname}/vitest-stub.js`, '@web': `${WEB}/src`, '@tests': `${WEB}/tests` }, dedupe: ['react', 'react-dom', 'react-router-dom'] },
  plugins: [fixtures, react()],
  server: { host: '127.0.0.1', port: 5199, strictPort: true, fs: { strict: false }, hmr: false, watch: null },
};
