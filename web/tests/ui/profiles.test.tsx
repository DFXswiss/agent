// Rights profiles in the web client (ADR-094 sections 2, 5-7): the profiles section and the merge rules of the
// workgroup settings, the profile of a task and the role of every session; nothing is restricted by default.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putSession, putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { RoleBadge } from '../../src/ui/profiles/RoleBadge';
import { TaskProfile } from '../../src/ui/screens/task/TaskProfile';
import { routes } from '../../src/ui/screens/wg-settings/routes';
import { sessionRow, taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';

const REVIEW = { name: 'review', operations: ['review.verdict'], reads: 'all' };
const PROFILES = {
  profiles: [
    { ...REVIEW, scope: 'builtin', updated_at: null },
    { name: 'triage', operations: ['github.get_issue'], reads: 'task', scope: 'wg', updated_at: null },
    { name: 'auditor', operations: [], reads: 'workgroup', scope: 'org', updated_at: null },
  ],
  classes: { 'github.get_issue': 'read', 'review.verdict': 'review' },
};

function serve(t: TaskWorld) {
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
  t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => PROFILES);
  let seq = 40;
  t.client.on('POST /v1/events', (body) => {
    const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
    seq += 1;
    return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: seq }] };
  });
  // settings count as saved only once the hub took their merge rules
  const constraints = `/v1/workgroups/${t.wg}/merge-constraints`;
  t.client.on(`GET ${constraints}`, () => ({ constraints: null, newest_seq: seq, state: 'current' }));
  t.client.on(`PUT ${constraints}`, () => ({}));
}

