import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { formerTarget, isSettingsPage, pagePath } from '../../src/ui/settings/pages';
import { section } from '../../src/ui/settings/sections/language';
import { HubFailure, ORIGIN } from '../core/account/hub';
import { renderApp } from './harness';

async function settingsPage(path = '/settings') {
  const harness = await renderApp(path, {}, async (made) => {
    const registration = await register(made.app.anon, made.auth, made.hub.addInvite());
    await made.app.begin(await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN }));
    await made.app.unlock(registration.identity);
  });
  await screen.findByTestId('settings.page');
  return harness;
}

describe('settings', () => {
  it('registers the language section', () => {
    expect(section).toMatchObject({ id: 'language', page: 'preferences', titleKey: 'settings.language.title' });
  });

  it('saves the language and switches the interface', async () => {
    const harness = await settingsPage('/settings/preferences');
    fireEvent.change(screen.getByTestId('settings.language.select'), { target: { value: 'de' } });
    expect(await screen.findByTestId('settings.language.saved')).toHaveTextContent('Gespeichert');
    expect(document.documentElement.lang).toBe('de');
    expect(harness.app.store.getState().session.locale).toBe('de');
  });

  it('reports a refused save', async () => {
    const harness = await settingsPage('/settings/preferences');
    harness.hub.override.set('PUT /v1/me/settings', new HubFailure(503, 'unavailable'));
    fireEvent.change(screen.getByTestId('settings.language.select'), { target: { value: 'de' } });
    expect(await screen.findByTestId('settings.language.error')).toHaveTextContent('Service unavailable');
  });

  it('shows the pages of the category "Account" with their sub-navigation (ADR-642)', async () => {
    const harness = await settingsPage();
    expect(screen.getByTestId('settings.page')).toHaveAttribute('data-page', 'account');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Account');
    expect(screen.getByTestId('settings.passkeys')).toBeVisible();
    expect(screen.queryByTestId('settings.language')).toBeNull();
    const sub = await screen.findByTestId('shell.subnav');
    expect(sub).toHaveAttribute('data-category', 'account');
    expect([...sub.querySelectorAll('a')].map((link) => link.getAttribute('href'))).toEqual([
      '/settings',
      '/settings/preferences',
      '/settings/connections',
      // the agent vault, a tab of its own (the DFX Work design)
      '/settings/connections/vault',
    ]);
    expect(screen.getByTestId('shell.subnav.settings')).toHaveAttribute('aria-current', 'page');
    fireEvent.click(screen.getByTestId('shell.subnav.settings-connections'));
    expect(await screen.findByTestId('settings.github')).toBeVisible();
    expect(screen.getByTestId('settings.page')).toHaveAttribute('data-page', 'connections');
    expect(screen.queryByTestId('settings.sign-out')).toBeNull();
    expect(harness.router.state.location.pathname).toBe('/settings/connections');
    // the vault's tab: its one section is the page itself, and it is on no other page
    expect(screen.queryByTestId('settings.vault')).toBeNull();
    fireEvent.click(screen.getByTestId('shell.subnav.settings-vault'));
    expect(await screen.findByTestId('settings.vault')).toBeVisible();
    expect(screen.getByTestId('settings.page')).toHaveAttribute('data-page', 'vault');
    expect(screen.queryByTestId('settings.github')).toBeNull();
    expect(harness.router.state.location.pathname).toBe('/settings/connections/vault');
  });

  it('leads every former address /settings#<section> to the new place of that section (ADR-642)', async () => {
    const harness = await settingsPage();
    // this account has no organization yet: the credit of an organization has no page, the address stays
    expect(harness.app.store.getState().session.activeOrg).toBeNull();
    // the anchor of a section is the ID of its heading (`settings-<id>`); the bare ID was used by links too
    const cases: readonly (readonly [string, string, string])[] = [
      ['language', '/settings/preferences', '#settings-language'],
      ['settings-personal-rules', '/settings/preferences', '#settings-personal-rules'],
      ['push', '/settings/preferences', '#settings-push'],
      ['settings-github', '/settings/connections', '#settings-github'],
      ['mailboxes', '/settings/connections', '#settings-mailboxes'],
      ['model', '/subscriptions/access', '#settings-model'],
      ['credentials', '/subscriptions/access', '#settings-credentials'],
      ['settings-model-quotas', '/subscriptions/access', '#settings-model-quotas'],
      ['subscription-logins', '/subscriptions/manage', '#settings-subscription-logins'],
      ['settings-billing', '/settings', '#settings-billing'],
      // the removed sections lead to the one place of what they showed
      ['quotas', '/subscriptions/all', ''],
      ['settings-subscriptions', '/subscriptions/all', ''],
      // a section of this page and an unknown anchor stay
      ['passkeys', '/settings', '#passkeys'],
      ['settings-passkeys', '/settings', '#settings-passkeys'],
      ['settings-nothing', '/settings', '#settings-nothing'],
    ];
    for (const [id, path, hash] of cases) {
      await act(async () => harness.router.navigate(`/settings#${id}`));
      await waitFor(() => expect(harness.router.state.location.pathname).toBe(path));
      expect(harness.router.state.location.hash).toBe(hash);
    }
    // the anchor names the section's heading on its new page
    await act(async () => harness.router.navigate('/settings#language'));
    // the language is a part of the card "Interface" (the DFX Work design); the anchor names that part
    expect(await screen.findByRole('heading', { level: 2, name: 'Interface' })).toBeInTheDocument();
    expect(document.getElementById('settings-language')).toBe(screen.getByTestId('settings.language'));
  });

  it('leads the former address of the credit to the page of the active organization', () => {
    const sections = [
      { id: 'billing', page: 'billing' as const },
      { id: 'language', page: 'preferences' as const },
      { id: 'passkeys', page: 'account' as const },
    ];
    expect(formerTarget('billing', sections, 'o 1')).toBe('/o/o%201/billing#settings-billing');
    expect(formerTarget('settings-billing', sections, 'o1')).toBe('/o/o1/billing#settings-billing');
    expect(formerTarget('billing', sections, null)).toBeNull();
    expect(formerTarget('language', sections, null)).toBe('/settings/preferences#settings-language');
    expect(formerTarget('passkeys', sections, 'o1')).toBeNull();
    expect(formerTarget('unknown', sections, 'o1')).toBeNull();
    expect(formerTarget('quotas', sections, 'o1')).toBe('/subscriptions/all');
    // the keys of every object name no section: the address stays
    for (const anchor of ['constructor', 'toString', '__proto__', 'settings-constructor'])
      expect(formerTarget(anchor, sections, 'o1')).toBeNull();
    expect(pagePath('billing', 'o1')).toBe('/o/o1/billing');
    expect(pagePath('billing', null)).toBeNull();
    expect(pagePath('access', null)).toBe('/subscriptions/access');
    expect(isSettingsPage('manage')).toBe(true);
    expect(isSettingsPage('toString')).toBe(false);
    expect(isSettingsPage(3)).toBe(false);
  });

  it('signs out to the sign-in page', async () => {
    const harness = await settingsPage();
    fireEvent.click(screen.getByTestId('settings.sign-out'));
    await waitFor(() => expect(harness.router.state.location.pathname).toBe('/login'));
    expect(await harness.persist.loadSession()).toBeNull();
  });
});
