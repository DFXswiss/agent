// The data of work management for the end-to-end tests of its web parts (ADR-906; WM-06), created through the hub's
// routes as the signed-in admin of the page (`PageUser`): a topic with its sealed key prefix and started keys, an own
// issue type with its sealed name, a workflow with an own status, its sealed names and a condition, and captured tasks
// with a type, a parent, a status, an urgency and a person - the fields route of the hub (WM-02, WM-03).
import { bodyJson } from '../../src/core/encoding/json';
import { uuid7 } from '../../src/core/encoding/ids';
import { formatTime } from '../../src/core/encoding/time';
import { newHeader, sealEvent } from '../../src/core/crypto/event';
import { epochKey, ORG, WG } from '../../src/core/log/state';
import { addDays } from '../../src/core/work/days';
import type { PageUser } from './user.ts';

/** A sealed event of the organization's scope (`ref` the object) or of a task in a workgroup. */
async function seal(
  user: PageUser,
  org: string,
  target: { readonly ref: string } | { readonly wg: string; readonly task: string },
  kind: string,
  body: unknown,
): Promise<unknown> {
  const log = await user.log(org);
  const keys = await user.keys(org, log);
  const inWg = 'wg' in target;
  const scope = inWg ? WG : ORG;
  const scopeId = inWg ? target.wg : org;
  const epoch = log.state.epoch(scope, scopeId);
  const header = newHeader({
    id: uuid7(),
    org,
    scope,
    scope_id: scopeId,
    epoch,
    author: user.userId,
    kind,
    ts: formatTime(Date.now()),
    lh: log.head.seq,
    ...(inWg ? { wg: target.wg, task: target.task } : { ref: target.ref }),
  });
  return sealEvent(keys.get(epochKey(scope, scopeId, epoch))!, header, bodyJson(body), user.identity.sig.privateKey);
}

/** Writes a sealed event of the organization (`topic.profile`, `topic.key`, `type.profile`, `workflow.profile`). */
export async function writeOrgEvent(user: PageUser, org: string, kind: string, ref: string, body: unknown) {
  const event = await seal(user, org, { ref }, kind, body);
  await user.request('POST', '/v1/events', { events: [{ event }] });
}

/** Captures a task with its sealed title and description (no agent starts) and the hub fields of the capture. */
export async function captureTask(
  user: PageUser,
  org: string,
  wg: string,
  meta: { readonly title: string; readonly description?: string },
  fields: Record<string, unknown> = {},
): Promise<string> {
  const task = uuid7();
  const event = await seal(user, org, { wg, task }, 'task.meta', meta);
  await user.request('POST', '/v1/tasks', { task_id: task, wg_id: wg, events: [event], ...fields });
  return task;
}

/** Changes the hub fields of a task (`PUT /v1/tasks/{task}/fields`). */
export function putFields(user: PageUser, task: string, fields: Record<string, unknown>): Promise<unknown> {
  return user.request('PUT', `/v1/tasks/${task}/fields`, fields);
}

/**
 * The bug's description: the story's key (a link), a key of the topic that names no task (a link that says so) and the
 * story's key inside an address (no link).
 */
export const BUG_DESCRIPTION = (prefix: string): string =>
  `Started after ${prefix}-2 was deployed; see the review. Not ${prefix}-999. Log: https://logs.example/?id=${prefix}-2`;

/** What `seedWork` created. */
export interface WorkSeed {
  readonly org: string;
  readonly wg: string;
  readonly topic: string;
  readonly prefix: string;
  readonly epic: string;
  readonly story: string;
  readonly done: string;
  readonly open: string;
  readonly bug: string;
  readonly research: string;
  readonly plain: string;
  /** The own status "In review" of the topic's workflow. */
  readonly review: string;
  /** The topic's workflow "Review flow" and its default status of "completed" ("Done"; WM-08). */
  readonly workflow: string;
  readonly doneStatus: string;
}

/**
 * The data set of the web parts: the topic "Payments" with the key prefix PAY and its keys started, an own type
 * "Research spike" (icon research, purple), the workflow "Review flow" with the own status "In review" and a move into
 * "completed" that needs a person, and seven tasks - an epic with a story and two sub-tasks (one completed), a bug
 * whose description names the story's key, a task of the own type and a task without a topic.
 */
