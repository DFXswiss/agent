import react from '@vitejs/plugin-react';
const WEB = '/workspace/repos/dfxswiss/agent/web';
export default {
  root: '/root/shots',
  publicDir: `${WEB}/public`,
  define: { 'import.meta.env.VITE_PLATFORM_ROOT_KEY': '"A"' },
  css: { postcss: WEB },
  resolve: { alias: { vitest: '/root/shots/vitest-stub.js', '@web': `${WEB}/src`, '@tests': `${WEB}/tests` }, dedupe: ['react', 'react-dom', 'react-router-dom'] },
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5199, strictPort: true, fs: { strict: false }, hmr: false, watch: null },
};
