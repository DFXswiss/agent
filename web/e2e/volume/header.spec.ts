// Volume gate (ADR-086 §4): every header item for a user with 2 000 notifications, two orgs and the platform role
// inviter, on the home screen of the volume org. The platform pages are no header items any more (ADR-765): their
// routes are measured by their own specs.
import { orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

export const COVERS = ['header:bell', 'header:org-switcher', 'header:credentials', 'header:billing', 'header:joined'];

test('header:bell', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'header:bell',
    path: orgPath(volume.data),
    // the bell's badge from md; below md the bell is hidden (`max-md:hidden`) and the bottom bar's Notifications, which
    // has no badge, shows that the shell is there
    ready: (page) =>
      page.locator('[data-testid="bell.badge"]:visible, [data-testid="shell.bottom.notifications"]:visible').first(),
    // the bell from md; below md the bottom bar's Notifications takes its place (the design's header has no bell there)
    primary: (page) =>
      page.locator('[data-testid="bell.link"]:visible, [data-testid="shell.bottom.notifications"]:visible').first(),
  });
  const page = volume.page;
  // the credential toasts, the credit badge (only while billing is active) and the joined notice have no control of
  // their own: the header around them stays usable
  for (const id of ['header:billing', 'header:joined'])
    await measureHere(volume, info, Date.now(), {
      id,
      ready: () => page.getByTestId('shell.header'),
      primary: () => page.getByTestId('shell.settings'),
    });
  await measureHere(volume, info, Date.now(), {
    id: 'header:credentials',
    ready: () => page.getByTestId('shell.header'),
    primary: () => page.getByTestId('shell.settings'),
  });
  const since = Date.now();
  await page.getByTestId('org-switcher.current').click({ timeout: 30_000 });
  await measureHere(volume, info, since, {
    id: 'header:org-switcher',
    ready: () => page.getByTestId('org-switcher.item').first(),
    primary: () => page.getByTestId('org-switcher.create.open'),
  });
});