export async function seedWork(user: PageUser, org: string): Promise<WorkSeed> {
  const log = await user.log(org);
  const wg = log.state.defaultWg;
  const topic = uuid7();
  const prefix = 'PAY';
  await writeOrgEvent(user, org, 'topic.profile', topic, { name: 'Payments' });
  await writeOrgEvent(user, org, 'topic.key', topic, { key: prefix, former_keys: [] });
  await user.request('POST', `/v1/orgs/${org}/topics/${topic}/keys/start`, {});

  const type = uuid7();
  await user.request('PUT', `/v1/orgs/${org}/issue-types/${type}`, {
    level: 'standard',
    icon: 'research',
    color: 'purple',
  });
  await writeOrgEvent(user, org, 'type.profile', type, { name: 'Research spike' });

  const workflow = uuid7();
  const [todo, begun, done, review] = [uuid7(), uuid7(), uuid7(), uuid7()];
  await user.request('PUT', `/v1/orgs/${org}/workflows/${workflow}`, {
    expected_version: 0,
    statuses: [
      { status_id: todo, category: 'todo', category_default: true },
      { status_id: begun, category: 'inProgress', category_default: true },
      { status_id: review, category: 'inProgress' },
      { status_id: done, category: 'completed', category_default: true },
    ],
    transitions: [
      { transition_id: uuid7(), from_status_id: null, to_status_id: todo },
      { transition_id: uuid7(), from_status_id: null, to_status_id: begun },
      { transition_id: uuid7(), from_status_id: null, to_status_id: review },
      { transition_id: uuid7(), from_status_id: null, to_status_id: done, conditions: ['assignee_required'] },
    ],
  });
  await writeOrgEvent(user, org, 'workflow.profile', workflow, {
    name: 'Review flow',
    statuses: { [todo]: 'Open', [begun]: 'Working', [review]: 'In review', [done]: 'Done' },
  });
  await user.request('PUT', `/v1/orgs/${org}/topics/${topic}/workflow`, { workflow_id: workflow });

  const inTopic = { topic_id: topic };
  const epic = await captureTask(user, org, wg, { title: 'Payments revamp' }, inTopic);
  await putFields(user, epic, { issue_type: 'epic', color: 'green' });
  const story = await captureTask(user, org, wg, { title: 'Checkout page' }, { ...inTopic, urgency: 'high' });
  await putFields(user, story, {
    issue_type: 'story',
    parent_id: epic,
    status_id: review,
    assignee_id: user.userId,
  });
  const doneTask = await captureTask(user, org, wg, { title: 'Card form' }, inTopic);
  await putFields(user, doneTask, {
    issue_type: 'subtask',
    parent_id: story,
    assignee_id: user.userId,
    status: 'completed',
  });
  const open = await captureTask(user, org, wg, { title: 'Address form' }, inTopic);
  await putFields(user, open, { issue_type: 'subtask', parent_id: story });
  const bug = await captureTask(
    user,
    org,
    wg,
    { title: 'Login fails on Safari', description: BUG_DESCRIPTION(prefix) },
    { ...inTopic, urgency: 'urgent' },
  );
  await putFields(user, bug, { issue_type: 'bug' });
  const research = await captureTask(user, org, wg, { title: 'Card fees research' }, { ...inTopic, urgency: 'low' });
  await putFields(user, research, { issue_type: 'custom', type_id: type });
  const plain = await captureTask(user, org, wg, { title: 'Update the README' });
  return {
    org,
    wg,
    topic,
    prefix,
    epic,
    story,
    done: doneTask,
    open,
    bug,
    research,
    plain,
    review,
    workflow,
    doneStatus: done,
  };
}

/** What `seedTimeline` added to `seedWork`. */
export interface TimelineSeed extends WorkSeed {
  /** The reader's day in UTC when the data were written (`YYYY-MM-DD`). */
  readonly today: string;
  /** The epic "Checkout redesign", blocked late by the epic "Payments revamp". */
  readonly blocked: string;
  /** The epic "Fraud checks" without dates of its own, its span from its story "Risk rules". */
  readonly derived: string;
  /** The epic "Legacy cleanup", due before today: overdue, its bar before the period. */
  readonly overdue: string;
  /** The epic "Reporting" without any date. */
  readonly undated: string;
}

