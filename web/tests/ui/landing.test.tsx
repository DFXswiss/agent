// U-WEB-ui-landing: the public landing page at `/` (06-web.md section 2.4a, KONZEPT E-42 and E-84 point 8): visible
// without sign-in and without the app shell, "Sign in" top right to `/login`, "Open app" on an unlocked browser to
// where `/app` leads, the sections of develop's page in both languages with parallelism as the main advantage in the
// hero and the features, the way to the offers and prices (`/offers`, `offers.test.tsx`) from the hero and the header,
// the footer with the existing DFX pages in the page's language and without a link to the security page, which the
// section security of the page links.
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
/** The sections of the page in their order: those of develop, no more (calm pages, criterion C2). */
const SECTIONS = ['how', 'features', 'security', 'teams', 'cta'];
/** The six feature cards of develop, the VMs with the watched browser and the phone among them. */
const FEATURES = ['roles', 'operations', 'github', 'vms', 'live', 'resume'];

describe('landing page', () => {
  it('shows the platform to an anonymous visitor, without the app shell, and signs in from the header', async () => {
    const harness = await renderApp('/');
    expect(await screen.findByTestId('landing.page')).toBeInTheDocument();
    expect(screen.queryByTestId('shell.layout')).toBeNull();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Many AI agents at once – around the clock');
    for (const section of SECTIONS) expect(screen.getByTestId(`landing.${section}`)).toBeInTheDocument();
    for (const section of ['pricing', 'agents']) {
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
      'Viele KI-Agenten gleichzeitig – rund um die Uhr',
    );
    expect(screen.getByTestId('landing.hero.offers')).toHaveTextContent('Preise');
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
    expect(within(footer).getByTestId('landing.footer.address')).toHaveTextContent('6300 Zug, Schweiz');
    // the footer keeps the entries of dfx.swiss and has no link to the security page of this platform
    for (const key of ['brand-kit', 'github', 'support', 'status', 'privacy', 'disclaimer', 'terms']) {
      expect(within(footer).getByTestId(`landing.footer.${key}`)).toBeInTheDocument();
    }
    expect(within(footer).queryByTestId('landing.footer.security')).toBeNull();
    expect(footer.querySelector('a[href="/security"]')).toBeNull();
    expect(footer).not.toHaveTextContent('Sicherheit');
    // the section security of the page still links it
    expect(screen.getByTestId('landing.security.link')).toHaveAttribute('href', '/security');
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

  it('keeps the sections, anchors and cards, with parallelism in the features and the way to the prices', async () => {
    const harness = await renderApp('/');
    const main = await screen.findByRole('main');
    const order = [...main.querySelectorAll(':scope > section[data-testid]')].map((section) =>
      section.getAttribute('data-testid'),
    );
    expect(order).toEqual(SECTIONS.map((section) => `landing.${section}`));
    // the hero (the only section without a test id) comes first, with "How it works" and the way to the prices
    expect(main.firstElementChild).toContainElement(screen.getByRole('heading', { level: 1 }));
    expect(screen.getByTestId('landing.hero.how')).toHaveAttribute('href', '#how');
    expect(screen.getByTestId('landing.hero.how')).toHaveTextContent('How it works');
    expect(screen.getByTestId('landing.hero.offers')).toHaveAttribute('href', '/offers');
    // the header names the four sections of develop and the page of the prices
    expect(
      within(screen.getByRole('navigation', { name: 'Sections' }))
        .getAllByRole('link')
        .map((link) => link.getAttribute('href')),
    ).toEqual(['#how', '#features', '#security', '#teams', '/offers']);
    // the features carry the main advantage, parallelism, above develop's six cards
    const features = screen.getByTestId('landing.features');
    expect(within(features).getByRole('heading', { level: 2 })).toHaveTextContent('Dozens of agents at once');
    expect(features.textContent).toContain('A laptop runs a handful.');
    const cards = within(features).getAllByRole('listitem');
    expect(cards.map((card) => card.getAttribute('data-testid'))).toEqual(
      FEATURES.map((id) => `landing.feature.${id}`),
    );
    expect(screen.getByTestId('landing.feature.vms')).toHaveTextContent('a browser you can watch live');
    expect(screen.getByTestId('landing.feature.live')).toHaveTextContent('Live, also on your phone');
    // no price and no calculator on the landing page: they are the page `/offers`
    expect(main.textContent).not.toMatch(/\$|USD/);
    expect(screen.queryByTestId('offers.calc')).toBeNull();
    fireEvent.click(screen.getByTestId('landing.nav.offers'));
    await waitFor(() => expect(harness.router.state.location.pathname).toBe('/offers'));
  });

  it('enters the app where /app does', () => {
    expect(startTarget('o1')).toBe('/o/o1');
    expect(startTarget(null)).toBe('/settings');
  });
});
