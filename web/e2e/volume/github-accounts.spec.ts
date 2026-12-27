// Volume gate (ADR-086 §4): the company GitHub accounts of the volume org, opened by an admin of a large org. The list
// is an administrative set (each account a GitHub App an admin registers with the agent tool, ADR-681; GET
// /v1/me/github-identities is structural, tests/platform/hub/test_get_bounds.py), so the seed adds no accounts: the
// view is measured with the org's membership, workgroups and devices at volume.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org/github', 'list:github.accounts'];

test('route:/o/:org/github', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/github',
    path: orgPath(volume.data, '/github'),
    ready: (page) => page.getByTestId('company-github.empty').or(page.getByTestId('company-github.screen.rows')),
    primary: (page) => page.getByTestId('company-github.register.open'),
    also: ['list:github.accounts'],
  });
});