/**
 * The data of the timeline (ADR-906 section 5; WM-22): the data of the shared parts with dates from today - the epic
 * "Payments revamp" from in a week for four weeks with its story "Checkout page" due in three weeks; "Checkout redesign"
 * from in four weeks, blocked by "Payments revamp", which ends after it starts (a late link); "Fraud checks" whose span
 * comes from its story "Risk rules"; "Legacy cleanup", overdue; and "Reporting" without dates.
 */
export async function seedTimeline(user: PageUser, org: string): Promise<TimelineSeed> {
  const seed = await seedWork(user, org);
  const today = new Date().toISOString().slice(0, 10);
  const day = (count: number) => addDays(today, count);
  const inTopic = { topic_id: seed.topic };
  const epic = async (title: string, dates: Record<string, string> = {}) => {
    const task = await captureTask(user, org, seed.wg, { title }, inTopic);
    await putFields(user, task, { issue_type: 'epic', ...dates });
    return task;
  };
  await putFields(user, seed.epic, { start_date: day(7), due_date: day(34) });
  await putFields(user, seed.story, { due_date: day(21) });
  const blocked = await epic('Checkout redesign', { start_date: day(28), due_date: day(60) });
  await user.request('POST', `/v1/tasks/${seed.epic}/links`, { link_id: uuid7(), to_task_id: blocked, kind: 'blocks' });
  const derived = await epic('Fraud checks');
  const rules = await captureTask(user, org, seed.wg, { title: 'Risk rules' }, inTopic);
  await putFields(user, rules, { issue_type: 'story', parent_id: derived, start_date: day(40), due_date: day(70) });
  const overdue = await epic('Legacy cleanup', { start_date: day(-30), due_date: day(-5) });
  const undated = await epic('Reporting');
  return { ...seed, today, blocked, derived, overdue, undated };
}

/** What `seedBoard` added to `seedWork`. */
export interface BoardSeed extends WorkSeed {
  /** The stored board "Delivery" (no swimlane) and its columns "To do", "In progress" (WIP limit 1) and "Done". */
  readonly board: string;
  readonly todoColumn: string;
  readonly doingColumn: string;
  readonly doneColumn: string;
  /** The second board "By epic" of the topic, its swimlane the epic. */
  readonly byEpic: string;
  /** The quick filters of "Delivery": "Urgent work" (pinned), "Title has rot" (pinned; a part only the browser could
   *  evaluate, so the board says it is not applied) and "Bugs" (behind "More filters"). */
  readonly urgentFilter: string;
  readonly refusedFilter: string;
  readonly bugsFilter: string;
  /** The tasks captured into "To do" beyond the board's first ten cards of a column. */
  readonly more: readonly string[];
}

/**
 * The data of the status board (ADR-906 sections 3 and 10; WM-20): the data of the shared parts; the sub-task "Address
 * form" in progress, so "In progress" holds two tasks over its limit of one; nine more tasks in "To do", so the column
 * has more cards than the board shows; the stored board "Delivery" with its three columns, its names and quick filters
 * (`board.profile`), and the board "By epic" with the epic as its swimlane.
 */
