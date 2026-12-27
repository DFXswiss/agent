// node sheets.mjs <dir>: one sheet per page and width: light closed, light open, dark closed, dark open (side by side on the phone, else light above dark)
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readFileSync } from 'node:fs';
const to = process.argv[2];
mkdirSync(to, { recursive: true });
const PAGES = ['pull-list', 'task-ci', 'capture', 'home', 'release-keys', 'release-keys-ready', 'release-keys-further', 'deploy-no-key', 'deploy', 'deploy-all-keys', 'session-measured', 'session-none'];
const LABEL = { 'light-closed': 'light, closed', 'light-open': 'light, open', 'dark-closed': 'dark, closed', 'dark-open': 'dark, open' };
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
for (const page of PAGES) for (const w of [390, 820, 1440]) {
  const shots = Object.keys(LABEL).filter((k) => existsSync(`out/${page}-${w}-${k}.png`));
  if (shots.length === 0) continue;
  const perRow = w === 390 ? shots.length : 2;
  const html = `<body style="margin:0;background:#8a8f98;font:600 16px sans-serif;color:#fff"><div id="s" style="display:grid;grid-template-columns:repeat(${perRow},${w}px);gap:16px;padding:16px;width:max-content;align-items:start">${shots.map((k) => `<div>${page}, ${w}, ${LABEL[k]}<br><img style="display:block;margin-top:6px" src="data:image/png;base64,${readFileSync(`out/${page}-${w}-${k}.png`).toString('base64')}"></div>`).join('')}</div>`;
  const p = await b.newPage({ viewport: { width: perRow * (w + 16) + 32, height: 900 } });
  await p.setContent(html, { waitUntil: 'load' });
  await p.locator('#s').screenshot({ path: `${to}/${page}-${w}.png` });
  await p.close();
}
await b.close();
