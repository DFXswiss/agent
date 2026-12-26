import react from '@vitejs/plugin-react';
const WEB = process.env.WEB;
// The screens' tests keep the worlds they mount in functions of their own files: this hands them to `entry.tsx`. No test
// runs, because `vitest-stub.js` answers `describe` and `it` with nothing. The worlds speak German here.
const fixtures = {
  name: 'fixtures',
  enforce: 'pre',
  transform(code, id) {
    const file = id.split('?')[0];
    if (!file.startsWith(`${WEB}/tests/`)) return null;
    let out = code
      .replace(/import\.meta\.dirname/g, JSON.stringify(file.slice(0, file.lastIndexOf('/'))))
      .replace(/createI18n\((?:'en'|locale)\)/g, "createI18n('de')")
      .replace(/languages \?\? \['en'\]/g, "languages ?? ['de']")
      .replace(/locale: 'en'/g, "locale: 'de'")
      .replace(/^vi\.mock\(.*\);$/gm, '')
      .replace(/^vi\.mock\([\s\S]*?^\}\);$/gm, '');
    if (file.endsWith('.test.tsx')) {
      const names = [...out.matchAll(/^(?:async )?(?:const|function|class) (\w+)/gm)].map((m) => m[1]);
      out += `\nexport const fixtures = { ${[...new Set(names)].join(', ')} };\n`;
    }
    return out;
  },
};
const own = (name) => `${import.meta.dirname}/${name}`;
export default {
  root: import.meta.dirname,
  publicDir: `${WEB}/public`,
  define: { 'import.meta.env.VITE_PLATFORM_ROOT_KEY': '"A"' },
  css: { postcss: WEB },
  resolve: { alias: { vitest: own('vitest-stub.js'), 'node:fs': own('node-stub.js'), 'node:path': own('node-stub.js'), 'node:crypto': own('node-stub.js'), '@web': `${WEB}/src`, '@tests': `${WEB}/tests` }, dedupe: ['react', 'react-dom', 'react-router-dom'] },
  plugins: [fixtures, react()],
  server: { host: '127.0.0.1', port: 5199, strictPort: true, fs: { strict: false }, hmr: false, watch: null },
};
