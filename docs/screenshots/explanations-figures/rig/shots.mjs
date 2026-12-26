// node shots.mjs [scene ...]: every scene at three sizes, light and dark, the symbol closed and open
import { chromium } from 'playwright-core';
import { SCENES, url } from './scenes.mjs';
const SIZES = [[390, 844], [820, 1180], [1470, 923]];
const only = process.argv.slice(2);
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
for (const [name, s] of Object.entries(SCENES)) {
  if (only.length && !only.includes(name)) continue;
  const p = await b.newPage({ viewport: { width: 1470, height: 923 } });
  try {
    await p.goto(url(s));
    await p.waitForFunction(() => window.state, null, { timeout: 120000 });
    const state = await p.evaluate(() => window.state);
    if (state.startsWith('failed')) console.log(name, state.slice(0, 200));
    const info = p.getByTestId(s.info).last();
    const sheet = p.getByTestId(`${s.info}.sheet`);
    for (const [w, h] of SIZES) {
      await p.setViewportSize({ width: w, height: h });
      for (const theme of ['light', 'dark']) {
        await p.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme);
        await p.waitForTimeout(350);
        const file = `out/${name}-${w}-${theme}`;
        const already = (await sheet.count()) > 0; // `?explain=1` opens it by itself
        if (!already) {
          await p.evaluate(() => { document.activeElement?.blur?.(); scrollTo(0, 0); });
          await p.screenshot({ path: `${file}-closed.png`, fullPage: true });
          await info.click();
        }
        await p.getByTestId(`${s.info}.text`).waitFor({ timeout: 5000 });
        await p.waitForTimeout(250);
        await p.screenshot({ path: `${file}-open.png` });
        await p.keyboard.press('Escape');
        await p.waitForTimeout(150);
        const left = await sheet.count();
        const [wide, tall] = await p.evaluate(() => [document.documentElement.scrollWidth - innerWidth, document.documentElement.scrollHeight]);
        console.log(name, w, theme, already ? 'open by the address' : '', left ? 'STAYS OPEN' : 'escape closes', wide > 0 ? `SIDEWAYS ${wide}` : '', `height ${tall}`);
        if (already) await p.screenshot({ path: `${file}-closed.png`, fullPage: true });
      }
    }
  } catch (e) { console.log(name, 'FAIL', e.message.slice(0, 400)); }
  await p.close();
}
await b.close();
console.log('DONE');
