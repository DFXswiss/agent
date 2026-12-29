// The second guard of the deep link's lookup (PR-DEEP-LINK, `core/pulls/deeplink.ts`): a link counts only when the
// pull request its opened body names is exactly the one of the address (`pullKey`). The tag binding of `openLink`
// already refuses a body that names another pull request (`deeplink.test.ts`), so a real answer never reaches this
// comparison; here `openLink` and `findLinks` are doubled to give a verified link of `DFXswiss/app#1526`, and the
// lookup of `DFXswiss/agent#1526` must neither show nor name it.
import { describe, expect, it, vi } from 'vitest';
import type { PullRef } from '../../../src/core/pulls/address';
import { findPull } from '../../../src/core/pulls/deeplink';
import * as links from '../../../src/core/pulls/links';
import type { PullLink } from '../../../src/core/pulls/state';
import { taskWorld } from '../tasks/world';
import { sealedRow } from './rows';

vi.mock('../../../src/core/pulls/links', async (original) => {
  const actual = await original<typeof import('../../../src/core/pulls/links')>();
  return { ...actual, openLink: vi.fn(actual.openLink), findLinks: vi.fn(actual.findLinks) };
});

const EXAMPLE: PullRef = { repo: 'DFXswiss/agent', number: 1526 };
const SIBLING: PullRef = { repo: 'DFXswiss/app', number: 1526 };
const TASK = '0190f000-0000-7000-8000-000000000001';

/** A link that opened (no code) and names `SIBLING`. */
const sibling = (wg: string, tag: string): PullLink => ({
  wg,
  epoch: 1,
  tag,
  taskId: TASK,
  sessionId: null,
  linkedBy: TASK,
  createdAt: '2026-12-01T10:00:00.000Z',
  outcome: null,
  outcomeAt: null,
  pull: SIBLING,
  code: null,
});

describe('the second guard of the lookup', () => {
  it('neither shows nor names an opened link of another repository in the one read', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: EXAMPLE });
    t.client.on('GET /v1/me/pr-involvement', () => ({
      places: [{ wg_id: t.wg, org_id: t.org, epoch: 1, tag: link.tag, answer: { link, involved: [], tasks: [] } }],
      tasks: [],
      total: 0,
      next_before: null,
    }));
    vi.mocked(links.openLink).mockImplementation(async () => sibling(t.wg, link.tag));
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(found.hits).toEqual([]);
    // `responsibleOf` reads the same link and counts it once
    expect(found.tasks).toEqual([]);
    expect(found.unverified).toBe(1);
    vi.mocked(links.openLink).mockReset();
  });

  it('neither shows an opened link of another repository from an older hub', async () => {
    const t = await taskWorld();
    vi.mocked(links.findLinks).mockImplementation(async () => [sibling(t.wg, 'tag')]);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(found).toMatchObject({ hits: [], tasks: [], unverified: 1 });
    vi.mocked(links.findLinks).mockReset();
  });
});
