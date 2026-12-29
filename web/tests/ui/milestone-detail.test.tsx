// One milestone in jsdom (ADR-1049 section 9, calm pages of ADR-796): the summary with the hub's state, reasons,
// target, responsible person and figures, "What is missing", the three sections closed unless something in them is
// missing, the changes of a contributor (link and unlink, add, tick and remove), "Cancel milestone" apart with its
// confirmation, what a reader without rights and an ended milestone show, and the three full lists.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import type { PrRow } from '../../src/core/milestones/api';
import { heldElsewhere, taskOfText } from '../../src/ui/screens/milestones/MilestoneScreen';
import {
  AT,
  ITEM1,
  ITEM2,
  itemRow,
  LINK1,
  M1,
  PR2,
  showAnswer,
  TASK,
  TASK2,
  taskLink,
} from '../core/milestones/fixtures';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, type TaskWorld } from '../core/tasks/world';
import { boardWorld } from '../core/whiteboards/world';
import { readOn } from './reach';
import {
  config,
  expectNotAvailable,
  HIDDEN_FAILURES,
  milestoneWorld,
  onePath,
  open,
  retryLoadError,
  serve,
  type ShowAnswer,
} from './milestones-kit';

const TASK3 = '0190f000-0000-7000-8000-000000000003';
const LINK2 = '0190f000-0000-7000-8000-0000000000c2';
const LINK3 = '0190f000-0000-7000-8000-0000000000c3';

const title = (t: TaskWorld, task: string, text: string): EventEntry => ({
  org: t.org,
  scopeId: t.wg,
  scopeSeq: 1,
  receivedAt: null,
  event: {},
  status: 'verified',
  code: null,
  header: { id: 'title-1', kind: 'task.meta', task, author: t.me.id, ts: AT },
  body: { title: text },
});

/** The page of M1 with the answer `answer`; by default with the sections of pull requests and the checklist opened
 *  through the address (they are closed until asked for). */
async function page(
  t: TaskWorld,
  answer: ShowAnswer,
  path = `/o/${t.org}/milestones/${M1}?prs=1&items=1`,
  ready = 'milestone.summary',
) {
  serve(t, M1, answer);
  open(t, path);
  await screen.findAllByTestId(ready);
}

const reads = (t: TaskWorld) =>
  t.client.calls.filter((call) => call.method === 'GET' && call.target === `${onePath(t, M1)}?limit=10`).length;

/** Chooses `action` in the action menu of `row`. */
function act_(row: HTMLElement, menu: string, action: string) {
  fireEvent.click(within(row).getByTestId(`${menu}.more`));
  fireEvent.click(within(row).getByTestId(action));
}

describe('the task a pasted text names', () => {
  it('is its ID, or the last ID of its link, in lower case', () => {
    expect(taskOfText(TASK)).toBe(TASK);
    expect(taskOfText(`https://app.example/o/${M1}/t/${TASK2.toUpperCase()}?tab=details`)).toBe(TASK2);
    expect(taskOfText('no task')).toBeNull();
  });
});

describe('a pull request the milestone holds already', () => {
  const link = { wg: 'w1', epoch: 1, tag: 'a'.repeat(43) };
  const row = (pull: { repo: string; number: number } | null, wg = 'w2') =>
    ({ pr: { wg_id: wg, epoch: 1, tag: 'b'.repeat(43) }, link: pull === null ? null : { pull } }) as unknown as PrRow;

  it('is the same repository, without case, and number under another link row', () => {
    const ref = { repo: 'Org/App', number: 8 };
    expect(heldElsewhere([row({ repo: 'org/app', number: 8 })], ref, link)).toBe(true);
    expect(heldElsewhere([row({ repo: 'Org/App', number: 9 })], ref, link)).toBe(false);
    expect(heldElsewhere([row({ repo: 'Org/Lib', number: 8 })], ref, link)).toBe(false);
    // a row this browser cannot open names no pull request
    expect(heldElsewhere([row(null)], ref, link)).toBe(false);
    // the same link row is no duplicate
    const same = { ...row({ repo: 'Org/App', number: 8 }), pr: { wg_id: 'w1', epoch: 1, tag: link.tag } } as PrRow;
    expect(heldElsewhere([same], ref, link)).toBe(false);
  });
});

