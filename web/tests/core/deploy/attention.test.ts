// The attention records of open deploy requests (ADR-849 section 7, `core/deploy/attention.ts`) and the notification
// `deploy.attention`: the hub's rows are read as they come (a row of another form is left out), the pages follow
// `next_before`, and the notification names its sentence and opens the approval page.
import { describe, expect, it } from 'vitest';
import { approvalPath, DEPLOY_PAGES, deployApproval, loadDeployApprovals } from '../../../src/core/deploy/attention';
import { DEPLOY_ATTENTION_KIND, notificationMessage, notificationTarget } from '../../../src/core/notifications/text';
import { isNotificationRow, NOTIFICATION_KINDS } from '../../../src/core/store/slices/notifications';
import type { RequestsContext } from '../../../src/core/requests/client';
import { createStore } from '../../../src/core/store';
import { notification } from '../notifications/rows';

const ORG = '0190f000-0000-7000-8000-00000000000a';
const WG = '0190f000-0000-7000-8000-0000000000ab';
const T1 = '0190f000-0000-7000-8000-0000000000d1';
const T2 = '0190f000-0000-7000-8000-0000000000d2';
const R1 = 'ab'.repeat(32);
const R2 = 'cd'.repeat(32);
const NAMES = { org: 'Acme', wg: 'Ops', task: null, subject: null, agent: null };
const FALLBACK = { org: 'an org', wg: 'a wg', task: 'a task', subject: 'someone', agent: 'an agent' };

const item = (target: string, request: string, extra: Record<string, unknown> = {}) => ({
  target,
  request,
  wg: WG,
  category: 'needs_decision',
  reason: 'approval',
  ref: `deploy:${target}:${request}`,
  link: `/deploy/${target}/${request}`,
  since: '2026-12-21T09:00:00.000Z',
  not_after: '2026-12-22T09:00:00.000Z',
  ...extra,
});

function context(pages: readonly unknown[]): { context: RequestsContext; paths: string[] } {
  const paths: string[] = [];
  let index = 0;
  const client = {
    request: (_method: string, path: string) => {
      paths.push(path);
      return Promise.resolve(pages[index++]);
    },
  };
  return { context: { store: createStore(), client, now: () => 0 } as unknown as RequestsContext, paths };
}

describe('the records of open deploy requests', () => {
  it('reads a row of the hub and refuses every other form', () => {
    expect(deployApproval(item(T1, R1))).toEqual({
      target: T1,
      request: R1,
      wg: WG,
      link: approvalPath(T1, R1),
      since: Date.parse('2026-12-21T09:00:00.000Z'),
      notAfter: Date.parse('2026-12-22T09:00:00.000Z'),
    });
    for (const broken of [
      item(T1, R1, { reason: 'question' }),
      item(T1, R1, { category: 'blocked' }),
      item(T1, R1, { link: '/elsewhere' }),
      item(T1, 'x'),
      item('x', R1),
      item(T1, R1, { since: 'x' }),
      item(T1, R1, { since: 1 }),
      item(T1, R1, { not_after: null }),
      null,
      'x',
    ]) {
      expect(deployApproval(broken)).toBeNull();
    }
  });

  it('follows the pages of the hub and leaves out a malformed row', async () => {
    const { context: ctx, paths } = context([
      { items: [item(T1, R1), item(T1, 'x')], next_before: 'cursor1', total: 3 },
      { items: [item(T2, R2)], next_before: null, total: 4 },
    ]);
    const found = await loadDeployApprovals(ctx, ORG, false);
    expect(found.records.map((record) => record.request)).toEqual([R1, R2]);
    // the hub's count of its newest page, never a count of the rows
    expect(found.total).toBe(4);
    expect(paths).toEqual([
      `/v1/orgs/${ORG}/deploy-attention?limit=50`,
      `/v1/orgs/${ORG}/deploy-attention?limit=50&before=cursor1`,
    ]);
  });

  it('asks for one page of ten for an overview, with the total of the whole list', async () => {
    const { context: ctx, paths } = context([{ items: [item(T1, R1)], next_before: 'cursor1', total: 10_000 }]);
    const found = await loadDeployApprovals(ctx, ORG, true);
    expect(found.records.map((record) => record.request)).toEqual([R1]);
    expect(found.total).toBe(10_000);
    expect(paths).toEqual([`/v1/orgs/${ORG}/deploy-attention?limit=10`]);
    // past the bound of the hub's count: no number of the list
    const { context: many } = context([{ items: [item(T1, R1)], next_before: 'cursor1', total: 10_001 }]);
    expect((await loadDeployApprovals(many, ORG, true)).total).toBeNull();
  });

  it('stops after DEPLOY_PAGES pages even while the hub names a next page', async () => {
    const pages = Array.from({ length: DEPLOY_PAGES + 1 }, (_, index) => ({
      items: [item(T1, R1)],
      next_before: `cursor${index + 1}`,
      total: 300,
    }));
    const { context: ctx, paths } = context(pages);
    const found = await loadDeployApprovals(ctx, ORG, false);
    expect(paths).toHaveLength(DEPLOY_PAGES);
    expect(found.records).toHaveLength(DEPLOY_PAGES);
  });

  it('fails the read on an answer of another form, never answering an empty or partial list', async () => {
    for (const pages of [
      [{ other: true }],
      [null],
      [{ items: 'x', next_before: null, total: 0 }],
      [{ items: [], next_before: 3, total: 0 }],
      [{ items: [], next_before: null }],
      // a later page of another form fails the whole read, never the rows found so far
      [{ items: [item(T1, R1)], next_before: 'cursor1', total: 2 }, { other: true }],
    ]) {
      const { context: ctx } = context(pages);
      await expect(loadDeployApprovals(ctx, ORG, false)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});

describe('the notification deploy.attention', () => {
  const row = notification('n1', {
    kind: DEPLOY_ATTENTION_KIND,
    org_id: ORG,
    wg_id: WG,
    task_id: null,
    ref: `deploy:${T1}:${R1}`,
    detail: { target: T1, request: R1 },
    target: { kind: 'deploy', org: ORG, deploy_target: T1, request: R1 },
  });

  it('is a known kind whose row is valid only with the approval page', () => {
    expect(NOTIFICATION_KINDS).toContain('deploy.attention');
    expect(isNotificationRow(row)).toBe(true);
    expect(isNotificationRow({ ...row, target: { kind: 'deploy', org: ORG, deploy_target: T1 } })).toBe(false);
    expect(isNotificationRow({ ...row, target: { kind: 'deploy', org: ORG, request: R1 } })).toBe(false);
  });

  it('names the workgroup and opens the approval page', () => {
    expect(notificationMessage(row, NAMES, FALLBACK)).toEqual({
      key: 'notifications.text.deploy.attention',
      params: { org: 'Acme', wg: 'Ops' },
    });
    expect(notificationTarget(row)).toBe(`/deploy/${T1}/${R1}`);
  });
});
