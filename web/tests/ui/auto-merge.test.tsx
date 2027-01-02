// Auto-merge in jsdom (ADR-695 section 10): the line "Auto-merge: <state> – <reason>" of a linked pull request as the
// hub decided it, the settings of a writer (on, off, as the task, the extra conditions), no control for a reader or an
// ended link, every reason of the closed list in both languages, and the workgroup's switch with its merge account for
// the organization's admins (read-only for everybody else).
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import de from '../../src/core/i18n/lazy/pulls.de.json';
import en from '../../src/core/i18n/lazy/pulls.en.json';
import { HubError } from '../../src/core/net/signedFetch';
import {
  AUTO_MERGE_CLASS_REASONS,
  AUTO_MERGE_NEXT,
  AUTO_MERGE_REASONS,
  AUTO_MERGE_SETTINGS,
  AUTO_MERGE_STATES,
  READ_DETAIL_CODES,
} from '../../src/core/pulls/autoMerge';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { OVERVIEW_LIMIT } from '../../src/ui/calm/Overview';
import { routes } from '../../src/ui/screens/wg-settings/routes';
import { PullsTab } from '../../src/ui/task-tabs/pulls/PullsTab';
import { company, COMPANY, world as identityWorld } from '../core/github/identity-hub';
import { idOf } from '../core/log/world';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';

const TASK = '0190f000-0000-7000-8000-000000000001';
const IDENTITY = '0190f000-0000-7000-8000-0000000000e1';
const REF = { repo: 'Org/App', number: 7 };
const MERGE = {
  setting: 'on',
  conditions: null,
  effective: true,
  state: 'waiting',
  reason: 'checks',
  refusals: 0,
  updated_at: '2026-12-11T10:00:00.000Z',
};

function base(t: TaskWorld, wg = t.wg) {
  const row = taskRow(t, { task_id: TASK, wg_id: wg }) as TaskRow;
  putTasks(t.store, [row]);
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
}

/** Opens the details of a row (calm pages WP-6): the auto-merge settings stand there, closed until asked for. */
function details(row: HTMLElement = screen.getByTestId('pulls.item')) {
  fireEvent.click(within(row).getByTestId('pulls.details.toggle'));
}

/** Opens the dialog of every listed row of a list (the design): the auto-merge and auto-fix lines stand there. */
function openAll(): void {
  for (const toggle of screen.queryAllByTestId('pulls.details.toggle')) {
    const item = toggle.closest('[data-testid="pulls.item"]');
    if (item !== null && item.querySelector('[role="dialog"]') === null) fireEvent.click(toggle);
  }
}
const opened = () => {
  openAll();
  return screen;
};

async function tab(t: TaskWorld, links: unknown[], wg = t.wg, locale: 'en' | 'de' = 'en') {
  base(t, wg);
  t.client.on(`GET /v1/workgroups/${wg}/pr-links`, () => ({ items: links, next_cursor: null }));
  const page = { path: '/o/:org/t/:task', element: <PullsTab orgId={t.org} taskId={TASK} /> };
  mount(t, [page], `/o/${t.org}/t/${TASK}`, locale);
  await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(links.length));
}

