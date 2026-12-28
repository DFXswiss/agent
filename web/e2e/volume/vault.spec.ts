// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the full list of the agent vault (ADR-904 S1e) with the
// personal collection the fixture filled (`ownVaultItems`, more items than the landing page shows) - every item as a
// card with its actions in the windowed list `settings.vault`, searched by name, purpose or tag.
import type { Locator, Page } from '@playwright/test';
import { PageUser } from '../helpers/user.ts';
import { expect, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/settings/connections/vault',
  'list:settings.vault',
  'route:/settings/connections/vault/workgroups',
  'list:settings.vault.workgroups',
];

test('route:/settings/connections/vault', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/connections/vault',
    // the full list of the own collection (`?all`); without it the address is the vault's page
    path: '/settings/connections/vault?all',
    ready: (page) => page.locator('[data-testid="vault.all.rows"] [data-testid^="vault.item."]').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:settings.vault'],
  });
});

// an item of the fixture, released to the one workgroup a personal item of the user may name: the default one of the
// user's private organization (ADR-904 decision 13)
test('route:/settings/connections/vault/workgroups', async ({ volume }, info) => {
  await volume.open('/settings');
  const user = await PageUser.open(volume.page, volume.recoveryCode);
  const { orgs } = (await user.request('GET', '/v1/me')) as { orgs: { org_id: string; default_wg: string }[] };
  const wg = orgs.find((org) => org.org_id !== volume.data.org)!.default_wg;
  const query = new URLSearchParams({ scope: 'cred', scope_id: volume.userId, limit: '1' });
  const { items } = (await user.request('GET', `/v1/vault/items?${query.toString()}`)) as { items: { id: string }[] };
  const item = items[0]!.id;
  await user.request('PUT', `/v1/vault/items/${item}/policy`, { policy: { wgs: [wg], tasks: null, tools: null } });
  await openView(volume, info, {
    id: 'route:/settings/connections/vault/workgroups',
    path: `/settings/connections/vault/workgroups?item=${item}`,
    ready: (page) => page.locator('[data-testid="vault.workgroups.rows"] li').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:settings.vault.workgroups'],
  });
});

/** The width the closed field needs to show its chosen option in full: a hidden select with only that option, at its
 *  content width, beside it (the same font, padding, border and arrow). Beyond ten collections the field is a searched
 *  one, an input with the chosen name as its text. */
async function widths(select: Locator): Promise<{ shown: number; needed: number; text: string }> {
  return select.evaluate((element: HTMLSelectElement | HTMLInputElement) => {
    const text = element instanceof HTMLSelectElement ? (element.selectedOptions[0]?.text ?? '') : element.value;
    const probe = document.createElement('select');
    probe.className = element.className;
    probe.append(new Option(text));
    probe.style.cssText = 'position:absolute;visibility:hidden;flex:none;width:max-content;max-width:none';
    element.parentElement!.append(probe);
    const needed = probe.getBoundingClientRect().width;
    probe.remove();
    return { shown: element.getBoundingClientRect().width, needed, text };
  });
}

/** Saves the interface language on the preferences page (`PUT /v1/me/settings`); the page shows it once saved. */
async function saveLanguage(page: Page, locale: string): Promise<void> {
  const select = page.getByTestId('settings.language.select');
  await select.waitFor({ timeout: 60_000 });
  if ((await select.inputValue()) !== locale) await select.selectOption(locale);
  await expect.poll(() => page.evaluate(() => document.documentElement.lang), { timeout: 30_000 }).toBe(locale);
}

// the Review 2 defect of #1622: on a phone the collection select shrank beside its name and cut the chosen collection;
// it keeps its content width and wraps below the name instead, in both languages, on a phone and on the desktop.
// `volume.page` is read after every `open`: a frozen tab is replaced there (`fixtures.ts`).
test('the vault collection select shows the chosen collection in full', async ({ volume }) => {
  const own = volume.page.viewportSize();
  await volume.open('/settings/preferences');
  const before = await volume.page.getByTestId('settings.language.select').inputValue({ timeout: 60_000 });
  // the worker's later views keep their viewport and language
  const restore = async () => {
    if (own) await volume.page.setViewportSize(own);
    await volume.open('/settings/preferences');
    await saveLanguage(volume.page, before);
  };
  try {
    for (const locale of ['de', 'en']) {
      await volume.open('/settings/preferences');
      await saveLanguage(volume.page, locale);
      // the vault is a page of its own since the DFX Work design (#1608), no longer a card of Connections
      await volume.open('/settings/connections/vault');
      const page = volume.page;
      const select = page.getByTestId('vault.collection');
      await select.waitFor({ timeout: 60_000 });
      expect(await page.evaluate(() => document.documentElement.lang)).toBe(locale);
      for (const size of [{ width: 390, height: 844 }, ...(own ? [own] : [])]) {
        await page.setViewportSize(size);
        await select.scrollIntoViewIfNeeded();
        const { shown, needed, text } = await widths(select);
        expect(shown, `${locale} at ${size.width} px: "${text}" needs ${needed} px`).toBeGreaterThanOrEqual(needed);
      }
    }
  } catch (error) {
    // the test's own failure is the one reported; the restore is tried as far as it goes
    await restore().catch(() => undefined);
    throw error;
  }
  // after a pass a restore that fails fails the test: the later views would run in another language
  await restore();
});