describe('the page of a milestone', () => {
  it('words the reason due_soon so that it holds for an overdue milestone, in English and German', async () => {
    for (const [locale, state, reason] of [
      ['en', 'Overdue', 'The target is less than three days away or has passed'],
      ['de', 'Überfällig', 'Das Ziel liegt weniger als drei Tage entfernt oder ist überschritten'],
    ] as const) {
      const t = await milestoneWorld();
      const answer = await showAnswer(t, { state: 'overdue', reasons: ['due_soon', 'prs_open'] });
      t.client.on(`GET ${onePath(t, M1)}`, () => answer);
      open(t, `/o/${t.org}/milestones/${M1}`, locale);
      expect(await screen.findByTestId('milestone.state')).toHaveTextContent(state);
      expect(screen.getByTestId('milestone.reasons')).toHaveTextContent(reason);
      cleanup();
    }
  });

  it('shows the summary, what is missing and the sections, open where something is missing', async () => {
    const t = await milestoneWorld();
    putTasks(t.store, [taskRow(t, { task_id: TASK }) as TaskRow, taskRow(t, { task_id: TASK2 }) as TaskRow]);
    putEvents(t.store, t.wg, [title(t, TASK, 'Release notes')]);
    const answer = await showAnswer(t);
    await page(t, { ...answer, tasks: [taskLink(t), taskLink(t, TASK2, LINK2), taskLink(t, TASK3, LINK3)] });
    const main = screen.getByTestId('milestone.screen');
    expect(main).toHaveAttribute('data-state', 'open');
    expect(screen.getByTestId('milestone.title')).toHaveTextContent('Staff login');
    expect(screen.getByTestId('milestone.goal')).toHaveTextContent('Hardware keys only');
    expect(screen.getByTestId('milestone.state')).toHaveTextContent('Open');
    expect(screen.getByTestId('milestone.reasons')).toHaveTextContent('Pull requests are still open');
    expect(screen.getByTestId('milestone.target.text')).toHaveTextContent('End of 12/20/2026 (Europe/Zurich)');
    expect(screen.getByTestId('milestone.responsible')).toHaveTextContent('a person');
    expect(screen.getByTestId('milestone.progress.prs')).toHaveTextContent('1 of 2 pull requests merged');
    expect(screen.getByTestId('milestone.progress.items')).toHaveTextContent('1 of 2 checklist items done');
    expect(screen.getByTestId('milestone.progress.tasks')).toHaveTextContent('Tasks: 1');
    expect(screen.queryByTestId('milestone.hidden')).toBeNull();
    expect(screen.getAllByTestId('milestone.missing.item').map((line) => line.textContent)).toEqual([
      'Pull request Org/App#8 is not merged yet',
      'Checklist item not done: Tell the team',
    ]);
    expect(screen.queryByTestId('milestone.missing.more')).toBeNull();
    // pull requests and checklist opened through the address, tasks closed
    const prs = screen.getAllByTestId('milestone.pr');
    expect(prs.map((row) => [row.dataset.pull, row.dataset.state])).toEqual([
      ['Org/App#8', 'open'],
      ['Org/App#7', 'merged'],
    ]);
    expect(within(prs[0]!).getByTestId('milestone.pr.github')).toHaveAttribute(
      'href',
      'https://github.com/Org/App/pull/8',
    );
    expect(within(prs[1]!).getByTestId('milestone.pr.state')).toHaveTextContent('Merged');
    expect(within(prs[0]!).getByTestId('milestone.pr.task')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(screen.getByTestId('milestone.tasks.section')).toHaveAttribute('data-open', 'false');
    fireEvent.click(screen.getByTestId('milestone.tasks.section.toggle'));
    const tasks = screen.getAllByTestId('milestone.task');
    expect(tasks.map((row) => row.textContent)).toEqual([
      expect.stringContaining('Release notes'),
      expect.stringContaining('Task'),
      expect.stringContaining('Task'),
    ]);
    const items = screen.getAllByTestId('milestone.checklist-item');
    expect(items.map((row) => row.dataset.done)).toEqual(['true', 'false']);
    expect(within(items[0]!).getByTestId('milestone.item.text')).toHaveTextContent('Rotate the keys');
    expect(within(items[0]!).getByTestId('milestone.item.ticked')).toHaveTextContent('Done by a person');
    expect(within(items[1]!).queryByTestId('milestone.item.ticked')).toBeNull();
    // the manager's controls
    expect(screen.getByTestId('milestone.edit')).toBeInTheDocument();
    expect(screen.getByTestId('milestone.cancel')).toBeInTheDocument();
  });

  it('ticks, unlinks and removes, then reads the milestone again; a refusal stays beside its control', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    const ok = () => ({ milestone: answer.milestone });
    t.client.on(`PUT ${onePath(t, M1)}/items/${ITEM2}/done`, ok);
    t.client.on(`POST ${onePath(t, M1)}/prs/${PR2}/end`, ok);
    t.client.on(`POST ${onePath(t, M1)}/tasks/${LINK1}/end`, ok);
    t.client.on(`POST ${onePath(t, M1)}/items/${ITEM1}/end`, () => {
      throw new HubError('conflict', 409, { reason: 'milestone_ended' });
    });
    await page(t, answer);
    const before = reads(t);
    fireEvent.click(within(screen.getAllByTestId('milestone.checklist-item')[1]!).getByTestId('milestone.item.done'));
    await waitFor(() => expect(reads(t)).toBe(before + 1));
    expect(t.client.calls.find((call) => call.method === 'PUT')!.body).toEqual({ done: true });
    act_(screen.getAllByTestId('milestone.pr')[0]!, 'milestone.pr.actions', 'milestone.pr.unlink');
    await waitFor(() => expect(reads(t)).toBe(before + 2));
    fireEvent.click(screen.getByTestId('milestone.tasks.section.toggle'));
    act_(screen.getByTestId('milestone.task'), 'milestone.task.actions', 'milestone.task.unlink');
    await waitFor(() => expect(reads(t)).toBe(before + 3));
    act_(screen.getAllByTestId('milestone.checklist-item')[0]!, 'milestone.item.actions', 'milestone.item.remove');
    const error = await screen.findByTestId('milestone.item.error');
    expect(error).toHaveAttribute('data-code', 'milestone_ended');
    expect(error).toHaveTextContent('The milestone is reached or cancelled');
    expect(reads(t)).toBe(before + 3);
  });

  it('shows refusals of unlinking a pull request or a task', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    const refuse = () => {
      throw new HubError('forbidden', 403);
    };
    t.client.on(`POST ${onePath(t, M1)}/prs/${PR2}/end`, refuse);
    t.client.on(`POST ${onePath(t, M1)}/tasks/${LINK1}/end`, refuse);
    await page(t, answer);
    act_(screen.getAllByTestId('milestone.pr')[0]!, 'milestone.pr.actions', 'milestone.pr.unlink');
    expect(await screen.findByTestId('milestone.pr.error')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(screen.getByTestId('milestone.tasks.section.toggle'));
    act_(screen.getByTestId('milestone.task'), 'milestone.task.actions', 'milestone.task.unlink');
    expect(await screen.findByTestId('milestone.task.error')).toHaveAttribute('data-code', 'forbidden');
  });

  it('adds a pull request by its address: one link row, several to choose from, none, a refused lookup', async () => {
    const t = await boardWorld();
    setConfig(t.store, config(true));
    for (const scope of [t.org, t.wg, t.research])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const answer = await showAnswer(t);
    const ours = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 3 } });
    const theirs = await sealedRow(t, { task: TASK2, ref: { repo: 'Org/Lib', number: 3 }, wg: t.research });
    const single = await sealedRow(t, { task: TASK, ref: { repo: 'Org/One', number: 1 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${ours.tag}`, () => ours);
    t.client.on(`GET /v1/workgroups/${t.research}/pr-links/1/${theirs.tag}`, () => theirs);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${single.tag}`, () => single);
    t.client.on(`POST ${onePath(t, M1)}/prs`, () => ({ milestone: answer.milestone }));
    await page(t, answer);
    const form = screen.getByTestId('milestone.link-pr');
    const input = within(form).getByTestId('milestone.link-pr.input');
    expect(within(form).getByTestId('milestone.link-pr.submit')).toBeDisabled();
    fireEvent.change(input, { target: { value: 'no address' } });
    fireEvent.submit(form);
    expect(await within(form).findByTestId('milestone.link-pr.invalid')).toBeInTheDocument();
    // linked to no task in any workgroup
    fireEvent.change(input, { target: { value: 'Org/None#5' } });
    fireEvent.submit(form);
    const none = await within(form).findByTestId('milestone.link-pr.not-linked');
    expect(none).toHaveTextContent('linked to no task yet');
    // linked once: added at once, the field emptied
    fireEvent.change(input, { target: { value: 'https://github.com/Org/One/pull/1' } });
    fireEvent.submit(form);
    await waitFor(() => expect(input).toHaveValue(''));
    expect(t.client.calls.filter((call) => call.method === 'POST').map((call) => call.body)).toEqual([
      { wg_id: t.wg, epoch: 1, tag: single.tag },
    ]);
    // linked in two workgroups: the person chooses
    fireEvent.change(input, { target: { value: 'Org/Lib#3' } });
    fireEvent.submit(form);
    const choices = await within(form).findAllByTestId('milestone.link-pr.choice');
    // the workgroups in the order the verified log lists the readable ones
    expect(choices.map((choice) => choice.dataset.wg)).toEqual([t.wg, t.research].sort());
    fireEvent.click(choices.find((choice) => choice.dataset.wg === t.research)!);
    await waitFor(() => expect(within(form).queryByTestId('milestone.link-pr.choices')).toBeNull());
    expect(t.client.calls.filter((call) => call.method === 'POST').at(-1)!.body).toEqual({
      wg_id: t.research,
      epoch: 1,
      tag: theirs.tag,
    });
    // a lookup the hub refuses
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${single.tag}`, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.change(input, { target: { value: 'Org/One#1' } });
    fireEvent.submit(form);
    expect(await within(form).findByTestId('milestone.link-pr.error')).toHaveAttribute('data-code', 'unavailable');
    // a refused addition keeps the address
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${single.tag}`, () => single);
    t.client.on(`POST ${onePath(t, M1)}/prs`, () => {
      throw new HubError('quota_exceeded', 413);
    });
    fireEvent.submit(form);
    expect(await within(form).findByTestId('milestone.link-pr.error')).toHaveAttribute('data-code', 'quota_exceeded');
    expect(input).toHaveValue('Org/One#1');
  });

  it('refuses a pull request the milestone holds under another link row, and takes its own link row again', async () => {
    const t = await boardWorld();
    setConfig(t.store, config(true));
    for (const scope of [t.org, t.wg, t.research])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const answer = await showAnswer(t);
    const held = answer.prs[0]!;
    // the same pull request Org/App#8, linked to another task in another workgroup
    const twin = await sealedRow(t, { task: TASK2, ref: { repo: 'Org/App', number: 8 }, wg: t.research });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${held.tag}`, () => held.link);
    t.client.on(`GET /v1/workgroups/${t.research}/pr-links/1/${twin.tag}`, () => twin);
    t.client.on(`POST ${onePath(t, M1)}/prs`, () => ({ pr: held, created: false, milestone: answer.milestone }));
    await page(t, answer);
    const form = screen.getByTestId('milestone.link-pr');
    const input = within(form).getByTestId('milestone.link-pr.input');
    const posts = () => t.client.calls.filter((call) => call.method === 'POST');
    fireEvent.change(input, { target: { value: 'https://github.com/Org/App/pull/8' } });
    fireEvent.submit(form);
    // the twin of another workgroup: refused before anything is sent
    let choices = await within(form).findAllByTestId('milestone.link-pr.choice');
    fireEvent.click(choices.find((choice) => choice.dataset.wg === t.research)!);
    const refusal = await within(form).findByTestId('milestone.link-pr.held');
    expect(refusal).toHaveAttribute('data-code', 'pr_in_milestone');
    expect(refusal).toHaveTextContent('The milestone holds this pull request already, under another link');
    expect(within(form).queryByTestId('milestone.link-pr.choices')).toBeNull();
    expect(posts()).toEqual([]);
    expect(input).toHaveValue('https://github.com/Org/App/pull/8');
    // its own link row again: sent, the hub answers it unchanged (`created` false)
    fireEvent.submit(form);
    choices = await within(form).findAllByTestId('milestone.link-pr.choice');
    expect(within(form).queryByTestId('milestone.link-pr.held')).toBeNull();
    fireEvent.click(choices.find((choice) => choice.dataset.wg === t.wg)!);
    await waitFor(() => expect(input).toHaveValue(''));
    expect(posts().map((call) => call.body)).toEqual([{ wg_id: t.wg, epoch: 1, tag: held.tag }]);
  });

  it('adds no pull request while the ones the milestone holds cannot be read for the comparison', async () => {
    const t = await milestoneWorld();
    const single = await sealedRow(t, { task: TASK, ref: { repo: 'Org/One', number: 1 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${single.tag}`, () => single);
    await page(t, await showAnswer(t));
    t.client.on(`GET ${onePath(t, M1)}/prs`, () => {
      throw new HubError('unavailable', 503);
    });
    const form = screen.getByTestId('milestone.link-pr');
    const input = within(form).getByTestId('milestone.link-pr.input');
    fireEvent.change(input, { target: { value: 'Org/One#1' } });
    fireEvent.submit(form);
    expect(await within(form).findByTestId('milestone.link-pr.error')).toHaveAttribute('data-code', 'unavailable');
    expect(t.client.calls.filter((call) => call.method === 'POST')).toEqual([]);
    expect(input).toHaveValue('Org/One#1');
  });

  it('adds a task by its link and a checklist item by its text', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    let refuse = false;
    t.client.on(`POST ${onePath(t, M1)}/tasks`, () => {
      if (refuse) throw new HubError('not_found', 404);
      return { milestone: answer.milestone };
    });
    t.client.on(`POST ${onePath(t, M1)}/items`, () => {
      if (refuse) throw new HubError('quota_exceeded', 413);
      return { milestone: answer.milestone };
    });
    await page(t, answer);
    fireEvent.click(screen.getByTestId('milestone.tasks.section.toggle'));
    const taskForm = screen.getByTestId('milestone.link-task');
    const taskInput = within(taskForm).getByTestId('milestone.link-task.input');
    fireEvent.change(taskInput, { target: { value: 'nothing' } });
    fireEvent.submit(taskForm);
    expect(within(taskForm).getByTestId('milestone.link-task.invalid')).toBeInTheDocument();
    fireEvent.change(taskInput, { target: { value: `https://app.example/o/${t.org}/t/${TASK2.toUpperCase()}` } });
    fireEvent.submit(taskForm);
    await waitFor(() => expect(taskInput).toHaveValue(''));
    expect(t.client.calls.find((call) => call.target.endsWith('/tasks'))!.body).toEqual({ task_id: TASK2 });
    const itemForm = screen.getByTestId('milestone.add-item');
    const itemInput = within(itemForm).getByTestId('milestone.add-item.input');
    expect(within(itemForm).getByTestId('milestone.add-item.submit')).toBeDisabled();
    fireEvent.change(itemInput, { target: { value: 'x'.repeat(301) } });
    expect(itemInput).toHaveAttribute('aria-invalid', 'true');
    fireEvent.change(itemInput, { target: { value: 'Tell the team' } });
    fireEvent.submit(itemForm);
    await waitFor(() => expect(itemInput).toHaveValue(''));
    expect(t.client.calls.find((call) => call.target.endsWith('/items'))!.body).toMatchObject({
      id: expect.any(String),
    });
    refuse = true;
    fireEvent.change(taskInput, { target: { value: TASK3 } });
    fireEvent.submit(taskForm);
    expect(await within(taskForm).findByTestId('milestone.link-task.error')).toHaveAttribute('data-code', 'not_found');
    expect(taskInput).toHaveValue(TASK3);
    fireEvent.change(itemInput, { target: { value: 'Another' } });
    fireEvent.submit(itemForm);
    expect(await within(itemForm).findByTestId('milestone.add-item.error')).toHaveAttribute(
      'data-code',
      'quota_exceeded',
    );
    expect(itemInput).toHaveValue('Another');
  });

  it('cancels after its confirmation, and shows a refusal in the dialog', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    let refuse = true;
    t.client.on(`POST ${onePath(t, M1)}/cancel`, () => {
      if (refuse) throw new HubError('forbidden', 403);
      return { milestone: { ...answer.milestone, state: 'cancelled' } };
    });
    await page(t, answer);
    fireEvent.click(screen.getByTestId('milestone.cancel.open'));
    fireEvent.click(screen.getByTestId('milestone.cancel.dialog.cancel'));
    expect(screen.queryByTestId('milestone.cancel.dialog')).toBeNull();
    fireEvent.click(screen.getByTestId('milestone.cancel.open'));
    fireEvent.click(screen.getByTestId('milestone.cancel.dialog.confirm'));
    expect(await screen.findByTestId('milestone.cancel.error')).toHaveAttribute('data-code', 'forbidden');
    refuse = false;
    const before = reads(t);
    fireEvent.click(screen.getByTestId('milestone.cancel.dialog.confirm'));
    await waitFor(() => expect(reads(t)).toBe(before + 1));
    expect(screen.queryByTestId('milestone.cancel.dialog')).toBeNull();
  });

  it('opens the form from "Edit"', async () => {
    const t = await milestoneWorld();
    await page(t, await showAnswer(t));
    fireEvent.click(screen.getByTestId('milestone.edit'));
    expect(await screen.findByTestId('milestone.edit.form')).toBeInTheDocument();
  });
});