describe('the auto-merge of a linked pull request', () => {
  it('shows the hub’s state and reason, and a writer sets it with conditions', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: REF });
    await tab(t, [{ ...row, auto_merge: { ...MERGE, refusals: 2 } }]);
    const line = opened().getByTestId('pulls.auto-merge');
    expect(line).toHaveTextContent('Auto-merge: waiting – the checks are not green');
    expect(opened().getByTestId('pulls.auto-merge.state')).toHaveAttribute('data-state', 'waiting');
    // the state with its reason is a sentence: it wraps instead of making a phone's page scroll sideways (C12)
    expect(opened().getByTestId('pulls.auto-merge.state')).not.toHaveClass('whitespace-nowrap');
    expect(opened().getByTestId('pulls.auto-merge.state')).toHaveClass('min-w-0', 'max-w-full');
    // a phone's row says the state alone, the whole sentence stands in its "Details" (calm pages C2, C6)
    expect(opened().getByTestId('pulls.auto-merge.state').parentElement).toHaveClass('max-sm:hidden');
    expect(opened().getByTestId('pulls.auto-merge.state.short')).toHaveTextContent(/^Auto-merge: waiting$/);
    expect(opened().getByTestId('pulls.auto-merge.state.short').parentElement).toHaveClass('sm:hidden');
    expect(opened().getByTestId('pulls.auto-merge.refusals')).toHaveTextContent('Refused attempts on this head: 2');
    // the settings stand in the row's dialog with the line
    details();
    expect(opened().getByTestId('pulls.auto-merge.reason')).toHaveTextContent(
      /^Auto-merge: waiting – the checks are not green, or the hub could not read them at GitHub\. Next: the task waits for the running checks and repairs a red one$/,
    );
    expect(opened().getByTestId('pulls.auto-merge.reason')).toHaveClass('sm:hidden');
    // "Details" stands with the pull request, before the responsible person of the column "Author"
    const second = screen.getByTestId('pulls.details.toggle').closest('[data-testid="pulls.item"]')!;
    const order = [...second.querySelectorAll('[data-testid]')].map((node) => (node as HTMLElement).dataset.testid);
    expect(order.indexOf('pulls.details.toggle')).toBeLessThan(order.indexOf('pulls.person'));
    expect(opened().queryByTestId('pulls.auto-merge.form')).toBeNull();
    fireEvent.click(opened().getByTestId('pulls.auto-merge.settings.toggle'));
    const form = await waitFor(() => opened().getByTestId('pulls.auto-merge.form'));
    expect(form).not.toHaveTextContent('changes nothing in production');
    expect(explained('pulls.auto-merge.info', form)).toContain('every merge into the production branch');
    expect(within((openAll(), form)).getByTestId('pulls.auto-merge.setting')).toHaveValue('on');
    const route = `PUT /v1/workgroups/${t.wg}/pr-links/1/${row.tag}/auto-merge`;
    t.client.on(route, (body) => {
      const sent = body as { setting: string; conditions: unknown };
      return { ...MERGE, setting: sent.setting, conditions: sent.conditions, effective: false, state: null };
    });
    fireEvent.change(within((openAll(), form)).getByTestId('pulls.auto-merge.approvals'), { target: { value: '11' } });
    fireEvent.click(within((openAll(), form)).getByTestId('pulls.auto-merge.save'));
    expect(await waitFor(() => opened().getByTestId('pulls.auto-merge.invalid.approvals'))).toHaveTextContent(
      '0 to 10',
    );
    expect(t.client.of(route)).toHaveLength(0);
    fireEvent.change(within((openAll(), form)).getByTestId('pulls.auto-merge.approvals'), { target: { value: '1' } });
    fireEvent.change(within((openAll(), form)).getByTestId('pulls.auto-merge.checks'), {
      target: { value: 'x'.repeat(201) },
    });
    fireEvent.click(within((openAll(), form)).getByTestId('pulls.auto-merge.save'));
    expect(await waitFor(() => opened().getByTestId('pulls.auto-merge.invalid.checks'))).toBeVisible();
    fireEvent.change(within((openAll(), form)).getByTestId('pulls.auto-merge.checks'), {
      target: { value: 'lint\nunit' },
    });
    fireEvent.change(within((openAll(), form)).getByTestId('pulls.auto-merge.quiet'), { target: { value: '1441' } });
    fireEvent.click(within((openAll(), form)).getByTestId('pulls.auto-merge.save'));
    expect(await waitFor(() => opened().getByTestId('pulls.auto-merge.invalid.quietMinutes'))).toBeVisible();
    fireEvent.change(within((openAll(), form)).getByTestId('pulls.auto-merge.quiet'), { target: { value: '30' } });
    fireEvent.change(within((openAll(), form)).getByTestId('pulls.auto-merge.setting'), { target: { value: 'off' } });
    fireEvent.click(within((openAll(), form)).getByTestId('pulls.auto-merge.save'));
    expect(await waitFor(() => opened().getByTestId('pulls.auto-merge.saved'))).toBeVisible();
    expect(t.client.of(route)[0]!.body).toEqual({
      setting: 'off',
      conditions: { github_approvals: 1, checks: ['lint', 'unit'], quiet_minutes: 30 },
    });
    // the line follows the hub's answer
    await waitFor(() =>
      expect(opened().getByTestId('pulls.auto-merge')).toHaveTextContent('Auto-merge: off – the checks are not green'),
    );
    // a refusal is shown in words
    t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(within((openAll(), form)).getByTestId('pulls.auto-merge.save'));
    const failed = await waitFor(() => opened().getByTestId('pulls.auto-merge.failed'));
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed.textContent).not.toContain('forbidden');
  });

  it('prefills the stored conditions and shows a link that only follows the task without a line', async () => {
    const t = await taskWorld();
    const set = await sealedRow(t, { task: TASK, ref: REF });
    const plain = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    const conditions = { github_approvals: 2, checks: ['lint'], quiet_minutes: 15 };
    const inherit = { ...MERGE, setting: 'inherit', effective: false, state: null, reason: 'workgroup_off' };
    await tab(t, [
      { ...set, auto_merge: { ...MERGE, state: null, reason: null, conditions } },
      { ...plain, auto_merge: inherit },
    ]);
    const [first, second] = screen.getAllByTestId('pulls.item');
    expect(within((openAll(), first!)).getByTestId('pulls.auto-merge')).toHaveTextContent('Auto-merge: on');
    expect(within((openAll(), second!)).queryByTestId('pulls.auto-merge')).toBeNull();
    details(first);
    details(second);
    fireEvent.click(within((openAll(), first!)).getByTestId('pulls.auto-merge.settings.toggle'));
    expect(within((openAll(), first!)).getByTestId('pulls.auto-merge.approvals')).toHaveValue('2');
    expect(within((openAll(), first!)).getByTestId('pulls.auto-merge.checks')).toHaveValue('lint');
    expect(within((openAll(), first!)).getByTestId('pulls.auto-merge.quiet')).toHaveValue('15');
    fireEvent.click(within((openAll(), second!)).getByTestId('pulls.auto-merge.settings.toggle'));
    expect(within((openAll(), second!)).getByTestId('pulls.auto-merge.setting')).toHaveValue('inherit');
  });

  it('shows the state tones and offers no settings for an ended link, an older hub or a reader', async () => {
    const t = await taskWorld();
    const ended = await sealedRow(t, { task: TASK, ref: REF, outcome: 'merged' });
    const older = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    const merged = { ...MERGE, state: 'merged', reason: null };
    await tab(t, [{ ...ended, auto_merge: merged }, older]);
    const [first, second] = screen.getAllByTestId('pulls.item');
    expect(within((openAll(), first!)).getByTestId('pulls.auto-merge.state')).toHaveAttribute('data-tone', 'good');
    expect(within((openAll(), first!)).getByTestId('pulls.auto-merge')).toHaveTextContent(
      'Auto-merge: merged automatically',
    );
    details(first);
    details(second);
    expect(within((openAll(), first!)).queryByTestId('pulls.auto-merge.settings')).toBeNull();
    expect(within((openAll(), second!)).queryByTestId('pulls.auto-merge')).toBeNull();
    // a hub before ADR-695 names no setting: the form starts as the task, without conditions
    fireEvent.click(within((openAll(), second!)).getByTestId('pulls.auto-merge.settings.toggle'));
    expect(within((openAll(), second!)).getByTestId('pulls.auto-merge.setting')).toHaveValue('inherit');
    expect(within((openAll(), second!)).getByTestId('pulls.auto-merge.approvals')).toHaveValue('');
  });

  it('shows a reader the line without a control', async () => {
    const t = await taskWorld({ member: true });
    const one = await idOf('wg auto-merge read');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    await t.world.batch(t.ada, [{ type: 'grant', subject: t.me.id, wg: one, access: 'read' }]);
    act(() => setLog(t.store, t.org, t.world.log!));
    act(() => addKeys(t.store, t.org, t.world.held.get(t.me.id)!));
    const row = await sealedRow(t, { task: TASK, ref: REF, linkedBy: t.ada.id, wg: one });
    await tab(t, [{ ...row, auto_merge: { ...MERGE, state: 'stopped', reason: 'stopped', refusals: 3 } }], one);
    // the link opens, so only the missing right leaves the settings out
    expect(screen.queryByTestId('pulls.unavailable')).toBeNull();
    expect(opened().getByTestId('pulls.auto-merge.state')).toHaveAttribute('data-tone', 'bad');
    expect(opened().getByTestId('pulls.auto-merge')).toHaveTextContent('stopped after three refused merges');
    details();
    expect(screen.getByTestId('pulls.details.panel')).not.toBeEmptyDOMElement();
    expect(opened().queryByTestId('pulls.auto-merge.settings')).toBeNull();
  });

  it('offers an admin the settings without write access of their own, until the workgroup is archived', async () => {
    const t = await taskWorld({ member: true });
    const one = await idOf('wg auto-merge admin');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    await t.world.batch(t.ada, [{ type: 'grant', subject: t.me.id, wg: one, access: 'read' }]);
    await t.world.batch(t.ada, [{ type: 'role', subject: t.me.id, role: 'admin' }]);
    act(() => setLog(t.store, t.org, t.world.log!));
    act(() => addKeys(t.store, t.org, t.world.held.get(t.me.id)!));
    expect(t.world.state.isAdmin(t.me.id)).toBe(true);
    expect(t.world.state.canWriteWg(t.me.id, one)).toBe(false);
    const row = await sealedRow(t, { task: TASK, ref: REF, linkedBy: t.ada.id, wg: one });
    await tab(t, [{ ...row, auto_merge: MERGE }], one);
    expect(opened().getByTestId('pulls.auto-merge.settings')).toBeVisible();
    // what else a writer does in the row stays with writers
    expect(opened().queryByTestId('pulls.person.change')).toBeNull();
    await t.world.batch(t.ada, [{ type: 'wg_archive', wg: one }]);
    act(() => setLog(t.store, t.org, t.world.log!));
    await waitFor(() => expect(opened().queryByTestId('pulls.auto-merge.settings')).toBeNull());
    // the link itself still opens: the archive alone took the settings away
    expect(opened().queryByTestId('pulls.unavailable')).toBeNull();
  });

  it('says why a head is in no class (ADR-1276), and the rule itself when the hub names no reason', async () => {
    const t = await taskWorld();
    const why = await sealedRow(t, { task: TASK, ref: REF });
    const bare = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    const switched = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 9 } });
    await tab(t, [
      { ...why, auto_merge: { ...MERGE, reason: 'not_eligible', class_reason: 'no_class' } },
      { ...bare, auto_merge: { ...MERGE, reason: 'not_eligible' } },
      { ...switched, auto_merge: { ...MERGE, reason: 'not_eligible', class_reason: 'switch_on' } },
    ]);
    const [first, second, third] = opened().getAllByTestId('pulls.auto-merge');
    expect(first).toHaveTextContent(
      'Auto-merge: waiting – not eligible: the change is neither tests only nor a declared bug fix or feature behind a switch',
    );
    expect(first).toHaveAttribute('data-class-reason', 'no_class');
    expect(second).toHaveTextContent('not eligible: auto-merge is only for changes that alter nothing in production');
    expect(second).toHaveAttribute('data-class-reason', '');
    // the owner's correction of 2026-12-16: why a declared class does not hold
    expect(third).toHaveTextContent('not eligible: the change switches a feature on staging or production');
    expect(third).toHaveAttribute('data-class-reason', 'switch_on');
  });

  it('says that a person merges the pull request of no admin (owner, 2026-12-26)', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: REF });
    await tab(t, [{ ...row, auto_merge: { ...MERGE, reason: 'not_admin' } }]);
    expect(opened().getByTestId('pulls.auto-merge')).toHaveTextContent(
      'Auto-merge: waiting – the hub could not confirm that a task of an admin created it, and it merges only those by itself; a person merges this one, or an admin sets a merge order',
    );
  });

  it.each([
    [
      'en',
      'heavy test runs are open or red. Next: the task enters the results of the heavy test runs',
      'the text lacks a required summary. Next: the task adds the summary to the text',
      'Next: a person sets auto-merge again, or a new head comes',
      [
        'Next: the task repairs what a first review found, if there is one, and gets one without a merge blocker',
        'Next: the task resolves the conflict with the base, if GitHub reports one',
        'still a draft: the hub cannot write for this organization right now. Next: a person marks it ready, or the hub once it can write again',
        'in three tries. Next: a person marks it ready',
        'which approval rules apply or how the heavy test runs ended. Next: the hub reads it again, or a person marks it ready',
        'the pull request is a draft. Next: the hub marks it ready once nothing else holds it',
        "Next: a person allows a merge commit or a squash on the base in GitHub's settings, or the hub reads them again",
      ],
    ],
    [
      'de',
      'schwere Testläufe sind offen oder rot. Als Nächstes: der Task trägt die Ergebnisse der schweren Testläufe ein',
      'im Text fehlt eine verlangte Zusammenfassung. Als Nächstes: der Task ergänzt die Zusammenfassung im Text',
      'Als Nächstes: eine Person stellt Auto-Merge neu ein, oder ein neuer Stand kommt',
      [
        'Als Nächstes: der Task behebt, was ein erster Review fand, falls es einen gibt, und holt einen ohne Merge-Blocker',
        'Als Nächstes: der Task löst den Konflikt mit der Basis, falls GitHub einen meldet',
        'der Hub kann für diese Organisation gerade nicht schreiben. Als Nächstes: eine Person nimmt ihn aus dem Entwurf, oder der Hub, sobald er wieder schreiben kann',
        'nicht aus dem Entwurf nehmen. Als Nächstes: eine Person nimmt ihn aus dem Entwurf',
        'welche Freigaberegeln gelten oder wie die schweren Testläufe ausgingen. Als Nächstes: der Hub liest es erneut, oder eine Person nimmt ihn aus dem Entwurf',
        'der Pull Request ist ein Entwurf. Als Nächstes: der Hub nimmt ihn aus dem Entwurf, sobald ihn nichts anderes mehr aufhält',
        'Als Nächstes: eine Person erlaubt auf der Basis einen Merge-Commit oder einen Squash in den Einstellungen von GitHub, oder der Hub liest sie erneut',
      ],
    ],
  ] as const)(
    'names what holds a draft, and what comes next and who does it (%s)',
    async (locale, rows, summary, again, steps) => {
      const links = [
        { ...MERGE, reason: 'heavy_rows' },
        { ...MERGE, reason: 'summary_missing' },
        { ...MERGE, state: 'stopped', reason: 'stopped', refusals: 3 },
        { ...MERGE, reason: 'refused', refusals: 1 },
        ...[
          'review1',
          'not_mergeable',
          'ready_writer_unavailable',
          'ready_stopped',
          'ready_unread',
          'draft',
          'merge_method',
        ].map((reason) => ({ ...MERGE, reason })),
      ];
      // the tab shows the newest `OVERVIEW_LIMIT` links alone, so more of them are shown one page after the other
      const words: string[] = [];
      for (let from = 0; from < links.length; from += OVERVIEW_LIMIT) {
        cleanup();
        const t = await taskWorld();
        const served = [];
        for (const [at, auto_merge] of links.slice(from, from + OVERVIEW_LIMIT).entries()) {
          served.push({
            ...(await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 + at } })),
            auto_merge,
          });
        }
        await tab(t, served, t.wg, locale);
        for (const state of opened().getAllByTestId('pulls.auto-merge.state')) words.push(state.textContent ?? '');
      }
      const [first, second, third, fourth, ...others] = words;
      expect(first).toContain(rows);
      expect(second).toContain(summary);
      expect(third).toContain(again);
      // the words of a refused attempt say themselves what the hub does next
      expect(fourth).not.toMatch(/Next:|Als Nächstes:/);
      // true for a review that is missing and one that found defects, and for a draft the hub does not mark ready
      expect(others).toHaveLength(steps.length);
      for (const [at, step] of steps.entries()) expect(others[at]).toContain(step);
    },
  );

  it('names why the hub has no facts of the head, with what it knows (ADR-1316 P5)', async () => {
    const t = await taskWorld();
    const throttled = await sealedRow(t, { task: TASK, ref: REF });
    const unread = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    const tied = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Ops', number: 9 } });
    const odd = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Web', number: 10 } });
    const older = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Cli', number: 11 } });
    const detail = {
      source: 'hub',
      code: 'rate_limited',
      status: 403,
      message: 'API rate limit exceeded for installation ID 1.',
      remaining: 0,
      reset_at: '2026-12-15T19:13:01.000Z',
    };
    await tab(t, [
      { ...throttled, auto_merge: { ...MERGE, reason: 'read_throttled', detail } },
      { ...unread, auto_merge: { ...MERGE, reason: 'not_read_yet', detail: { reconcile_seconds: 60 } } },
      { ...tied, auto_merge: { ...MERGE, reason: 'not_tied', detail: {} } },
      { ...odd, auto_merge: { ...MERGE, reason: 'read_failed', detail: { source: 'hub', code: 'new_code' } } },
      { ...older, auto_merge: { ...MERGE, reason: 'read_failed', detail: { source: 'device' } } },
    ]);
    const [first, second, third, fourth, fifth] = screen.getAllByTestId('pulls.item');
    expect(within((openAll(), first!)).getByTestId('pulls.auto-merge')).toHaveTextContent(
      "held by GitHub's rate limit",
    );
    const text = within((openAll(), first!)).getByTestId('pulls.auto-merge.detail');
    expect(text).toHaveTextContent(
      /^until .+ · the hub's read · GitHub: rate limit reached, HTTP 403, "API rate limit.+", 0 points left$/,
    );
    // GitHub's code in words; the code itself only on demand (calm pages C8)
    expect(text.textContent).not.toContain('rate_limited');
    expect(text).toHaveAttribute('title', 'rate_limited');
    expect(text).toHaveAttribute('data-code', 'rate_limited');
    expect(within((openAll(), second!)).getByTestId('pulls.auto-merge.detail')).toHaveTextContent(
      'read within 60 seconds',
    );
    expect(within((openAll(), second!)).getByTestId('pulls.auto-merge.detail')).not.toHaveAttribute('title');
    // a detail that names nothing shows nothing beside the reason
    expect(within((openAll(), third!)).getByTestId('pulls.auto-merge')).toHaveTextContent(
      'the hub cannot tie this link to a pull request it reads',
    );
    expect(within((openAll(), third!)).queryByTestId('pulls.auto-merge.detail')).toBeNull();
    // a code the catalog does not know is another error, never shown raw
    const other = within((openAll(), fourth!)).getByTestId('pulls.auto-merge.detail');
    expect(other).toHaveTextContent("the hub's read · GitHub: another error");
    expect(other.textContent).not.toContain('new_code');
    expect(other).toHaveAttribute('title', 'new_code');
    // the device's read that a runner before ADR-1316 P5 reported without a cause says so
    expect(within((openAll(), fifth!)).getByTestId('pulls.auto-merge.detail')).toHaveTextContent(
      "the device's read · no cause named",
    );
  });

  describe('what holds it (contracts/changes/PR-LINK-HELD.md)', () => {
    const AT = '2027-01-02T00:51:00.000Z';
    const NO_STATE = { ...MERGE, setting: 'off', effective: false, state: null, reason: null };
    const setOff = (by: string, more: Record<string, unknown> = {}) => ({
      kind: 'off',
      link: 'own',
      by,
      at: AT,
      via: 'person',
      task_id: TASK,
      reason: 'guard',
      ...more,
    });

    it.each(['en', 'de'] as const)('names who set the pull request off, through what and when (%s)', async (locale) => {
      const t = await taskWorld();
      const rows = [];
      for (const number of [7, 8, 9]) {
        rows.push(await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number } }));
      }
      const held = [
        setOff(t.me.id),
        setOff(t.ada.id, { link: 'other', via: 'session', reason: null }),
        setOff(t.ada.id, { link: 'other_workgroup', via: null, task_id: null, reason: null }),
      ];
      await tab(
        t,
        rows.map((row, at) => ({ ...row, auto_merge: NO_STATE, auto_merge_held: held[at] })),
        t.wg,
        locale,
      );
      openAll();
      const [own, other, elsewhere] = screen.getAllByTestId('pulls.item').map((row) => within(row));
      const session = locale === 'en' ? /through a session/ : /über eine Session/;
      const line = own!.getByTestId('pulls.auto-merge.held');
      expect(line).toHaveTextContent(locale === 'en' ? /^set by \S.*, \S/ : /^eingestellt von \S.*, \S/);
      expect(line).not.toHaveTextContent(session);
      expect(line).toHaveAttribute('data-by', t.me.id);
      expect(line).toHaveAttribute('data-via', 'person');
      // an ID is never shown (calm pages C8), and the own link needs no word of whose it is
      expect(line).not.toHaveTextContent(t.me.id);
      expect(own!.queryByTestId('pulls.auto-merge.held.link')).toBeNull();
      expect(own!.getByTestId('pulls.auto-merge.held.last')).toHaveAttribute('data-reason', 'guard');
      expect(other!.getByTestId('pulls.auto-merge.held')).toHaveTextContent(session);
      expect(other!.getByTestId('pulls.auto-merge.held.link')).toHaveAttribute('data-link', 'other');
      expect(other!.queryByTestId('pulls.auto-merge.held.last')).toBeNull();
      // nobody knows through what: a setting of before the hub kept it
      expect(elsewhere!.getByTestId('pulls.auto-merge.held')).toHaveAttribute('data-via', '');
      expect(elsewhere!.getByTestId('pulls.auto-merge.held')).not.toHaveTextContent(session);
      expect(elsewhere!.getByTestId('pulls.auto-merge.held.link')).toHaveAttribute('data-link', 'other_workgroup');
    });

    it('names nobody where the hub does not say who set a link of another workgroup', async () => {
      const t = await taskWorld();
      const row = await sealedRow(t, { task: TASK, ref: REF });
      const held = { ...setOff(t.ada.id), link: 'other_workgroup', by: null, task_id: null };
      await tab(t, [{ ...row, auto_merge: NO_STATE, auto_merge_held: held }]);
      const line = opened().getByTestId('pulls.auto-merge.held');
      expect(line).toHaveTextContent(/^set in another workgroup, \S/);
      expect(line).toHaveAttribute('data-by', '');
    });

    it('says that the task is closed, also with the default setting', async () => {
      const t = await taskWorld();
      const row = await sealedRow(t, { task: TASK, ref: REF });
      const held = { kind: 'task_closed', at: AT, reason: 'checks' };
      await tab(t, [{ ...row, auto_merge: { ...NO_STATE, setting: 'inherit' }, auto_merge_held: held }]);
      const line = opened().getByTestId('pulls.auto-merge.held');
      expect(line).toHaveTextContent(/^its task is closed since \S/);
      expect(line).not.toHaveAttribute('data-by');
      expect(opened().getByTestId('pulls.auto-merge.held.last')).toHaveTextContent(
        'The last reason before: the checks are not green',
      );
    });

    it('names the one command that releases the rules documents of exactly this commit, and copies it', async () => {
      const t = await taskWorld();
      const row = await sealedRow(t, { task: TASK, ref: REF });
      const plain = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
      const waiting = { ...MERGE, reason: 'rules_release' };
      await tab(t, [
        { ...row, auto_merge: waiting, auto_merge_held: { kind: 'rules_release', head_sha: 'a'.repeat(40) } },
        // an older hub names no head, so the page names no command
        { ...plain, auto_merge: waiting },
      ]);
      openAll();
      const [first, second] = screen.getAllByTestId('pulls.item').map((item) => within(item));
      const command = `agent-platform pr release-rules --repo Org/App --pr 7 --head ${'a'.repeat(40)}`;
      expect(first!.getByTestId('pulls.auto-merge.release')).toHaveTextContent(command);
      expect(first!.queryByTestId('pulls.auto-merge.held')).toBeNull();
      const writeText = vi.fn(async (_text: string) => undefined);
      Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
      fireEvent.click(first!.getByTestId('pulls.auto-merge.release.copy'));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith(command));
      expect(second!.queryByTestId('pulls.auto-merge.release')).toBeNull();
    });
  });

  it('has a text for every reason, state and setting in both languages', () => {
    const catalogs = [en, de] as Record<string, string>[];
    for (const catalog of catalogs) {
      for (const why of AUTO_MERGE_CLASS_REASONS) expect(catalog[`auto-merge.class-reason.${why}`], why).toBeTruthy();
      for (const reason of AUTO_MERGE_REASONS) expect(catalog[`auto-merge.reason.${reason}`], reason).toBeTruthy();
      for (const reason of AUTO_MERGE_NEXT) expect(catalog[`auto-merge.next.${reason}`], reason).toBeTruthy();
      for (const code of [...READ_DETAIL_CODES, 'other']) {
        expect(catalog[`auto-merge.detail.code.${code}`], code).toBeTruthy();
      }
      for (const state of AUTO_MERGE_STATES) expect(catalog[`auto-merge.state.${state}`], state).toBeTruthy();
      for (const setting of AUTO_MERGE_SETTINGS) {
        expect(catalog[`auto-merge.setting.${setting}`], setting).toBeTruthy();
        expect(catalog[`auto-merge.choice.${setting}`], setting).toBeTruthy();
      }
    }
    expect(Object.keys(de).sort()).toEqual(Object.keys(en).sort());
  });
});