describe('workgroup profiles and merge rules', () => {
  it('lists the profiles, adds and deletes own ones', async () => {
    const t = await taskWorld();
    serve(t);
    t.client.on(`PUT /v1/workgroups/${t.wg}/agent-profiles/scan`, () => ({}));
    t.client.on(`PUT /v1/orgs/${t.org}/agent-profiles/scan`, () => {
      throw new HubError('forbidden', 403);
    });
    t.client.on(`DELETE /v1/workgroups/${t.wg}/agent-profiles/triage`, () => ({}));
    t.client.on(`DELETE /v1/orgs/${t.org}/agent-profiles/auditor`, () => ({}));
    mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings`);
    await waitFor(() => expect(screen.getAllByTestId('wg-settings.profile')).toHaveLength(3));
    // the profiles table: Delete in the row menu of each profile the user may delete
    expect(screen.getAllByTestId('wg-settings.profile.menu.more')).toHaveLength(2);
    const save = screen.getByTestId('wg-settings.profile.save');
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId('wg-settings.profile.name'), { target: { value: ' scan ' } });
    fireEvent.change(screen.getByTestId('wg-settings.profile.reads'), { target: { value: 'task' } });
    const types = screen.getAllByTestId('wg-settings.profile.type');
    fireEvent.click(types[0]!);
    fireEvent.click(types[1]!);
    fireEvent.click(types[1]!);
    fireEvent.click(save);
    await waitFor(() => expect(t.client.of(`PUT /v1/workgroups/${t.wg}/agent-profiles/scan`)).toHaveLength(1));
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/agent-profiles/scan`)[0]!.body).toEqual({
      operations: ['github.get_issue'],
      reads: 'task',
    });
    fireEvent.change(screen.getByTestId('wg-settings.profile.scope'), { target: { value: 'org' } });
    fireEvent.click(save);
    expect(await screen.findByTestId('wg-settings.profiles.error')).toBeVisible();
    for (const more of screen.getAllByTestId('wg-settings.profile.menu.more')) {
      fireEvent.click(more);
      fireEvent.click(screen.getByTestId('wg-settings.profile.delete'));
    }
    await waitFor(() => expect(t.client.of(`DELETE /v1/orgs/${t.org}/agent-profiles/auditor`)).toHaveLength(1));
    expect(t.client.of(`DELETE /v1/workgroups/${t.wg}/agent-profiles/triage`)).toHaveLength(1);
  });

  it.each(['answers', 'fails'])('keeps the newest read when an earlier one %s after it', async (end) => {
    const t = await taskWorld();
    serve(t);
    const route = `GET /v1/workgroups/${t.wg}/agent-profiles`;
    t.client.on(route, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`DELETE /v1/workgroups/${t.wg}/agent-profiles/triage`, () => ({}));
    mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings/profiles`);
    const retry = await screen.findByTestId('wg-settings.profiles.failed.retry');
    // two retries: the first answers after the second
    const held: { resolve: (value: unknown) => void; reject: (error: unknown) => void }[] = [];
    t.client.on(route, () => new Promise((resolve, reject) => held.push({ resolve, reject })));
    fireEvent.click(retry);
    fireEvent.click(retry);
    await waitFor(() => expect(held).toHaveLength(2));
    await act(async () => held[1]!.resolve({ ...PROFILES, profiles: PROFILES.profiles.slice(0, 2) }));
    await waitFor(() => expect(screen.getAllByTestId('wg-settings.profile')).toHaveLength(2));
    await act(async () => {
      if (end === 'answers') held[0]!.resolve(PROFILES);
      else held[0]!.reject(new HubError('unavailable', 503));
    });
    expect(screen.getAllByTestId('wg-settings.profile')).toHaveLength(2);
    expect(screen.queryByTestId('wg-settings.profiles.failed.retry')).toBeNull();
  });

  it('shows the first ten profiles and leads to the list page of all of them', async () => {
    const t = await taskWorld();
    serve(t);
    const profiles = Array.from({ length: 12 }, (_, i) => ({
      name: `own-${String(i).padStart(2, '0')}`,
      operations: ['github.get_issue'],
      reads: 'task',
      scope: i === 11 ? 'org' : 'wg',
      updated_at: null,
    }));
    t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, (_body, target) =>
      target.includes('limit=10')
        ? { ...PROFILES, profiles: profiles.slice(0, 10), total: 12 }
        : { ...PROFILES, profiles },
    );
    t.client.on(`DELETE /v1/orgs/${t.org}/agent-profiles/own-11`, () => ({}));
    mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings`);
    await waitFor(() => expect(screen.getAllByTestId('wg-settings.profile')).toHaveLength(10));
    const all = screen.getByTestId('wg-settings.profiles.first.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/settings/profiles`);
    fireEvent.click(all);
    await waitFor(() => expect(screen.getAllByTestId('wg-settings.profile')).toHaveLength(12));
    // where a profile is defined is a filter of the page; one of the organization is deleted there
    cleanup();
    mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings/profiles?scope=org`);
    await waitFor(() => expect(screen.getAllByTestId('wg-settings.profile')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('wg-settings.profile.menu.more'));
    fireEvent.click(screen.getByTestId('wg-settings.profile.delete'));
    await waitFor(() => expect(t.client.of(`DELETE /v1/orgs/${t.org}/agent-profiles/own-11`)).toHaveLength(1));
  });

  it.each([
    [10, null],
    [undefined, /^Show all$/],
  ] as const)('links to all of exactly ten profiles only without a total of the hub (%s)', async (total, link) => {
    const t = await taskWorld();
    serve(t);
    const profiles = Array.from({ length: 10 }, (_, i) => ({ ...PROFILES.profiles[1]!, name: `own-${i}` }));
    t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => ({
      ...PROFILES,
      profiles,
      ...(total !== undefined && { total }),
    }));
    mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings`);
    await waitFor(() => expect(screen.getAllByTestId('wg-settings.profile')).toHaveLength(10));
    const all = screen.queryByTestId('wg-settings.profiles.first.show-all');
    if (link === null) expect(all).toBeNull();
    else expect(all).toHaveTextContent(link);
  });

  it('searches more than ten operation types, names the chosen ones and saves them', async () => {
    const names = Array.from({ length: 12 }, (_, index) => `area.type_${String(index).padStart(2, '0')}`);
    for (const [locale, search, chosen, more] of [
      ['en', 'Search operation types', 'Chosen (2): area.type_01, area.type_11', 'Showing 10 of 12'],
      ['de', 'Operationstypen suchen', 'Gewählt (2): area.type_01, area.type_11', '10 von 12 angezeigt'],
    ] as const) {
      cleanup();
      const t = await taskWorld();
      serve(t);
      const classes = Object.fromEntries(names.map((name) => [name, 'read']));
      t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => ({ ...PROFILES, classes }));
      t.client.on(`PUT /v1/workgroups/${t.wg}/agent-profiles/scan`, () => ({}));
      mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings`, locale);
      const shown = () => screen.queryAllByTestId('wg-settings.profile.type').map((box) => box.dataset.type);
      await waitFor(() => expect(shown()).toEqual(names.slice(0, 10)));
      expect(screen.getByTestId('wg-settings.profile.types.choices.more')).toHaveTextContent(more);
      const field = screen.getByTestId('wg-settings.profile.types.choices.search');
      expect(field).toHaveAccessibleName(search);
      fireEvent.click(screen.getByRole('checkbox', { name: 'area.type_01' }));
      fireEvent.change(field, { target: { value: 'TYPE_11' } });
      expect(shown()).toEqual(['area.type_11']);
      fireEvent.click(screen.getByRole('checkbox', { name: 'area.type_11' }));
      // the first one stays chosen and named while the search hides it
      expect(screen.getByTestId('wg-settings.profile.types.choices.chosen')).toHaveTextContent(chosen);
      fireEvent.change(screen.getByTestId('wg-settings.profile.name'), { target: { value: 'scan' } });
      fireEvent.click(screen.getByTestId('wg-settings.profile.save'));
      await waitFor(() => expect(t.client.of(`PUT /v1/workgroups/${t.wg}/agent-profiles/scan`)).toHaveLength(1));
      expect(t.client.of(`PUT /v1/workgroups/${t.wg}/agent-profiles/scan`)[0]!.body).toEqual({
        operations: ['area.type_01', 'area.type_11'],
        reads: 'all',
      });
    }
  });

  it('shows a failed list and saves the merge rules with the settings', async () => {
    const t = await taskWorld();
    serve(t);
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return PROFILES;
    });
    mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings`);
    expect(await screen.findByTestId('wg-settings.profiles.failed')).toBeVisible();
    fail = false;
    fireEvent.click(screen.getByTestId('wg-settings.profiles.failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('wg-settings.profiles.failed')).toBeNull());
    expect(screen.getAllByTestId('wg-settings.profile')).toHaveLength(3);
    fireEvent.change(screen.getByTestId('wg-settings.merge.verdicts'), { target: { value: '2' } });
    fireEvent.change(screen.getByTestId('wg-settings.merge.verdicts'), { target: { value: '' } });
    fireEvent.change(screen.getByTestId('wg-settings.merge.verdicts'), { target: { value: '1' } });
    fireEvent.change(screen.getByTestId('wg-settings.merge.profile'), { target: { value: 'qa' } });
    fireEvent.change(screen.getByTestId('wg-settings.merge.approvals'), { target: { value: '1' } });
    fireEvent.click(screen.getByTestId('wg-settings.merge.green'));
    fireEvent.click(screen.getByTestId('wg-settings.merge.separate'));
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.saved')).toBeVisible();
    expect(screen.getByTestId('wg-settings.merge.separate')).toBeChecked();
    expect(screen.getByTestId('wg-settings.merge.profile')).toHaveValue('qa');
  });

  it('offers organization profiles to admins only', async () => {
    const t = await taskWorld({ member: true });
    serve(t);
    mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings`);
    await waitFor(() => expect(screen.getAllByTestId('wg-settings.profile')).toHaveLength(3));
    expect(screen.getAllByTestId('wg-settings.profile.menu.more')).toHaveLength(1);
    expect(screen.queryByTestId('wg-settings.profile.scope')).toBeNull();
  });
});

describe('the profile of a task and the role of a session', () => {
  async function task(row: Record<string, unknown>, writer = true) {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => PROFILES);
    const found = taskRow(t, row) as TaskRow;
    putTasks(t.store, [found]);
    mount(
      t,
      [{ path: '/o/:org/t/:task', element: <TaskProfile row={found} writer={writer} /> }],
      `/o/${t.org}/t/${TASK}`,
    );
    return t;
  }

  it('shows every right without a profile and lets a writer choose and clear one', async () => {
    const t = await task({});
    expect(screen.getByTestId('task.profile.name')).toHaveTextContent('Every right (no profile)');
    let fail = true;
    t.client.on(`PUT /v1/tasks/${TASK}/agent-profile`, (body) => {
      if (fail) throw new HubError('peer_outdated', 409);
      return { profile: (body as { profile: string | null }).profile === null ? null : REVIEW };
    });
    fireEvent.click(screen.getByTestId('task.profile.change'));
    fireEvent.click(await screen.findByTestId('task.profile.cancel'));
    fireEvent.click(screen.getByTestId('task.profile.change'));
    fireEvent.change(await screen.findByTestId('task.profile.select'), { target: { value: 'review' } });
    fireEvent.click(screen.getByTestId('task.profile.save'));
    expect(await screen.findByTestId('task.profile.error')).toBeVisible();
    fail = false;
    fireEvent.click(screen.getByTestId('task.profile.save'));
    await waitFor(() => expect(t.client.of(`PUT /v1/tasks/${TASK}/agent-profile`)).toHaveLength(2));
    expect(t.store.getState().tasks.tasks[TASK]!.agent_profile).toEqual(REVIEW);
    fireEvent.click(await screen.findByTestId('task.profile.change'));
    fireEvent.change(await screen.findByTestId('task.profile.select'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('task.profile.save'));
    await waitFor(() => expect(t.client.of(`PUT /v1/tasks/${TASK}/agent-profile`)).toHaveLength(3));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/agent-profile`)[2]!.body).toEqual({ profile: null });
  });

  it('never offers the built-in orchestrator as a choice', async () => {
    const t = await task({});
    const orchestrator = { name: 'orchestrator', operations: [], reads: 'all', scope: 'builtin', updated_at: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => ({
      ...PROFILES,
      profiles: [...PROFILES.profiles, orchestrator],
    }));
    fireEvent.click(screen.getByTestId('task.profile.change'));
    const select = await screen.findByTestId('task.profile.select');
    const offered = Array.from(select.querySelectorAll('option'), (option) => option.value);
    expect(offered).toEqual(['', 'review', 'triage', 'auditor']);
  });

  it('never offers a built-in role only the platform gives: orchestrator and task_orchestrator', async () => {
    // the hub refuses both (`403 forbidden` reason `orchestrator` / `task_orchestrator`, ADR-320, ADR-1012)
    const t = await task({});
    const builtin = (name: string) => ({ name, operations: [], reads: 'all', scope: 'builtin', updated_at: null });
    t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => ({
      ...PROFILES,
      profiles: [builtin('task_orchestrator'), ...PROFILES.profiles, builtin('orchestrator')],
    }));
    fireEvent.click(screen.getByTestId('task.profile.change'));
    const select = await screen.findByTestId('task.profile.select');
    const offered = Array.from(select.querySelectorAll('option'), (option) => option.value);
    expect(offered).toEqual(['', 'review', 'triage', 'auditor']);
  });

  it('names the role of an orchestrator session in the catalog words', async () => {
    for (const [locale, word] of [
      ['en', 'Orchestrator session'],
      ['de', 'Orchestrator-Session'],
    ] as const) {
      cleanup();
      const t = await taskWorld();
      const profile = { name: 'task_orchestrator', operations: ['subagent.request'], reads: 'all' };
      putSession(t.store, sessionRow(t, { session_id: MAIN, effective_profile: profile }) as never, [], 0);
      mount(t, [{ path: '/o/:org/t/:task', element: <RoleBadge session={MAIN} /> }], `/o/${t.org}/t/${TASK}`, locale);
      const badge = screen.getByTestId('session.role');
      expect(badge).toHaveAttribute('data-role', 'task_orchestrator');
      expect(badge).toHaveTextContent(word);
    }
  });

  it('shows no change button on the task of a hosted orchestrator', async () => {
    // the hub serves no `set_profile` for it (`agent_hub.sessions.rows.task_actions`); the client decides nothing
    await task({ agent_profile: { name: 'orchestrator', operations: [], reads: 'all' } });
    expect(screen.getByTestId('task.profile.name')).toHaveTextContent('orchestrator');
    expect(screen.queryByTestId('task.profile.change')).toBeNull();
  });

  it('follows the hub when it serves no `set_profile`, whatever the profile', async () => {
    await task({ agent_profile: REVIEW, actions: ['close', 'rename_agent', 'set_identity', 'set_modes'] });
    expect(screen.getByTestId('task.profile.name')).toHaveTextContent('review');
    expect(screen.queryByTestId('task.profile.change')).toBeNull();
  });

  it('lets a reader only look', async () => {
    await task({ agent_profile: REVIEW }, false);
    expect(screen.getByTestId('task.profile.name')).toHaveTextContent('review');
    expect(screen.queryByTestId('task.profile.change')).toBeNull();
  });

  it('names the profile and reports a failed list', async () => {
    const t = await task({ agent_profile: REVIEW });
    expect(screen.getByTestId('task.profile.name')).toHaveAttribute('data-profile', 'review');
    t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('task.profile.change'));
    expect(await screen.findByTestId('task.profile.error')).toBeVisible();
  });

  it('shows the role of sessions as the hub serves it, and the profile of a task', async () => {
    const t = await taskWorld();
    const triage = { ...REVIEW, name: 'triage' };
    putTasks(t.store, [taskRow(t, { agent_profile: triage }) as TaskRow]);
    // the hub's `effective_profile` (contracts/changes/TASK-SESSION-FACTS.md): the client walks no parents
    putSession(t.store, sessionRow(t, { session_id: MAIN, effective_profile: triage }) as never, [], 0);
    const child = '0190f000-0000-7000-8000-0000000000a2';
    const own = { session_id: child, parent_session_id: MAIN, depth: 1, agent_profile: triage };
    putSession(t.store, sessionRow(t, { ...own, effective_profile: REVIEW }) as never, [], 0);
    const none = '0190f000-0000-7000-8000-0000000000a3';
    putSession(t.store, sessionRow(t, { session_id: none, effective_profile: null }) as never, [], 0);
    mount(
      t,
      [
        {
          path: '/o/:org/t/:task',
          element: (
            <>
              <RoleBadge session={MAIN} />
              <RoleBadge session={child} />
              <RoleBadge session={none} />
              <RoleBadge session="unknown" />
              <RoleBadge profile={REVIEW} />
              <RoleBadge profile={null} />
            </>
          ),
        },
      ],
      `/o/${t.org}/t/${TASK}`,
    );
    const badges = screen.getAllByTestId('session.role');
    expect(badges.map((badge) => [badge.dataset.role, badge.textContent])).toEqual([
      ['triage', 'triage'],
      ['review', 'Review'],
      ['review', 'Review'],
    ]);
  });
});
