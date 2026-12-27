// The form of a milestone in jsdom (ADR-1049 section 9): creating one of the organization or of a workgroup with its
// sealed title and goal, the checks of the form, a refusal of the hub; editing only what changed, only title and goal
// of an ended one, and nothing for a person who does not manage it.
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { openProfile, textScope } from '../../src/core/milestones/sealed';
import { changesOf, type Values } from '../../src/ui/screens/milestones/MilestoneForm';
import { AT, M1, milestoneRow, showAnswer } from '../core/milestones/fixtures';
import type { TaskWorld } from '../core/tasks/world';
import { choose } from './lists/choose';
import {
  expectNotAvailable,
  HIDDEN_FAILURES,
  listPath,
  milestoneWorld,
  onePath,
  open,
  retryLoadError,
} from './milestones-kit';
import { explained } from './explained';

const field = (name: string, form = 'milestone.new.form') => screen.getByTestId(`${form}.${name}`);
const fill = (name: string, value: string, form?: string) => fireEvent.change(field(name, form), { target: { value } });
const posts = (t: TaskWorld, method = 'POST') => t.client.calls.filter((call) => call.method === method);

describe('a new milestone', () => {
  it('creates one of the organization with its sealed profile and opens its page', async () => {
    const t = await milestoneWorld();
    t.client.on(`POST ${listPath(t)}`, (body) => ({ milestone: milestoneRow(t, { id: (body as { id: string }).id }) }));
    const { router } = open(t, `/o/${t.org}/milestones/new`);
    expect(await screen.findByTestId('milestone.new.form')).toBeInTheDocument();
    expect(field('submit')).toBeDisabled();
    // the scopes: the organization first, then the writable workgroups; the person is preset as responsible
    expect([...(field('scope') as HTMLSelectElement).options].map((option) => option.value)).toEqual(['', t.wg]);
    expect(field('responsible')).toHaveValue(t.me.id);
    expect(field('time')).toHaveAccessibleName('Time (optional)');
    expect(explained('milestone.form.time.info')).toBe('Without a time, the end of the day counts.');
    fill('title', 'Staff login');
    fill('goal', 'Hardware keys only');
    fill('day', '2026-12-20');
    // the zones are more than ten: searched by name
    choose(field('zone'), 'UTC');
    expect(field('submit')).toBeEnabled();
    fireEvent.click(field('submit'));
    await waitFor(() =>
      expect(router.state.location.pathname).toMatch(new RegExp(`^/o/${t.org}/milestones/[0-9a-f-]{36}$`)),
    );
    const body = posts(t)[0]!.body as Record<string, unknown>;
    expect(router.state.location.pathname).toBe(`/o/${t.org}/milestones/${body.id as string}`);
    expect(body).not.toHaveProperty('wg_id');
    expect(body.target).toEqual({ day: '2026-12-20', zone: 'UTC' });
    expect(await openProfile(t.store, t.org, textScope(t.org, null), body.id as string, body.event)).toEqual({
      title: 'Staff login',
      goal: 'Hardware keys only',
    });
  });

  it('creates one of a workgroup with a time', async () => {
    const t = await milestoneWorld();
    t.client.on(`POST ${listPath(t)}`, () => ({ milestone: milestoneRow(t) }));
    open(t, `/o/${t.org}/milestones/new`);
    await screen.findByTestId('milestone.new.form');
    fill('scope', t.wg);
    fill('title', 'Release');
    fill('goal', 'Out');
    fill('day', '2026-12-20');
    fill('time', '14:30');
    fireEvent.click(field('submit'));
    await waitFor(() => expect(posts(t)).toHaveLength(1));
    const body = posts(t)[0]!.body as Record<string, unknown>;
    expect(body.wg_id).toBe(t.wg);
    expect((body.target as Record<string, unknown>).time).toBe('14:30');
  });

  it('checks the form of the fields and shows a refusal of the hub in words', async () => {
    const t = await milestoneWorld();
    t.client.on(`POST ${listPath(t)}`, () => {
      throw new HubError('request_invalid', 400);
    });
    open(t, `/o/${t.org}/milestones/new`);
    await screen.findByTestId('milestone.new.form');
    // a title longer than one line may be (a line field drops line breaks itself)
    fill('title', 'x'.repeat(121));
    expect(field('title')).toHaveAttribute('aria-invalid', 'true');
    fill('title', 'Staff login');
    fill('goal', 'x'.repeat(501));
    expect(field('goal')).toHaveAttribute('aria-invalid', 'true');
    fill('goal', 'Hardware keys only');
    // without a day the form is not complete (the browser's date field takes no day that does not exist)
    expect(field('day')).toHaveAttribute('aria-invalid', 'false');
    expect(field('submit')).toBeDisabled();
    fill('day', '2026-12-20');
    fill('time', '09:15');
    expect(field('time')).toHaveAttribute('aria-invalid', 'false');
    expect(field('submit')).toBeEnabled();
    fill('time', '');
    fill('responsible', '');
    expect(field('submit')).toBeDisabled();
    fill('responsible', t.me.id);
    fireEvent.click(field('submit'));
    const error = await screen.findByTestId('milestone.new.form.error');
    expect(error).toHaveAttribute('data-code', 'request_invalid');
    expect(error).toHaveTextContent('The platform refused the input');
    expect(field('submit')).toBeEnabled();
  });

  it('waits for the person and the log', async () => {
    const t = await milestoneWorld();
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    open(t, `/o/${t.org}/milestones/new`);
    expect(await screen.findByTestId('milestone.new.loading')).toBeInTheDocument();
  });
});

