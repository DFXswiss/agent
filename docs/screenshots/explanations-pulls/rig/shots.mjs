// node shots.mjs [scene]: every scene at three sizes, light and dark, the symbol closed and open
import { chromium } from 'playwright-core';
const SIZES = [[390, 844], [820, 1180], [1470, 923]];
const settings = async (p) => {
  const row = p.getByTestId('pulls.all').getByTestId('pulls.item').first();
  await row.getByTestId('pulls.details.toggle').click();
  await p.getByTestId('pulls.auto-merge.settings.toggle').first().click();
  await p.getByTestId('pulls.auto-merge.info').first().scrollIntoViewIfNeeded();
};
const SCENES = {
  one: { scene: 'one', info: 'open-pulls.person.info' },
  landing: { scene: 'landing', info: 'open-pulls.person.info' },
  obligations: { scene: 'obligations', info: 'pulls.obligations.info' },
  'auto-merge': { scene: 'one', info: 'pulls.auto-merge.info', before: settings },
};
const PARTS = { repos: 'open-pulls.section.info', release: 'pulls.every.release.info', linked: 'pulls.all.info', merged: 'pulls.obligations.info' };
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
async function open(scene, w, h, theme) {
  const p = await b.newPage({ viewport: { width: w, height: h }, colorScheme: theme });
  p.on('pageerror', (e) => console.log(scene, w, 'ERR', e.message.slice(0, 300)));
  await p.goto(`http://127.0.0.1:5199/?scene=${scene}&theme=${theme}`);
  return p;
}
for (const [name, s] of Object.entries(SCENES)) for (const [w, h] of SIZES) for (const theme of ['light', 'dark']) {
  const p = await open(s.scene, w, h, theme);
  try {
    const info = p.getByTestId(s.info).first();
    if (!s.before) await info.waitFor({ timeout: 20000 });
    await p.waitForTimeout(700);
    await s.before?.(p);
    // a row outside the viewport is laid out and not painted (`content-visibility: auto` of `WindowedList`): a picture of
    // the whole page paints every row
    const paint = s.before ? null : await p.addStyleTag({ content: 'li[data-key]{content-visibility:visible!important}' });
    if (paint) await p.waitForTimeout(300);
    await p.screenshot({ path: `out/${name}-${w}-${theme}-closed.png`, fullPage: !s.before });
    await paint?.evaluate((style) => style.remove());
    await info.click();
    await p.getByTestId(`${s.info}.text`).waitFor();
    await p.screenshot({ path: `out/${name}-${w}-${theme}-open.png` });
    await p.keyboard.press('Escape');
    const left = await p.getByTestId(`${s.info}.sheet`).count();
    const wide = await p.evaluate(() => document.documentElement.scrollWidth > innerWidth);
    console.log(name, w, theme, 'ok', left === 0 ? 'escape closes' : 'STAYS OPEN', wide ? 'SCROLLS SIDEWAYS' : '');
  } catch (e) { console.log(name, w, theme, 'FAIL', e.message.slice(0, 400)); }
  await p.close();
}
for (const [part, id] of Object.entries(PARTS)) for (const w of [390, 1470]) {
  const p = await open('one', w, w === 390 ? 844 : 923, 'light');
  await p.getByTestId(id).first().click();
  await p.getByTestId(`${id}.text`).waitFor();
  await p.screenshot({ path: `out/one-${part}-${w}-light-open.png` });
  await p.close();
  console.log(part, w, 'ok');
}
await b.close();
console.log('DONE');