export async function seedBoard(user: PageUser, org: string): Promise<BoardSeed> {
  const seed = await seedWork(user, org);
  await putFields(user, seed.open, { status: 'inProgress' });
  const more: string[] = [];
  for (let at = 1; at <= 9; at += 1) {
    more.push(await captureTask(user, org, seed.wg, { title: `Payment method ${at}` }, { topic_id: seed.topic }));
  }
  const [board, todoColumn, doingColumn, doneColumn] = [uuid7(), uuid7(), uuid7(), uuid7()];
  await user.request('PUT', `/v1/orgs/${org}/boards/${board}`, {
    expected_version: 0,
    topic_id: seed.topic,
    mode: 'kanban',
    swimlane: 'none',
    columns: [
      { column_id: todoColumn, statuses: ['todo'] },
      { column_id: doingColumn, statuses: ['inProgress', seed.review], wip_max: 1 },
      { column_id: doneColumn, statuses: ['completed'] },
    ],
  });
  const [urgentFilter, refusedFilter, bugsFilter] = [uuid7(), uuid7(), uuid7()];
  await writeOrgEvent(user, org, 'board.profile', board, {
    name: 'Delivery',
    columns: { [todoColumn]: 'To do', [doingColumn]: 'In progress', [doneColumn]: 'Done' },
    quick_filters: [
      { id: urgentFilter, name: 'Urgent work', query: 'urgency = urgent', pinned: true },
      { id: refusedFilter, name: 'Title has rot', query: 'title ~ rot', pinned: true },
      { id: bugsFilter, name: 'Bugs', query: 'type = bug' },
    ],
  });
  const byEpic = uuid7();
  const [todo, doing, done] = [uuid7(), uuid7(), uuid7()];
  await user.request('PUT', `/v1/orgs/${org}/boards/${byEpic}`, {
    expected_version: 0,
    topic_id: seed.topic,
    mode: 'kanban',
    swimlane: 'epic',
    columns: [
      { column_id: todo, statuses: ['todo'] },
      { column_id: doing, statuses: ['inProgress', seed.review] },
      { column_id: done, statuses: ['completed'] },
    ],
  });
  await writeOrgEvent(user, org, 'board.profile', byEpic, {
    name: 'By epic',
    columns: { [todo]: 'To do', [doing]: 'In progress', [done]: 'Done' },
  });
  return {
    ...seed,
    board,
    todoColumn,
    doingColumn,
    doneColumn,
    byEpic,
    urgentFilter,
    refusedFilter,
    bugsFilter,
    more,
  };
}

/** What `seedBacklog` added to `seedWork`. */
export interface BacklogSeed extends WorkSeed {
  /** The reader's day in UTC when the data were written (`YYYY-MM-DD`). */
  readonly today: string;
  /** The stored Scrum board "Sprints" in story points, its columns "To do", "In progress" and "Done". */
  readonly board: string;
  /** The active sprint "Checkout sprint" (its goal "Ship the new checkout"), from today for two weeks, with the story
   *  (5 points, its two sub-tasks with it) and the bug (3 points). */
  readonly active: string;
  /** The planned sprint "Fraud checks" with the research task (2 points). */
  readonly planned: string;
  /** The planned sprint without a name, empty: named by its number. */
  readonly unnamed: string;
  /** The tasks captured into the backlog proper beyond its first ten. */
  readonly more: readonly string[];
  /** With `fullest`: the two tasks captured into the active sprint beyond the hub's first five, and the further planned
   *  sprints without a name, so the board holds the hub's twenty open sprints; else empty. */
  readonly fuller: readonly string[];
  readonly further: readonly string[];
}

/**
 * The data of the backlog and the sprints (ADR-906 sections 4 and 10; WM-21): the data of the shared parts, the stored
 * Scrum board "Sprints" of the topic in story points, its active sprint "Checkout sprint" with a goal, the story and
 * the bug, its planned sprints "Fraud checks" with the research task and a third one without a name, and eleven more
 * tasks in the backlog proper, so it holds more than the page shows. With `fullest` the fullest backlog the page can
 * show (calm page C2): two more tasks in the active sprint (six, more than the hub's first five) and seventeen more
 * planned sprints without a name, the hub's twenty open sprints of a board.
 */