describe('editing a milestone', () => {
  async function edit(t: TaskWorld, answer: unknown) {
    t.client.on(`GET ${onePath(t, M1)}`, () => answer);
    t.client.on(`PUT ${onePath(t, M1)}`, () => ({ milestone: milestoneRow(t) }));
    const mounted = open(t, `/o/${t.org}/milestones/${M1}/edit`);
    await screen.findByTestId('milestone.edit.form');
    return mounted;
  }

  it('presets the form and sends only what changed, then opens the page', async () => {
    const t = await milestoneWorld();
    const { router } = await edit(t, await showAnswer(t));
    const form = 'milestone.edit.form';
    expect(field('title', form)).toHaveValue('Staff login');
    expect(field('day', form)).toHaveValue('2026-12-20');
    expect(field('zone', form)).toHaveValue('Europe/Zurich');
    expect(screen.queryByTestId(`${form}.scope`)).toBeNull();
    fill('title', 'Staff login on prd', form);
    fireEvent.click(field('submit', form));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/milestones/${M1}`));
    const body = posts(t, 'PUT')[0]!.body as Record<string, unknown>;
    expect(Object.keys(body)).toEqual(['event']);
    expect(await openProfile(t.store, t.org, textScope(t.org, null), M1, body.event)).toEqual({
      title: 'Staff login on prd',
      goal: 'Hardware keys only',
    });
  });

  it('sends nothing when nothing changed', async () => {
    const t = await milestoneWorld();
    const { router } = await edit(t, await showAnswer(t));
    fireEvent.click(field('submit', 'milestone.edit.form'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/milestones/${M1}`));
    expect(posts(t, 'PUT')).toEqual([]);
  });

  it('lets an ended milestone take only a corrected title and goal', async () => {
    const t = await milestoneWorld();
    await edit(t, await showAnswer(t, { state: 'reached', reasons: [], reached_at: AT }));
    expect(screen.getByTestId('milestone.edit.ended')).toBeInTheDocument();
    expect(field('responsible', 'milestone.edit.form')).toBeDisabled();
    expect(field('day', 'milestone.edit.form').closest('fieldset')).toBeDisabled();
  });

  it('starts with empty title and goal where this browser cannot open them', async () => {
    const t = await milestoneWorld();
    await edit(t, { ...(await showAnswer(t)), profiles: {} });
    expect(field('title', 'milestone.edit.form')).toHaveValue('');
    expect(field('goal', 'milestone.edit.form')).toHaveValue('');
    expect(field('submit', 'milestone.edit.form')).toBeDisabled();
  });

  it.each(HIDDEN_FAILURES)('shows the neutral "not available" page for %s', async (code, status) => {
    const t = await milestoneWorld();
    t.client.on(`GET ${onePath(t, M1)}`, () => {
      throw new HubError(code, status);
    });
    open(t, `/o/${t.org}/milestones/${M1}/edit`);
    await expectNotAvailable('milestone.edit.error');
  });

  it('refuses a person who does not manage it, and shows a failed read as the shared load error', async () => {
    const t = await milestoneWorld({ member: true });
    const answer = await showAnswer(t, { responsible_id: t.ada.id });
    let fail = true;
    t.client.on(`GET ${onePath(t, M1)}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return answer;
    });
    open(t, `/o/${t.org}/milestones/${M1}/edit`);
    expect(screen.getByTestId('milestone.edit.loading')).toBeInTheDocument();
    await screen.findByTestId('milestone.edit.error');
    fail = false;
    await retryLoadError('milestone.edit.error', 'unavailable');
    expect(await screen.findByTestId('milestone.edit.forbidden')).toBeInTheDocument();
    expect(screen.getByTestId('milestone.edit.back')).toHaveTextContent('Staff login');
  });

  it('shows a refusal of the change and keeps the form', async () => {
    const t = await milestoneWorld();
    await edit(t, await showAnswer(t));
    t.client.on(`PUT ${onePath(t, M1)}`, () => {
      throw new HubError('conflict', 409, { reason: 'milestone_ended' });
    });
    fill('day', '2026-12-21', 'milestone.edit.form');
    fireEvent.click(field('submit', 'milestone.edit.form'));
    expect(await screen.findByTestId('milestone.edit.form.error')).toHaveAttribute('data-code', 'milestone_ended');
  });
});

describe('what an edit sends', () => {
  const values = (overrides: Partial<Values> = {}): Values => ({
    title: 'T',
    goal: 'G',
    scope: '',
    day: '2026-12-20',
    time: '',
    zone: 'UTC',
    responsible: 'r',
    ...overrides,
  });
  const milestone = {
    ...milestoneRow({ org: 'o', me: { id: 'r' } as never }),
    target: { day: '2026-12-20', time: null, zone: 'UTC' },
  } as never;
  const profile = { title: 'T', goal: 'G' };

  it('names the target, the responsible person and the profile where they changed', () => {
    expect(changesOf(milestone, profile, values(), false)).toEqual({});
    expect(changesOf(milestone, profile, values({ time: '09:00' }), false)).toEqual({
      target: { day: '2026-12-20', time: '09:00', zone: 'UTC' },
    });
    expect(changesOf(milestone, profile, values({ day: '2026-12-21' }), false)).toHaveProperty('target');
    expect(changesOf(milestone, profile, values({ zone: 'Europe/Zurich' }), false)).toHaveProperty('target');
    expect(changesOf(milestone, profile, values({ responsible: 'x' }), false)).toEqual({ responsibleId: 'x' });
    expect(changesOf(milestone, profile, values({ goal: 'G2' }), false)).toEqual({
      profile: { title: 'T', goal: 'G2' },
    });
    // a profile this browser could not open is written anew
    expect(changesOf(milestone, null, values(), false)).toEqual({ profile: { title: 'T', goal: 'G' } });
    // an ended milestone: only title and goal
    expect(changesOf(milestone, profile, values({ day: '2027-01-01', responsible: 'x', title: 'U' }), true)).toEqual({
      profile: { title: 'U', goal: 'G' },
    });
  });
});