describe('what a milestone shows besides', () => {
  it('shows an ended one without changes, the hidden rows, a time and what cannot be opened', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t, {
      state: 'reached',
      reasons: [],
      reached_at: AT,
      target: { day: '2026-12-20', time: '14:30:00', zone: 'UTC' },
      due_at: '2026-12-20T14:30:00.000Z',
    });
    const missing = { ...answer.prs[0]!, state: 'missing', link: null };
    const legacy = { ...answer.prs[1]!, link: { ...answer.prs[1]!.link, sealed: null } };
    await page(t, { ...answer, prs: [missing, legacy], hidden: { prs: 2, tasks: 1 }, profiles: {} });
    expect(screen.getByTestId('milestone.title')).toHaveTextContent('Milestone');
    expect(screen.queryByTestId('milestone.goal')).toBeNull();
    expect(screen.queryByTestId('milestone.reasons')).toBeNull();
    expect(screen.getByTestId('milestone.target.text')).toHaveTextContent('12/20/2026, 14:30 (UTC)');
    expect(screen.getByTestId('milestone.hidden')).toHaveTextContent('2 pull requests and 1 tasks');
    expect(screen.queryByTestId('milestone.missing')).toBeNull();
    expect(screen.queryByTestId('milestone.cancel')).toBeNull();
    expect(screen.queryByTestId('milestone.link-pr')).toBeNull();
    // the manager may still correct title and goal
    expect(screen.getByTestId('milestone.edit')).toBeInTheDocument();
    const prs = screen.getAllByTestId('milestone.pr');
    expect(prs.map((row) => row.dataset.pull)).toEqual(['', '']);
    expect(within(prs[0]!).getByTestId('milestone.pr.unavailable')).toHaveTextContent('no longer linked to a task');
    expect(within(prs[1]!).getByTestId('milestone.pr.unavailable')).toHaveTextContent('details unavailable');
    expect(within(prs[0]!).queryByTestId('milestone.pr.actions')).toBeNull();
    expect(screen.getAllByTestId('milestone.item.done').every((box) => (box as HTMLInputElement).disabled)).toBe(true);
  });

  it.each([
    // [target, due time, en, de]: the target in its own zone through Intl, never the stored ISO text
    [
      { day: '2026-12-20', time: null, zone: 'Europe/Zurich' },
      '2026-12-20T23:00:00.000Z',
      'End of 12/20/2026 (Europe/Zurich)',
      'Ende des 20.12.2026 (Europe/Zurich)',
    ],
    // east of UTC: the day of the target zone, not the day of the reader's zone (UTC here)
    [
      { day: '2026-12-21', time: null, zone: 'Pacific/Kiritimati' },
      '2026-12-21T10:00:00.000Z',
      'End of 12/21/2026 (Pacific/Kiritimati)',
      'Ende des 21.12.2026 (Pacific/Kiritimati)',
    ],
    [
      { day: '2026-12-20', time: '09:05:00', zone: 'Asia/Tokyo' },
      '2026-12-20T00:05:00.000Z',
      '12/20/2026, 09:05 (Asia/Tokyo)',
      '20.12.2026, 09:05 (Asia/Tokyo)',
    ],
  ] as const)('formats the target %j in its zone, in English and German', async (target, due, en, de) => {
    for (const [locale, text] of [
      ['en', en],
      ['de', de],
    ] as const) {
      const t = await milestoneWorld();
      const answer = await showAnswer(t, { target, due_at: due });
      t.client.on(`GET ${onePath(t, M1)}`, () => answer);
      open(t, `/o/${t.org}/milestones/${M1}`, locale);
      expect(await screen.findByTestId('milestone.target.text')).toHaveTextContent(text);
      cleanup();
    }
  });

  it('names ten of what is missing with the ways to the lists of only these, and the unreadable texts', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    const ids = Array.from(
      { length: 11 },
      (_, index) => `0190f000-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`,
    );
    // a pull request the answer does not list is named by nothing
    const missing = { prs: [PR2, '0190f000-0000-7000-8000-0000000000f9'], items: ids };
    const legacy = { ...answer.prs[0]!, link: { ...answer.prs[0]!.link, sealed: null } };
    await page(t, {
      ...answer,
      missing,
      missing_items: ids.slice(0, 10).map((id, index) => itemRow(t, id, index + 1, false)),
      prs: [legacy],
      items: ids.slice(0, 10).map((id, index) => itemRow(t, id, index + 1, false)),
      item_texts: {},
      totals: { prs: 12, tasks: 1, items: 14, missing_prs: 2, missing_items: 11 },
    });
    const lines = screen.getAllByTestId('milestone.missing.item');
    expect(lines).toHaveLength(10);
    expect(lines[0]).toHaveTextContent('Pull request Pull request (details unavailable) is not merged yet');
    expect(lines[1]).toHaveTextContent('Checklist item not done: Checklist item (text not readable here)');
    // each way with the hub's number of the missing ones, to the list of only these
    const lists = `/o/${t.org}/milestones/${M1}`;
    expect(screen.getByTestId('milestone.missing.prs')).toHaveTextContent('Show all 2 missing pull requests');
    expect(screen.getByTestId('milestone.missing.prs')).toHaveAttribute('href', `${lists}/prs?missing=1`);
    expect(screen.getByTestId('milestone.missing.items')).toHaveTextContent('Show all 11 open checklist items');
    expect(screen.getByTestId('milestone.missing.items')).toHaveAttribute('href', `${lists}/items?missing=1`);
    // the sections name the hub's number of all of them, not of the ten it sent
    expect(screen.getByTestId('milestone.items.show-all')).toHaveAttribute('data-total', '14');
    expect(screen.getByTestId('milestone.items.show-all')).toHaveAttribute('href', `${lists}/items`);
    expect(screen.getByTestId('milestone.prs.show-all')).toHaveAttribute('data-total', '12');
  });

  it('keeps the three sections closed by default, so what is missing stands once on the page', async () => {
    const t = await milestoneWorld();
    await page(t, await showAnswer(t), `/o/${t.org}/milestones/${M1}`);
    expect(screen.getAllByTestId('milestone.missing.item')).toHaveLength(2);
    for (const id of ['prs', 'tasks', 'items'])
      expect(screen.getByTestId(`milestone.${id}.section`)).toHaveAttribute('data-open', 'false');
    expect(screen.queryByTestId('milestone.pr')).toBeNull();
    expect(screen.queryByTestId('milestone.checklist-item')).toBeNull();
  });

  it('shows nothing of "What is missing" while the hub names nothing missing', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    await page(t, { ...answer, missing: { prs: [], items: [] }, missing_items: [] }, `/o/${t.org}/milestones/${M1}`);
    expect(screen.queryByTestId('milestone.missing')).toBeNull();
    expect(screen.getByTestId('milestone.prs.section')).toHaveAttribute('data-open', 'false');
    expect(screen.getByTestId('milestone.items.section')).toHaveAttribute('data-open', 'false');
  });

  it('shows a reader without rights no control', async () => {
    const t = await boardWorld({ member: true });
    setConfig(t.store, config(true));
    for (const scope of [t.org, t.wg, t.research])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const answer = await showAnswer(t, { wg_id: t.research, responsible_id: t.ada.id });
    await page(t, { ...answer, profiles: {}, item_texts: {} });
    expect(screen.queryByTestId('milestone.edit')).toBeNull();
    expect(screen.queryByTestId('milestone.cancel')).toBeNull();
    expect(screen.queryByTestId('milestone.link-pr')).toBeNull();
    expect(screen.queryByTestId('milestone.pr.actions')).toBeNull();
  });

  it.each(HIDDEN_FAILURES)('shows the neutral "not available" page for %s', async (code, status) => {
    const t = await milestoneWorld();
    t.client.on(`GET ${onePath(t, M1)}`, () => {
      throw new HubError(code, status);
    });
    open(t, `/o/${t.org}/milestones/${M1}`);
    await expectNotAvailable('milestone.error');
    expect(screen.queryByTestId('milestone.screen')).toBeNull();
  });

  it('shows the loading line, then a failed read as the shared load error with its retry', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    let fail = true;
    t.client.on(`GET ${onePath(t, M1)}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return answer;
    });
    open(t, `/o/${t.org}/milestones/${M1}`);
    expect(screen.getByTestId('milestone.loading')).toBeInTheDocument();
    expect(screen.getByTestId('milestone.back')).toHaveAttribute('href', `/o/${t.org}/milestones`);
    await screen.findByTestId('milestone.error');
    fail = false;
    await retryLoadError('milestone.error', 'unavailable');
    expect(await screen.findByTestId('milestone.summary')).toBeInTheDocument();
  });

  it('reads again after a reconnect of the live channel', async () => {
    const t = await milestoneWorld();
    await page(t, await showAnswer(t));
    const before = reads(t);
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(reads(t)).toBe(before + 1));
  });
});

describe('the full lists of a milestone', () => {
  it('lists the pull requests with their search and the form', async () => {
    const t = await milestoneWorld();
    await page(t, await showAnswer(t), `/o/${t.org}/milestones/${M1}/prs`, 'milestone.pr');
    expect(screen.getAllByTestId('milestone.pr')).toHaveLength(2);
    expect(screen.getByTestId('milestone.prs.page.title')).toHaveTextContent('Pull requests');
    expect(screen.getByTestId('milestone.prs.page.back')).toHaveTextContent('Staff login');
    expect(screen.getByTestId('milestone.prs.page.state')).toHaveTextContent('Open');
    expect(screen.getByTestId('milestone.link-pr')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: '#7' } });
    expect(screen.getAllByTestId('milestone.pr').map((row) => row.dataset.pull)).toEqual(['Org/App#7']);
  });

  it('lists the tasks with the form to add one', async () => {
    const t = await milestoneWorld();
    await page(t, await showAnswer(t), `/o/${t.org}/milestones/${M1}/tasks`, 'milestone.task');
    expect(screen.getAllByTestId('milestone.task')).toHaveLength(1);
    expect(screen.getByTestId('milestone.link-task')).toBeInTheDocument();
  });

  it('finds a task by its title and orders the tasks by the time they were added and by title', async () => {
    const t = await milestoneWorld();
    putTasks(t.store, [taskRow(t, { task_id: TASK }) as TaskRow, taskRow(t, { task_id: TASK2 }) as TaskRow]);
    const second = title(t, TASK2, 'Alpha');
    putEvents(t.store, t.wg, [
      title(t, TASK, 'Beta'),
      { ...second, scopeSeq: 2, header: { ...second.header!, id: 'title-2' } },
    ]);
    const tasks = [taskLink(t), { ...taskLink(t), id: LINK2, task_id: TASK2 }];
    await page(t, { ...(await showAnswer(t)), tasks }, `/o/${t.org}/milestones/${M1}/tasks`, 'milestone.task');
    const shown = () => screen.getAllByTestId('milestone.task').map((row) => row.dataset.task);
    expect(shown()).toEqual([TASK, TASK2]);
    expect(screen.getByTestId('milestone.tasks.page.sort')).toBeInTheDocument();
    for (const sort of ['reverse', 'name']) {
      cleanup();
      open(t, `/o/${t.org}/milestones/${M1}/tasks?sort=${sort}`);
      await waitFor(() => expect(shown()).toEqual([TASK2, TASK]));
    }
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'beta' } });
    await waitFor(() => expect(shown()).toEqual([TASK]));
  });

  it('lists the checklist with its search and the form to add an item', async () => {
    const t = await milestoneWorld();
    await page(t, await showAnswer(t), `/o/${t.org}/milestones/${M1}/items`, 'milestone.checklist-item');
    expect(screen.getAllByTestId('milestone.checklist-item')).toHaveLength(2);
    expect(screen.getByTestId('milestone.add-item')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'team' } });
    expect(screen.getAllByTestId('milestone.checklist-item').map((row) => row.dataset.item)).toEqual([ITEM2]);
    expect(screen.getByTestId('milestone.items.page.sort')).toBeInTheDocument();
  });

  it('finds no item by a text this browser cannot open', async () => {
    const t = await milestoneWorld();
    await page(
      t,
      { ...(await showAnswer(t)), item_texts: {} },
      `/o/${t.org}/milestones/${M1}/items`,
      'milestone.checklist-item',
    );
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'team' } });
    expect(screen.queryAllByTestId('milestone.checklist-item')).toEqual([]);
  });

  it('says when a list is empty and while it is read', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    serve(t, M1, { ...answer, prs: [], tasks: [], items: [] });
    open(t, `/o/${t.org}/milestones/${M1}/tasks`);
    expect(screen.getByTestId('milestone.tasks.page.loading')).toBeInTheDocument();
    expect(await screen.findByTestId('milestone.tasks.page.empty')).toHaveTextContent('No task yet.');
  });

  it.each(HIDDEN_FAILURES)('shows the neutral "not available" page for %s', async (code, status) => {
    const t = await milestoneWorld();
    t.client.on(`GET ${onePath(t, M1)}`, () => {
      throw new HubError(code, status);
    });
    open(t, `/o/${t.org}/milestones/${M1}/items`);
    await expectNotAvailable('milestone.items.page.error');
  });

  it('shows a failed read as the shared load error and reads again on request', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    let fail = true;
    t.client.on(`GET ${onePath(t, M1)}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return answer;
    });
    t.client.on(`GET ${onePath(t, M1)}/prs`, () => ({ prs: answer.prs, next_cursor: null, total: 2 }));
    open(t, `/o/${t.org}/milestones/${M1}/prs`);
    await screen.findByTestId('milestone.prs.page.error');
    fail = false;
    await retryLoadError('milestone.prs.page.error', 'unavailable');
    expect(await screen.findAllByTestId('milestone.pr')).toHaveLength(2);
  });

  it('shows a failed first page of the list as the shared load error too', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    serve(t, M1, answer);
    let fail = true;
    t.client.on(`GET ${onePath(t, M1)}/tasks`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { tasks: answer.tasks, next_cursor: null, total: 1 };
    });
    open(t, `/o/${t.org}/milestones/${M1}/tasks`);
    await screen.findByTestId('milestone.tasks.page.error');
    fail = false;
    await retryLoadError('milestone.tasks.page.error', 'unavailable');
    expect(await screen.findAllByTestId('milestone.task')).toHaveLength(1);
  });

  it('shows a pull request and a task once that moved between two pages of the hub', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    const tasks = [taskLink(t), { ...taskLink(t), id: LINK2, task_id: TASK2 }];
    serve(t, M1, answer);
    for (const [part, rows, row] of [
      ['prs', answer.prs, 'milestone.pr'],
      ['tasks', tasks, 'milestone.task'],
    ] as const) {
      t.client.on(`GET ${onePath(t, M1)}/${part}`, (_body, target) =>
        target.includes('cursor=c1')
          ? { [part]: rows, next_cursor: null, total: 2 }
          : { [part]: rows.slice(0, 1), next_cursor: 'c1', total: 2 },
      );
      open(t, `/o/${t.org}/milestones/${M1}/${part}`);
      expect(await screen.findAllByTestId(row)).toHaveLength(1);
      readOn(`milestone.${part}.page.rows`);
      await waitFor(() => expect(screen.getAllByTestId(row)).toHaveLength(2));
      cleanup();
    }
  });

  it('reads on by itself page after page, and keeps the rows above a further page that failed', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    serve(t, M1, answer);
    t.client.on(`GET ${onePath(t, M1)}/items`, (_body, target) => {
      if (target.includes('cursor=c2')) throw new HubError('unavailable', 503);
      const second = target.includes('cursor=c1');
      const items = [answer.items[second ? 1 : 0]];
      return { items, next_cursor: second ? 'c2' : 'c1', total: 3, item_texts: answer.item_texts };
    });
    open(t, `/o/${t.org}/milestones/${M1}/items`);
    expect(await screen.findAllByTestId('milestone.checklist-item')).toHaveLength(1);
    readOn('milestone.items.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('milestone.checklist-item')).toHaveLength(2));
    readOn('milestone.items.page.rows');
    expect(await screen.findByTestId('milestone.items.page.more-error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('milestone.checklist-item')).toHaveLength(2);
    const asked = t.client.calls.filter((call) => call.target.startsWith(`${onePath(t, M1)}/items`));
    expect(asked.slice(0, 2).map((call) => call.target)).toEqual([
      `${onePath(t, M1)}/items?limit=50`,
      `${onePath(t, M1)}/items?limit=50&cursor=c1`,
    ]);
  });

  it.each([
    ['prs', 'milestone.pr', 'No pull request is missing.', '/prs?limit=50'],
    ['items', 'milestone.checklist-item', 'No checklist item is open.', '?limit=50'],
  ] as const)('lists only the missing ones of %s', async (part, row, none, read) => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    await page(t, answer, `/o/${t.org}/milestones/${M1}/${part}?missing=1`, row);
    expect(screen.getAllByTestId(row)).toHaveLength(1);
    expect(t.client.calls.map((call) => call.target)).toContain(`${onePath(t, M1)}${read}`);
    cleanup();
    const u = await milestoneWorld();
    serve(u, M1, { ...(await showAnswer(u)), prs: [], items: [], missing_items: [] });
    open(u, `/o/${u.org}/milestones/${M1}/${part}?missing=1`);
    expect(await screen.findByTestId(`milestone.${part}.page.empty`)).toHaveTextContent(none);
  });

  it('keeps the rows of the full list of an ended milestone without forms', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t, { state: 'cancelled', reasons: [], cancelled_at: AT, cancelled_by: t.me.id });
    await page(t, answer, `/o/${t.org}/milestones/${M1}/prs`, 'milestone.pr');
    expect(screen.getAllByTestId('milestone.pr')).toHaveLength(2);
    expect(screen.queryByTestId('milestone.link-pr')).toBeNull();
  });
});
