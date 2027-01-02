// A repository GitHub renamed (`core/pulls/repoNames.ts`): the sealed links of its pull requests are found under every
// name it had, and a repository that took a former name keeps its own.
import { describe, expect, it } from 'vitest';
import { findPull } from '../../../src/core/pulls/deeplink';
import { findLinks } from '../../../src/core/pulls/links';
import { presentRepo, repoSpans, spanHolds } from '../../../src/core/pulls/repoNames';
import { readPull, responsibleOf } from '../../../src/core/pulls/responsible';
import { setProfile } from '../../../src/core/store/slices/me';
import { HubError } from '../../../src/core/net/signedFetch';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { LINKED_AT, sealedRow } from './rows';

const OLD = { repo: 'Org/Before', number: 7 };
const NEW = { repo: 'Org/After', number: 7 };
const TASK = '0190f000-0000-7000-8000-000000000001';
const LATER = '2026-12-20T00:00:00.000Z';
const EARLIER = '2026-11-01T00:00:00.000Z';

/** The hub's `GET /v1/me` says that `org/before` is called `org/after` now. */
function renamed(t: TaskWorld, takenAt: string | null = null) {
  const row = { repo: 'org/before', present: 'org/after', taken_at: takenAt };
  setProfile(t.store, { orgs: [{ org_id: t.org, former_repos: [row, { repo: 1 }, null] }] });
}

/** `org/before` was the name of `org/first` until `EARLIER`, then of `org/second` until `LATER`, and is of a third one
 *  since. */
function threeHolders(t: TaskWorld) {
  const first = { repo: 'org/before', present: 'org/first', held_from: null, taken_at: EARLIER };
  const second = { repo: 'org/before', present: 'org/second', held_from: EARLIER, taken_at: LATER };
  setProfile(t.store, { orgs: [{ org_id: t.org, former_repos: [second, first] }] });
}

/** A hub that holds one link made under the old name. */
async function oldLink(t: TaskWorld) {
  const link = await sealedRow(t, { task: TASK, ref: OLD });
  const asked: string[] = [];
  t.client.on('GET /v1/me/pr-involvement', (_body, target) => {
    asked.push(target);
    return {
      places: [{ wg_id: t.wg, org_id: t.org, epoch: 1, tag: link.tag, answer: { link, involved: [] } }],
      tasks: [],
      unread: [],
      total: 1,
      next_before: null,
      first_review_at: null,
      made: [],
      made_tasks: [],
    };
  });
  return { link, asked };
}

