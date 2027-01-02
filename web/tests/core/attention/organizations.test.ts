// U-WEB-attention-organizations (LISTS-ELSEWHERE): the read of the other organizations with tasks of a situation asks
// for ten, keeps the hub's numbers as they are and refuses an answer of another form as a whole.
import { expect, it } from 'vitest';
import { readOrganizations } from '../../../src/core/attention/organizations';

const ORG = '01930001-0000-7000-8000-000000000001';
const OTHER = '01930001-0000-7000-8000-000000000002';

function hub(answer: unknown) {
  const targets: string[] = [];
  const request = (method: string, target: string) => {
    targets.push(`${method} ${target}`);
    return Promise.resolve(answer);
  };
  return { targets, client: { request } as never };
}

it('asks for a page of ten and keeps what the hub names', async () => {
  const t = hub({ rows: [{ org_id: OTHER, tasks: 3 }], total: 11, next_before: 'next' });
  const page = await readOrganizations(t.client, { of: 'open', without: ORG, since: null, sort: 'newest' }, null);
  expect(page).toEqual({ rows: [{ org: OTHER, tasks: 3 }], nextBefore: 'next', truncated: false, total: 11 });
  await readOrganizations(t.client, { of: 'done', without: ORG, since: 0, sort: 'tasks' }, 'next');
  expect(t.targets).toEqual([
    `GET /v1/me/attention/organizations?of=open&without=${ORG}&limit=10`,
    `GET /v1/me/attention/organizations?of=done&without=${ORG}&limit=10&since=1970-01-01T00%3A00%3A00.000Z&sort=tasks&before=next`,
  ]);
});

it('takes the moment without a number, and refuses every other form', async () => {
  const asked = { of: 'answer', without: ORG, since: null, sort: 'newest' } as const;
  const read = (answer: unknown) => readOrganizations(hub(answer).client, asked, null);
  expect((await read({ rows: [], total: null, next_before: null })).total).toBeNull();
  for (const answer of [
    null,
    { rows: [], next_before: null },
    { rows: [], total: -1, next_before: null },
    { rows: [], total: 0 },
    { rows: {}, total: 0, next_before: null },
    { rows: [{ org_id: 'x', tasks: 1 }], total: 1, next_before: null },
    { rows: [{ org_id: OTHER, tasks: 0 }], total: 1, next_before: null },
    { rows: [{ org_id: OTHER }], total: 1, next_before: null },
    { rows: [OTHER], total: 1, next_before: null },
  ])
    await expect(read(answer), JSON.stringify(answer)).rejects.toMatchObject({ code: 'unavailable' });
});