export async function seedBacklog(
  user: PageUser,
  org: string,
  { fullest = false }: { readonly fullest?: boolean } = {},
): Promise<BacklogSeed> {
  const seed = await seedWork(user, org);
  const today = new Date().toISOString().slice(0, 10);
  const board = uuid7();
  const [todo, doing, done] = [uuid7(), uuid7(), uuid7()];
  await user.request('PUT', `/v1/orgs/${org}/boards/${board}`, {
    expected_version: 0,
    topic_id: seed.topic,
    mode: 'scrum',
    swimlane: 'none',
    estimate_unit: 'points',
    columns: [
      { column_id: todo, statuses: ['todo'] },
      { column_id: doing, statuses: ['inProgress', seed.review] },
      { column_id: done, statuses: ['completed'] },
    ],
  });
  await writeOrgEvent(user, org, 'board.profile', board, {
    name: 'Sprints',
    columns: { [todo]: 'To do', [doing]: 'In progress', [done]: 'Done' },
  });
  const sprint = async (name: string | null, goal?: string): Promise<string> => {
    const id = uuid7();
    await user.request('PUT', `/v1/orgs/${org}/sprints/${id}`, { board_id: board });
    if (name !== null) {
      await writeOrgEvent(user, org, 'sprint.profile', id, { name, ...(goal !== undefined && { goal }) });
    }
    return id;
  };
  const active = await sprint('Checkout sprint', 'Ship the new checkout');
  const planned = await sprint('Fraud checks');
  const unnamed = await sprint(null);
  await putFields(user, seed.story, { sprint_id: active, points: 5 });
  await putFields(user, seed.bug, { sprint_id: active, points: 3 });
  await putFields(user, seed.research, { sprint_id: planned, points: 2 });
  await user.request('POST', `/v1/orgs/${org}/sprints/${active}/start`, {
    start_date: today,
    end_date: addDays(today, 13),
  });
  const more: string[] = [];
  for (let at = 1; at <= 11; at += 1) {
    const task = await captureTask(user, org, seed.wg, { title: `Payment method ${at}` }, { topic_id: seed.topic });
    if (at % 3 === 1) await putFields(user, task, { points: at });
    more.push(task);
  }
  const fuller: string[] = [];
  const further: string[] = [];
  if (fullest) {
    for (const title of ['Card tokens', 'Payout report']) {
      const task = await captureTask(user, org, seed.wg, { title }, { topic_id: seed.topic });
      await putFields(user, task, { sprint_id: active, points: 2 });
      fuller.push(task);
    }
    while (further.length < 17) further.push(await sprint(null));
  }
  return { ...seed, today, board, active, planned, unnamed, more, fuller, further };
}

/** What `seedFullestBacklog` wrote. */
export interface FullestBacklog {
  readonly topic: string;
  readonly board: string;
  readonly active: string;
}

/**
 * The fullest backlog the page can show (calm page C2; WM-21) in an organization of its own data, for the volume gate:
 * a topic "Sprint planning" of its own (key prefix SPR), its stored Scrum board in story points with the hub's twenty open sprints (the
 * first one active, the others planned, without names), six tasks of the default workgroup in the active sprint (more
 * than the hub's first five) and eleven in the backlog proper (more than its first ten).
 */
export async function seedFullestBacklog(user: PageUser, org: string): Promise<FullestBacklog> {
  const log = await user.log(org);
  const wg = log.state.defaultWg;
  const topic = uuid7();
  await writeOrgEvent(user, org, 'topic.profile', topic, { name: 'Sprint planning' });
  await writeOrgEvent(user, org, 'topic.key', topic, { key: 'SPR', former_keys: [] });
  await user.request('POST', `/v1/orgs/${org}/topics/${topic}/keys/start`, {});
  const board = uuid7();
  await user.request('PUT', `/v1/orgs/${org}/boards/${board}`, {
    expected_version: 0,
    topic_id: topic,
    mode: 'scrum',
    swimlane: 'none',
    estimate_unit: 'points',
    columns: [
      { column_id: uuid7(), statuses: ['todo'] },
      { column_id: uuid7(), statuses: ['inProgress'] },
      { column_id: uuid7(), statuses: ['completed'] },
    ],
  });
  const sprints: string[] = [];
  while (sprints.length < 20) {
    const id = uuid7();
    await user.request('PUT', `/v1/orgs/${org}/sprints/${id}`, { board_id: board });
    sprints.push(id);
  }
  const active = sprints[0]!;
  const today = new Date().toISOString().slice(0, 10);
  await user.request('POST', `/v1/orgs/${org}/sprints/${active}/start`, {
    start_date: today,
    end_date: addDays(today, 13),
  });
  for (let at = 1; at <= 17; at += 1) {
    const task = await captureTask(user, org, wg, { title: `Planned task ${at}` }, { topic_id: topic });
    await putFields(user, task, at <= 6 ? { sprint_id: active, points: at } : { points: at });
  }
  return { topic, board, active };
}

/** What `seedLanes` wrote. */
export interface LanesSeed {
  readonly topic: string;
  readonly board: string;
}

