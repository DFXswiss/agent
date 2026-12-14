// U-WEB-ui-landing: the public landing page at `/` (06-web.md section 2.4a, KONZEPT E-42): visible without sign-in and
// without the app shell, "Sign in" top right to `/login`, "Open app" on an unlocked browser to where `/app` leads, the
// sections in both languages, the footer with the existing DFX pages in the page's language and the security page.
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { footerLinks } from '../../src/ui/screens/landing/LandingFooter';
import { startTarget } from '../../src/ui/screens/login/StartRedirect';
import { ORIGIN } from '../core/account/hub';
import { type makeApp, renderApp } from './harness';

type Made = Awaited<ReturnType<typeof makeApp>>;

/** Registration and sign-in through the real flows, optionally with a private org; the app ends unlocked. */
async function signedIn(made: Made, withOrg: boolean): Promise<string | null> {
  const invite = made.hub.addInvite();
  const registration = await register(made.app.anon, made.auth, invite);
  await made.app.begin(await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN }));
  await made.app.unlock(registration.identity);
  if (!withOrg) return null;
  const prepared = await preparePrivateOrg({
    userId: registration.userId,
    identity: registration.identity,
    displayName: 'Ada',
    locale: 'en',
    platformInviteId: await made.hub.idOf(invite),
  });
  await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
  await made.app.installOrg(prepared);
  return prepared.org;
}

const ENTRIES = ['landing.header', 'landing.hero', 'landing.cta'];

describe('landing page', () => {
  it('shows the platform to an anonymous visitor, without the app shell, and signs in from the header', async () => {
    const harness = await renderApp('/');
    expect(await screen.findByTestId('landing.page')).toBeInTheDocument();
    expect(screen.queryByTestId('shell.layout')).toBeNull();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'Your AI agents at work – encrypted and always in view',
    );
    for (const section of ['how', 'features', 'security', 'teams', 'pricing', 'agents', 'cta']) {
      expect(screen.getByTestId(`landing.${section}`)).toBeInTheDocument();
    }
    for (const entry of ENTRIES) {
      expect(screen.getByTestId(`${entry}.signin`)).toHaveAttribute('href', '/login');
      expect(screen.queryByTestId(`${entry}.open-app`)).toBeNull();
    }
    expect(screen.getByTestId('landing.header.signin')).toHaveTextContent('Sign in');
    expect(screen.getByTestId('landing.brand')).toHaveAttribute('href', '/');
    expect(screen.getByTestId('landing.security.link')).toHaveAttribute('href', '/security');
    expect(screen.getByTestId('landing.cta.contact')).toHaveAttribute('href', 'https://app.dfx.swiss/support?lang=en');
    fireEvent.click(screen.getByTestId('landing.header.signin'));
    await waitFor(() => expect(harness.router.state.location.pathname).toBe('/login'));
    expect(await screen.findByTestId('login.page')).toBeInTheDocument();
  });

  it('offers "Open app" on an unlocked browser, to the landing org or to the settings', async () => {
    let org: string | null = null;
    const harness = await renderApp('/', {}, async (made) => {
      org = await signedIn(made, true);
    });
    for (const entry of ENTRIES) {
      expect(await screen.findByTestId(`${entry}.open-app`)).toHaveAttribute('href', `/o/${org}`);
      expect(screen.queryByTestId(`${entry}.signin`)).toBeNull();
    }
    expect(screen.getByTestId('landing.header.open-app')).toHaveTextContent('Open app');
    // the landing page stays where it is: an unlocked browser is not sent away
    expect(harness.router.state.location.pathname).toBe('/');
    fireEvent.click(screen.getByTestId('landing.header.open-app'));
    await waitFor(() => expect(harness.router.state.location.pathname).toBe(`/o/${org}`));
    harness.view.unmount();
    await renderApp('/', {}, async (made) => {
      await signedIn(made, false);
    });
    expect(await screen.findByTestId('landing.header.open-app')).toHaveAttribute('href', '/settings');
  });

  it('speaks German with the German DFX pages in the footer', async () => {
    await renderApp('/', { languages: ['de-CH'] });
    expect(await screen.findByTestId('landing.header.signin')).toHaveTextContent('Anmelden');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'Ihre KI-Agenten bei der Arbeit – verschlüsselt und stets im Blick',
    );
    const footer = screen.getByTestId('landing.footer');
    expect(within(footer).getByTestId('landing.footer.imprint')).toHaveTextContent('Impressum');
    expect(within(footer).getByTestId('landing.footer.imprint')).toHaveAttribute(
      'href',
      'https://docs.dfx.swiss/de/imprint.html',
    );
    expect(within(footer).getByTestId('landing.footer.services')).toHaveAttribute(
      'href',
      'https://dfx.swiss/de/dfx-services-ag.html',
    );
    expect(within(footer).getByTestId('landing.footer.security')).toHaveAttribute('href', '/security');
    expect(within(footer).getByTestId('landing.footer.address')).toHaveTextContent('6300 Zug, Schweiz');
  });

  it('links every footer entry of dfx.swiss to the existing DFX page of the language', () => {
    for (const locale of ['de', 'en'] as const) {
      const links = footerLinks(locale);
      expect(links.resources.map((entry) => entry.key)).toEqual(['brand-kit', 'github', 'support', 'status']);
      expect(links.company.map((entry) => entry.key)).toEqual([
        'imprint',
        'privacy',
        'disclaimer',
        'terms',
        'services',
      ]);
      for (const entry of [...links.resources, ...links.company]) expect(entry.href).toMatch(/^https:\/\//);
      expect(links.company.slice(0, 4).map((entry) => entry.href)).toEqual(
        ['imprint', 'privacy', 'disclaimer', 'tnc'].map((page) => `https://docs.dfx.swiss/${locale}/${page}.html`),
      );
    }
    expect(footerLinks('en').company[4]!.href).toBe('https://dfx.swiss/dfx-services-ag.html');
  });

  it('enters the app where /app does', () => {
    expect(startTarget('o1')).toBe('/o/o1');
    expect(startTarget(null)).toBe('/settings');
  });
});
