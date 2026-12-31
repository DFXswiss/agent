// The shared fixture of the move of the pull-request outcome and the links of a task into the hub
// (contracts/changes/PR-LINKS.md): `contracts/fixtures/api/workgroup-pr-links.response/valid/outcomes.json` names the
// links of one task with written-out outcomes and `task-get.response/valid/pr-links.json` its row with the counts.
// `tests/platform/hub/contexts/test_pr_links.py` proves the hub produces them and `tests/platform/tool/test_pulls.py`
// that the tool prints them; this suite renders them: the situation-view line of the task loads the task's own links
// because its row names some, shows a merged and a closed link with the hub's outcome and time without asking a device,
// asks a device only for the open one, and counts the rest from the hub's number.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { Secret } from '../../src/core/crypto/secret';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { createI18n } from '../../src/core/i18n';
import { epochKey, WG } from '../../src/core/log/state';
import { pullKey } from '../../src/core/pulls/address';
import { isLinkRow } from '../../src/core/pulls/links';
import { pullStatus } from '../../src/core/pulls/state';
import { addKeys } from '../../src/core/store/slices/orgs';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import { LINE_MAX, PullLine } from '../../src/ui/screens/home/PullLine';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { WEB_DIR } from '../helpers';
import { appStandIn } from './app-stand-in';

const FIXTURES = join(WEB_DIR, '../contracts/fixtures/api');
const shared = JSON.parse(readFileSync(join(FIXTURES, 'workgroup-pr-links.response/valid/outcomes.json'), 'utf8')) as {
  items: { tag: string; task_id: string; outcome: string | null; outcome_at: string | null }[];
  next_cursor: null;
};
const row = (
  JSON.parse(readFileSync(join(FIXTURES, 'task-get.response/valid/pr-links.json'), 'utf8')) as { task: TaskRow }
).task;
const vectorKey = (
  JSON.parse(readFileSync(join(WEB_DIR, '../contracts/vectors/context.json'), 'utf8')) as {
    workgroup_key: string;
  }
).workgroup_key;
const REPO = 'Example-Org/Example-Repo';
const EN = createI18n('en');

afterEach(cleanup);

function line(t: TaskWorld, task: TaskRow) {
  const router = createMemoryRouter([{ path: '*', element: <PullLine org={t.org} task={task} writer={false} /> }], {
    initialEntries: ['/'],
  });
  render(
    <AppEnvProvider
      value={{ app: appStandIn({ store: t.store, tasks: t.context }), credentials: {} as never, origin: 'x' }}
    >
      <I18nProvider value={EN}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

describe('the shared fixture of the hub, the web client and the tool', () => {
  it('holds valid rows of one task with every outcome', () => {
    for (const item of shared.items) expect(isLinkRow(item)).toBe(true);
    expect(shared.items.map((item) => item.outcome)).toEqual(['merged', 'closed', null, null]);
    expect(new Set(shared.items.map((item) => item.task_id))).toEqual(new Set([row.task_id]));
    expect([row.pr_links, row.pr_open]).toEqual([4, 2]);
  });

  it("shows the hub's outcomes without a device read and counts the rest from the task row", async () => {
    const t = await taskWorld();
    addKeys(t.store, t.org, new Map([[epochKey(WG, row.wg_id, 1), Secret.of(b64uDecode(vectorKey))]]));
    const route = `GET /v1/workgroups/${row.wg_id}/pr-links`;
    t.client.on(route, () => shared);
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    line(t, { ...row, org_id: t.org });
    await waitFor(() => expect(screen.getAllByTestId('attention.pull')).toHaveLength(LINE_MAX));
    // the task's own list, never the whole workgroup's
    expect(t.client.of(route).map((call) => call.target)).toEqual([
      `/v1/workgroups/${row.wg_id}/pr-links?task=${row.task_id}&limit=100`,
    ]);
    const [merged, closed, open] = screen.getAllByTestId('attention.pull');
    expect(merged).toHaveAttribute('data-pull', `${REPO}#21`);
    expect(merged).toHaveAttribute('data-state', 'merged');
    expect(merged).toHaveAttribute('data-at', shared.items[0]!.outcome_at);
    expect(merged).toHaveTextContent(EN.t('pulls.state.merged'));
    expect(closed).toHaveAttribute('data-state', 'closed');
    expect(closed).toHaveAttribute('data-at', shared.items[1]!.outcome_at);
    expect(closed).toHaveTextContent(EN.t('pulls.state.closed'));
    expect(open).not.toHaveAttribute('data-at');
    // only the open one was asked for (it fails here: no device), the ended ones never
    await waitFor(() => expect(open).toHaveAttribute('data-state', 'failed'));
    const pulls = t.store.getState().pulls;
    expect(pullStatus(pulls, row.wg_id, pullKey({ repo: REPO, number: 21 }))).toBeNull();
    expect(pullStatus(pulls, row.wg_id, pullKey({ repo: REPO, number: 22 }))).toBeNull();
    expect(pullStatus(pulls, row.wg_id, pullKey({ repo: REPO, number: 23 }))).toMatchObject({ status: 'failed' });
    expect(screen.getByTestId('attention.pulls.more')).toHaveAttribute('data-count', String(row.pr_links));
  });

  it('shows the state the hub stored of a link whose address does not open', async () => {
    const t = await taskWorld();
    const bare = { ...shared.items[2]!, sealed: null };
    const items = [
      { ...bare, tag: 'lost', state: 'unknown', state_reason: 'not_core' },
      { ...bare, tag: 'open', state: 'open', state_reason: null },
      { ...bare, tag: 'done', state: 'ended', state_reason: 'merged' },
    ];
    t.client.on(`GET /v1/workgroups/${row.wg_id}/pr-links`, () => ({ items, next_cursor: null }));
    line(t, { ...row, org_id: t.org });
    await waitFor(() => expect(screen.getAllByTestId('attention.pull')).toHaveLength(3));
    expect(screen.getAllByTestId('attention.pull').map((entry) => entry.dataset.state)).toEqual([
      'unknown',
      'open',
      'merged',
    ]);
    expect(screen.getAllByTestId('attention.pull.state').map((word) => word.textContent)).toEqual(
      ['unknown', 'open', 'merged'].map((state) => EN.t(`pulls.state.${state}`)),
    );
    // why the hub knows no state, on the line of that link alone
    const reason = screen.getByTestId('attention.pull.unknown-reason');
    expect(reason).toHaveAttribute('data-reason', 'not_core');
    expect(reason).toHaveTextContent(EN.t('pulls.unknown.reason.not_core'));
    expect(screen.getAllByTestId('attention.pull')[0]).toContainElement(reason);
  });
});
