// U-WEB-credentials-org-kas, the route: the full list of the organizations' KAS logins (`/subscriptions/access/kas`,
// `OrgKasAllPage`) exists only while the hub has both `org_subscriptions` (the admin's organizations) and `org_kas` on.
// With either switch off its address is the not-found page and its chunk is never loaded, never a page with a heading,
// a search and an empty list; the other pages of the category stay as they are, but for the page of the organizations'
// subscriptions that wait (`/subscriptions/orgs`), which exists only while `org_subscriptions` is on.
import { render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { ORG_KAS_ROUTE, ORG_SUBSCRIPTIONS_ROUTE } from '../../src/core/work/features';
import { appRoutes, PROVIDER_FUTURE, ROUTER_FUTURE, servedRoutes } from '../../src/ui/router';
import { routes } from '../../src/ui/screens/subscriptions/routes';

const subscriptionsScreen = import.meta.glob('../../src/ui/screens/subscriptions/routes.tsx', { eager: true });
const notFound = import.meta.glob('../../src/ui/screens/notfound/routes.tsx', { eager: true });
const KAS_PATH = '/subscriptions/access/kas';
const ORGS_PATH = '/subscriptions/orgs';
const BOTH = ['org_subscriptions', 'org_kas'];

const served = (on: readonly string[]) => servedRoutes(routes, (feature) => on.includes(feature));

describe('the full list of the KAS logins of the organizations', () => {
  it('names both switches: the route the first, its one page the second', () => {
    const route = routes.find((item) => item.path === KAS_PATH);
    expect(route?.handle).toBe(ORG_SUBSCRIPTIONS_ROUTE);
    expect(route?.element).toBeUndefined();
    expect(route?.children).toHaveLength(1);
    expect(route?.children?.[0]).toMatchObject({ index: true, handle: ORG_KAS_ROUTE });
    expect(ORG_SUBSCRIPTIONS_ROUTE.feature).toBe('org_subscriptions');
    expect(ORG_KAS_ROUTE.feature).toBe('org_kas');
  });

  it.each([
    ['both off', []],
    ['only org_kas on', ['org_kas']],
    ['only org_subscriptions on', ['org_subscriptions']],
  ])('is left out with %s, and every other page of the category stays', (_name, on) => {
    const paths = served(on).map((route) => route.path);
    expect(paths).not.toContain(KAS_PATH);
    const gone = on.includes('org_subscriptions') ? [KAS_PATH] : [KAS_PATH, ORGS_PATH];
    expect(paths).toEqual(routes.map((route) => route.path).filter((path) => !gone.includes(path!)));
  });

  it('is served with both switches on, its page the only child', () => {
    const route = served(BOTH).find((item) => item.path === KAS_PATH);
    expect(route?.children).toHaveLength(1);
    const router = createMemoryRouter(
      appRoutes({ ...subscriptionsScreen, ...notFound }, {}, (f) => BOTH.includes(f)),
      {
        initialEntries: [KAS_PATH],
        future: ROUTER_FUTURE,
      },
    );
    const last = router.state.matches.at(-1)?.route;
    expect(last?.index).toBe(true);
    expect(last?.handle).toBe(ORG_KAS_ROUTE);
    router.dispose();
  });

  it.each([
    ['both off', []],
    ['only org_kas on', ['org_kas']],
    ['only org_subscriptions on', ['org_subscriptions']],
  ])('shows the not-found page at its address with %s', (_name, on) => {
    const given = appRoutes({ ...subscriptionsScreen, ...notFound }, {}, (feature) => on.includes(feature));
    const router = createMemoryRouter(given, { initialEntries: [KAS_PATH], future: ROUTER_FUTURE });
    render(<RouterProvider router={router} future={PROVIDER_FUTURE} />);
    expect(router.state.matches.at(-1)?.route.path).toBe('*');
    expect(screen.getByTestId('notfound.title')).toHaveTextContent('Page not found');
    expect(screen.queryByTestId('orgkas.all.title')).toBeNull();
    router.dispose();
  });
});