function settingsPage(t: Parameters<typeof mount>[0]) {
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
  t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => ({
    released: false,
    set_by: null,
    set_at: null,
    configured: true,
    queries: [],
    next_before: null,
  }));
  mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings`);
}

describe('the workgroup’s auto-merge switch', () => {
  it('lets an admin switch it and choose the merge account', async () => {
    const t = await taskWorld();
    let release: Record<string, unknown> = { enabled: false, identity_id: null, set_by: null, set_at: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/auto-merge`, () => release);
    t.client.on(`PUT /v1/workgroups/${t.wg}/auto-merge`, (body) => {
      release = { ...(body as object), set_by: t.me.id, set_at: '2026-12-11T10:00:00.000Z' };
      return release;
    });
    settingsPage(t);
    const state = await screen.findByTestId('wg-settings.auto-merge.state');
    expect(state).toHaveTextContent('Auto-merge is off');
    // a card without a sentence under its heading (the design)
    expect(screen.getByTestId('wg-settings.auto-merge')).not.toHaveTextContent('never merges into staging or main');
    fireEvent.click(screen.getByTestId('wg-settings.auto-merge.toggle'));
    await waitFor(() => expect(screen.getByTestId('wg-settings.auto-merge.state')).toHaveTextContent('is on since'));
    expect(screen.getByTestId('wg-settings.auto-merge.state')).not.toHaveTextContent('2026-12-11T10:00:00.000Z');
    expect(screen.getByTestId('wg-settings.auto-merge.no-account')).toBeVisible();
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/auto-merge`)[0]!.body).toEqual({ enabled: true, identity_id: null });
    // an account the hub names but does not offer here (another admin chose it meanwhile) stays shown; choosing none
    // takes it away
    t.client.on(`PUT /v1/workgroups/${t.wg}/auto-merge`, (body) => ({
      ...(body as object),
      identity_id: IDENTITY,
      set_by: t.me.id,
      set_at: null,
    }));
    fireEvent.click(screen.getByTestId('wg-settings.auto-merge.toggle'));
    await waitFor(() => expect(screen.getByTestId('wg-settings.auto-merge.state')).toHaveTextContent('is off'));
    const select = screen.getByTestId('wg-settings.auto-merge.account');
    expect(select).toHaveValue(IDENTITY);
    expect(select).toHaveTextContent('not offered for this workgroup');
    t.client.on(`PUT /v1/workgroups/${t.wg}/auto-merge`, (body) => ({
      ...(body as object),
      set_by: null,
      set_at: null,
    }));
    fireEvent.change(select, { target: { value: '' } });
    await waitFor(() => expect(screen.getByTestId('wg-settings.auto-merge.account')).toHaveValue(''));
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/auto-merge`).at(-1)!.body).toEqual({
      enabled: false,
      identity_id: null,
    });
    t.client.on(`PUT /v1/workgroups/${t.wg}/auto-merge`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('wg-settings.auto-merge.toggle'));
    expect((await screen.findByTestId('wg-settings.auto-merge.failed')).textContent).not.toContain('forbidden');
  });

  it('offers the company accounts the hub lists for the workgroup as merge account', async () => {
    const { t, hub } = await identityWorld({});
    company(hub, COMPANY);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/workgroups/${t.wg}/auto-merge`, () => ({
      enabled: true,
      identity_id: null,
      set_by: null,
      set_at: null,
    }));
    t.client.on(`PUT /v1/workgroups/${t.wg}/auto-merge`, (body) => ({
      ...(body as object),
      set_by: null,
      set_at: null,
    }));
    settingsPage(t);
    const select = await screen.findByTestId('wg-settings.auto-merge.account');
    await waitFor(() => expect(within(select).getAllByRole('option')).toHaveLength(2));
    fireEvent.change(select, { target: { value: COMPANY } });
    await waitFor(() => expect(screen.getByTestId('wg-settings.auto-merge.account')).toHaveValue(COMPANY));
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/auto-merge`)[0]!.body).toEqual({
      enabled: true,
      identity_id: COMPANY,
    });
    expect(screen.queryByTestId('wg-settings.auto-merge.no-account')).toBeNull();
  });

  it('shows a member the switch and the account without a control', async () => {
    const t = await taskWorld({ member: true });
    t.client.on(`GET /v1/workgroups/${t.wg}/auto-merge`, () => ({
      enabled: true,
      identity_id: IDENTITY,
      set_by: t.ada.id,
      set_at: null,
    }));
    settingsPage(t);
    // without a row the hub answers on with no time: on by default, never "on since ."
    const state = await screen.findByTestId('wg-settings.auto-merge.state');
    expect(state).toHaveTextContent('Auto-merge is on by default.');
    expect(state).not.toHaveTextContent('since');
    expect(screen.getByTestId('wg-settings.auto-merge.account.view')).toHaveTextContent('not offered');
    expect(screen.queryByTestId('wg-settings.auto-merge.toggle')).toBeNull();
    expect(screen.queryByTestId('wg-settings.auto-merge.account')).toBeNull();
    expect(screen.queryByTestId('wg-settings.auto-merge.no-account')).toBeNull();
  });

  it('names no account when none is chosen, and says when the switch cannot be read', async () => {
    const t = await taskWorld({ member: true });
    t.client.on(`GET /v1/workgroups/${t.wg}/auto-merge`, () => ({
      enabled: false,
      identity_id: null,
      set_by: null,
      set_at: null,
    }));
    settingsPage(t);
    expect(await screen.findByTestId('wg-settings.auto-merge.account.view')).toHaveTextContent('No merge account');
    const s = await taskWorld();
    s.client.on(`GET /v1/workgroups/${s.wg}/auto-merge`, () => ({ enabled: 'yes' }));
    settingsPage(s);
    expect((await screen.findAllByTestId('wg-settings.auto-merge.failed')).length).toBeGreaterThan(0);
  });
});
