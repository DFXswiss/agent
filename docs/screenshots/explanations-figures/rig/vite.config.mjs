import react from '@vitejs/plugin-react';
import { readFileSync } from 'node:fs';
const WEB = process.env.WEB ?? '/workspace/repos/dfxswiss/agent/web';
const S = '/root/shots';
export default {
  root: S,
  publicDir: `${WEB}/public`,
  define: { 'import.meta.env.VITE_PLATFORM_ROOT_KEY': '"A"' },
  css: { postcss: WEB },
  resolve: {
    alias: [
      { find: /^vitest$/, replacement: `${S}/vitest-stub.js` },
      { find: /^node:(fs|path|url)$/, replacement: `${S}/node-stub.js` },
      { find: '@web', replacement: `${WEB}/src` },
      { find: '@tests', replacement: `${WEB}/tests` },
    ],
    dedupe: ['react', 'react-dom', 'react-router-dom', '@testing-library/react', '@testing-library/dom'],
  },
  plugins: [
    {
      name: 'rig',
      enforce: 'pre',
      resolveId: (id) => (/\/explained$/.test(id) ? `${S}/explained-stub.ts` : null),
      transform(code, id) {
        const file = id.split('?')[0];
        if (!file.startsWith(`${WEB}/tests/`)) return null;
        let out = code.replaceAll('import.meta.dirname', JSON.stringify(file.replace(/\/[^/]*$/, ''))).replaceAll('process.cwd()', JSON.stringify(WEB));
        out = out.replace(/initialEntries: \[(\w+)\]/g, 'initialEntries: [(window as any).__path ?? $1]');
        return out;
      },
      configureServer(server) {
        server.middlewares.use('/raw', (req, res) => {
          const f = new URL(req.url, 'http://x').searchParams.get('f');
          try { res.end(readFileSync(f)); } catch (e) { res.statusCode = 404; res.end(String(e)); }
        });
      },
    },
    react(),
  ],
  server: { host: '127.0.0.1', port: 5199, strictPort: true, fs: { strict: false }, hmr: false, watch: null },
};
