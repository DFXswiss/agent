// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the approval page of a production deploy request (ADR-849
// section 7, `/deploy/:target/:request`) of the volume deploy target, whose one open request carries the signature
// entries of `deploy_signatures` (`scripts/hub_test_volume.py`), each verified by the page over the request's text, seen
// by a user with `approval_keys` active approval keys (ten offered, two listed, `KEYS_SHOWN`, eight in place behind the
// disclosure; C2 and C3).
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/deploy/:target/:request'];

test('route:/deploy/:target/:request', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/deploy/:target/:request',
    path: `/deploy/${volume.data.deploy_target}/${volume.data.deploy_request}`,
    ready: (page) => page.getByTestId('deploy.count'),
    primary: (page) => page.getByTestId('deploy.reload'),
  });
});