/**
 * The lanes of a status board for the volume gate (WM-20): a topic "Lanes" of its own with a stored Kanban board whose
 * swimlane is the urgency, as the hub's volume test of the boards has it (`test_boards_at_volume.py`), and a task of the
 * default workgroup in every urgency, so the full list of the lanes has a lane of each. The data set's first topic has
 * only its computed default board, which has no swimlane and so no lanes.
 */
export async function seedLanes(user: PageUser, org: string): Promise<LanesSeed> {
  const log = await user.log(org);
  const wg = log.state.defaultWg;
  const topic = uuid7();
  await writeOrgEvent(user, org, 'topic.profile', topic, { name: 'Lanes' });
  const board = uuid7();
  await user.request('PUT', `/v1/orgs/${org}/boards/${board}`, {
    expected_version: 0,
    topic_id: topic,
    mode: 'kanban',
    swimlane: 'urgency',
    columns: [
      { column_id: uuid7(), statuses: ['todo'] },
      { column_id: uuid7(), statuses: ['inProgress'] },
      { column_id: uuid7(), statuses: ['completed'] },
    ],
  });
  for (const urgency of ['low', 'normal', 'high', 'urgent']) {
    await captureTask(user, org, wg, { title: `Lane task ${urgency}` }, { topic_id: topic, urgency });
  }
  return { topic, board };
}

/** What `seedTaskPage` added to `seedWork`. */
export interface TaskPageSeed extends WorkSeed {
  /** The resolution "Won't do" of the organization. */
  readonly resolution: string;
  /** The own status "Shipped" (completed) and the transition "Ship it" into it, which needs a resolution. */
  readonly shipped: string;
  readonly ship: string;
}

/**
 * The data of the task page in two columns (ADR-906 sections 1, 2 and 10; WM-08): the data of the shared parts, a
 * resolution "Won't do" of the organization, and the topic's workflow again with an own status "Shipped" whose
 * transition "Ship it" needs a resolution, and its move into "Done" needing a person and every child completed.
 */
export async function seedTaskPage(user: PageUser, org: string): Promise<TaskPageSeed> {
  const seed = await seedWork(user, org);
  const resolution = uuid7();
  await user.request('PUT', `/v1/orgs/${org}/resolutions/${resolution}`, { position: 1 });
  await writeOrgEvent(user, org, 'resolution.profile', resolution, { name: "Won't do" });
  type Status = { status_id: string; category: string; category_default: boolean };
  type Transition = {
    transition_id: string;
    from_status_id: string | null;
    to_status_id: string;
    conditions: string[];
  };
  const read = (await user.request('GET', `/v1/orgs/${org}/workflows/${seed.workflow}`)) as {
    workflow: { version: number; statuses: Status[]; transitions: Transition[] };
  };
  const shipped = uuid7();
  const ship = uuid7();
  await user.request('PUT', `/v1/orgs/${org}/workflows/${seed.workflow}`, {
    expected_version: read.workflow.version,
    statuses: [
      ...read.workflow.statuses.map(({ status_id, category, category_default }) => ({
        status_id,
        category,
        category_default,
      })),
      { status_id: shipped, category: 'completed' },
    ],
    transitions: [
      ...read.workflow.transitions.map(({ transition_id, from_status_id, to_status_id, conditions }) => ({
        transition_id,
        from_status_id,
        to_status_id,
        conditions: to_status_id === seed.doneStatus ? [...conditions, 'children_done'] : conditions,
      })),
      { transition_id: ship, from_status_id: null, to_status_id: shipped, conditions: ['resolution_required'] },
    ],
  });
  // the names of `seedWork`, with the new status
  const statusNames: Record<string, string> = {
    ...Object.fromEntries(
      read.workflow.statuses.map((status) => [
        status.status_id,
        status.status_id === seed.review
          ? 'In review'
          : status.category === 'todo'
            ? 'Open'
            : status.category === 'inProgress'
              ? 'Working'
              : 'Done',
      ]),
    ),
    [shipped]: 'Shipped',
  };
  await writeOrgEvent(user, org, 'workflow.profile', seed.workflow, {
    name: 'Review flow',
    statuses: statusNames,
    transitions: { [ship]: 'Ship it' },
  });
  return { ...seed, resolution, shipped, ship };
}
