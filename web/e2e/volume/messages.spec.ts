// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the direct messages of the volume org (ADR-1050, behind
// the feature `direct_messages`, on in the test hub, scripts/hub_test_server.py) - the landing page of the
// conversations, their full list, the seeded long conversation with the founder (its address is read from its row on
// the landing page) and the full list of its messages.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/messages',
  'route:/o/:org/messages/all',
  'route:/o/:org/messages/:member',
  'route:/o/:org/messages/:member/all',
  'list:messages.conversations',
  'list:messages.thread',
];

test('route:/o/:org/messages', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/messages',
    path: orgPath(volume.data, '/messages'),
    ready: (page) => page.getByTestId('direct.overview'),
    primary: (page) => page.getByTestId('direct.start.member'),
  });
});

test('route:/o/:org/messages/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/messages/all',
    path: orgPath(volume.data, '/messages/all'),
    ready: (page) => page.getByTestId('direct.all.count').or(page.getByTestId('direct.empty')),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:messages.conversations'],
  });
});

test('route:/o/:org/messages/:member', async ({ volume }, info) => {
  // the seeded long conversation: the founder's `direct_messages` long messages to the joined user
  // (scripts/hub_test_volume.py `Seeder.direct_messages`), the newest conversation of the landing page, so the calm
  // guard measures the page with more than ten long messages (C2)
  await volume.open(orgPath(volume.data, '/messages'));
  const row = volume.page.getByTestId('direct.conversation').first();
  const path = await row.getAttribute('href', { timeout: 120_000 });
  if (path === null) throw new Error('the volume data holds no conversation of the joined user');
  await openView(volume, info, {
    id: 'route:/o/:org/messages/:member',
    path,
    // measured with its ten newest messages on the page, not before they are read and opened
    ready: (page) => page.getByTestId('direct.messages'),
    primary: (page) => page.getByTestId('direct.composer.text'),
  });
  await openView(volume, info, {
    id: 'route:/o/:org/messages/:member/all',
    path: `${path}/all`,
    ready: (page) => page.getByTestId('direct.thread.all.count').or(page.getByTestId('direct.conversation.empty')),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:messages.thread'],
  });
});