describe('the names of a repository', () => {
  it('are the given one alone without a rename or with a hub that names none', async () => {
    const t = await taskWorld();
    const always = [{ since: null, until: null }];
    expect(repoSpans(t.store, t.org, 'Org/After')).toEqual([{ repo: 'Org/After', periods: always }]);
    setProfile(t.store, { orgs: [{ org_id: t.org }] });
    expect(presentRepo(t.store, t.org, 'Org/Before')).toBe('Org/Before');
  });

  it('are every one it had, whichever is asked for', async () => {
    const t = await taskWorld();
    renamed(t);
    const spans = (repo: string) => repoSpans(t.store, t.org, repo).map((span) => span.repo.toLowerCase());
    expect(spans('Org/Before')).toEqual(['org/after', 'org/before']);
    expect(spans('Org/After')).toEqual(['org/after', 'org/before']);
  });

  it('are parted by the time another repository took the former one', async () => {
    const t = await taskWorld();
    renamed(t, LATER);
    const [other] = repoSpans(t.store, t.org, 'Org/Before');
    const [, before] = repoSpans(t.store, t.org, 'Org/After');
    expect(other).toEqual({ repo: 'Org/Before', periods: [{ since: LATER, until: null }] });
    expect(before).toEqual({ repo: 'org/before', periods: [{ since: null, until: LATER }] });
    expect([spanHolds(other!, LATER), spanHolds(before!, LATER)]).toEqual([true, false]);
    expect([spanHolds(other!, EARLIER), spanHolds(before!, EARLIER)]).toEqual([false, true]);
  });

  it('hold for each of three repositories that had one name only while it had it', async () => {
    const t = await taskWorld();
    threeHolders(t);
    const holders = ['Org/First', 'Org/Second', 'Org/Before'];
    const of = (at: string) =>
      holders.filter((repo) =>
        repoSpans(t.store, t.org, repo).some((span) => span.repo.toLowerCase() === 'org/before' && spanHolds(span, at)),
      );
    const times = ['2026-10-01T00:00:00.000Z', EARLIER, LATER];
    expect(times.map(of)).toEqual([['Org/First'], ['Org/Second'], ['Org/Before']]);
  });

  it('name a repository that has its former name again once, with both times it had it', async () => {
    const t = await taskWorld();
    const row = { repo: 'org/before', present: 'org/before', held_from: null, taken_at: EARLIER };
    const other = { repo: 'org/before', present: 'org/other', held_from: EARLIER, taken_at: LATER };
    setProfile(t.store, { orgs: [{ org_id: t.org, former_repos: [other, row] }] });
    expect(repoSpans(t.store, t.org, 'Org/Before')).toEqual([
      {
        repo: 'Org/Before',
        periods: [
          { since: LATER, until: null },
          { since: null, until: EARLIER },
        ],
      },
    ]);
  });
});

describe('a link made before the rename', () => {
  it('is found by the deep link and the responsible task of either name, in one read', async () => {
    const t = await taskWorld();
    renamed(t);
    const { asked } = await oldLink(t);
    for (const ref of [NEW, OLD]) {
      const found = await findPull(t.context, ref, [t.org]);
      expect(found.hits.map((hit) => hit.link.taskId)).toEqual([TASK]);
      expect(found.unverified).toBe(0);
    }
    expect(asked).toHaveLength(2);
    const read = await readPull(t.context, t.org, NEW);
    expect((await responsibleOf(t.context, t.org, NEW, read!)).unverified).toBe(0);
  });

  it('belongs to the renamed repository alone once another one took the name', async () => {
    const t = await taskWorld();
    renamed(t, LATER);
    await oldLink(t);
    expect(LINKED_AT < LATER).toBe(true);
    expect((await findPull(t.context, NEW, [t.org])).hits).toHaveLength(1);
    expect((await findPull(t.context, OLD, [t.org])).hits).toEqual([]);
  });

  it('belongs to the other repository when it was made after that one took the name', async () => {
    const t = await taskWorld();
    renamed(t, EARLIER);
    await oldLink(t);
    expect((await findPull(t.context, NEW, [t.org])).hits).toEqual([]);
    expect((await findPull(t.context, OLD, [t.org])).hits).toHaveLength(1);
  });

  it('belongs to the one of three repositories that had the name when it was made', async () => {
    const t = await taskWorld();
    threeHolders(t);
    await oldLink(t);
    expect(EARLIER < LINKED_AT && LINKED_AT < LATER).toBe(true);
    const hits = async (repo: string) => (await findPull(t.context, { repo, number: 7 }, [t.org])).hits.length;
    expect([await hits('Org/First'), await hits('Org/Second'), await hits('Org/Before')]).toEqual([0, 1, 0]);
  });

  it('is found workgroup by workgroup in a hub without the one read', async () => {
    const t = await taskWorld();
    renamed(t);
    const link = await sealedRow(t, { task: TASK, ref: OLD });
    t.client.on('GET /v1/me/pr-involvement', () => {
      throw new HubError('not_found', 404);
    });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${link.tag}`, () => link);
    expect((await findLinks(t.context, t.org, t.wg, NEW)).map((found) => found.taskId)).toEqual([TASK]);
    expect((await findPull(t.context, NEW, [t.org])).hits).toHaveLength(1);
  });
});
