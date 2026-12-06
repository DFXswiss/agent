// Volume gate (ADR-086 §4): every header item for a user with 2 000 notifications, two orgs and the platform role
// inviter, on the home screen of the volume org.
import { orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

export const COVERS = [
  'header:bell',
  'header:org-switcher',
  'header:platform-invites',
  'header:platform-fleet',
  'header:credentials',
  'header:billing',
  'header:joined',
];

test('header:bell', async ({ volume }, info) => {
  const mobile = info.project.name.endsWith('-mobile');
  await openView(volume, info, {
    id: 'header:bell',
    path: orgPath(volume.data),
    ready: (page) => page.getByTestId(mobile ? 'shell.bottom.notifications.badge' : 'bell.badge'),
    primary: (page) => page.getByTestId(mobile ? 'shell.bottom.notifications' : 'bell.link'),
  });
  const page = volume.page;
  if (mobile) await page.getByTestId('shell.bottom.more').click();
  const shell = () => page.getByTestId(mobile ? 'shell.more' : 'shell.sidebar');
  await measureHere(volume, info, Date.now(), {
    id: 'header:platform-invites',
    primary: () => page.getByTestId('shell.platform-invites'),
  });
  // the volume user holds the platform role inviter, which makes a platform admin
  await measureHere(volume, info, Date.now(), {
    id: 'header:platform-fleet',
    primary: () => page.getByTestId('shell.platform-fleet'),
  });
  // the credential toasts, the credit badge (only while billing is active) and the joined notice have no control of
  // their own: the sidebar around them stays usable
  for (const id of ['header:billing', 'header:joined'])
    await measureHere(volume, info, Date.now(), {
      id,
      ready: shell,
      primary: () => page.getByTestId('shell.settings'),
    });
  await measureHere(volume, info, Date.now(), {
    id: 'header:credentials',
    ready: shell,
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
