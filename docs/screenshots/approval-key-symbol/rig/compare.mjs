// node compare.mjs <dir>: one sheet per width of the deploy request: light before, light after, dark before, dark after
import { chromium } from 'playwright-core';
import { mkdirSync, readFileSync } from 'node:fs';
const to = process.argv[2]; mkdirSync(to, { recursive: true });
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
for (const w of [390, 820, 1440]) {
  const n = w === 390 ? 4 : 2;
  const html = `<body style="margin:0;background:#8a8f98;font:600 16px sans-serif;color:#fff"><div id="s" style="display:grid;grid-template-columns:repeat(${n},${w}px);gap:16px;padding:16px;width:max-content;align-items:start">${['light', 'dark'].flatMap((t) => ['before', 'after'].map((s) => `<div>${w}, ${t}, ${s}<br><img style="display:block;margin-top:6px" src="data:image/png;base64,${readFileSync(`${s}/deploy-no-key-${w}-${t}.png`).toString('base64')}"></div>`)).join('')}</div>`;
  const p = await b.newPage({ viewport: { width: n * (w + 16) + 32, height: 900 } });
  await p.setContent(html, { waitUntil: 'load' });
  await p.locator('#s').screenshot({ path: `${to}/deploy-no-key-${w}.png` });
  await p.close();
}
await b.close();
