// One milestone (ADR-1049 section 9, a calm page of ADR-796):
//
// - `/o/:org/milestones/:milestone` (`MilestoneScreen`): its title and goal (sealed, opened here), the summary - the
//   state with its reasons in words, the target (relative, the exact time and the zone on request), the responsible
//   person, the hub's figures of pull requests, checklist items and tasks, and how many rows of workgroups the reader
//   cannot read the hub counted - then "What is missing" (the hub's list, at most ten, and its numbers on the ways to
//   the lists of only the missing ones), then the three sections pull requests, tasks and checklist, each at most ten
//   rows with "Show all" and closed until asked for, so a missing row stands only once on the page (C6). The page
//   reads no more rows than these. A contributor links and unlinks pull requests and tasks and adds, ticks and removes
//   checklist items; a manager edits it, and "Cancel milestone" stands apart at the end with its confirmation (C13).
//   IDs only behind a copy control (C9).
// - `/o/:org/milestones/:milestone/prs`, `…/tasks`, `…/items`: the full lists of the three sections (C4), read page by
//   page as they are scrolled; `?missing=1` only what is missing of the pull requests or of the checklist.
// Every state, figure and order is the hub's (section 3); the page reads the milestone again after every change and
// after a reconnect, and keeps nothing.
import { type FormEvent, type ReactNode, useCallback, useEffect, useId, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ensureTask } from '../../../core/attention/load';
import { exactDate, exactTime } from '../../../core/calm/time';
import { formatNumber } from '../../../core/i18n';
import {
  addItem,
  cancelMilestone,
  type Detail,
  findPullLinks,
  type ItemRow,
  linkPr,
  linkTask,
  listItems,
  listPrs,
  listTasks,
  milestoneErrorCode,
  PART_LIMIT,
  type PartPage,
  type PrRow,
  readEveryPr,
  removeItem,
  tickItem,
  unlinkPr,
  unlinkTask,
} from '../../../core/milestones/api';
import { ended, type Milestone, type MilestoneTask } from '../../../core/milestones/model';
import { canContribute, canManage } from '../../../core/milestones/rights';
import { itemValid, ITEM_MAX } from '../../../core/milestones/sealed';
import { WG } from '../../../core/log/state';
import { parsePullAddress, type PullRef, pullLabel, pullUrl } from '../../../core/pulls/address';
import type { PullLink } from '../../../core/store/slices/pulls';
import { selectTaskRows } from '../../../core/attention/view';
import { SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import type { Directory } from '../../../core/tasks/directory';
import { ActionGroup } from '../../calm/ActionGroup';
import type { FilterDef } from '../../calm/FilterBar';
import { Disclosure } from '../../calm/Disclosure';
import { FullListPage, type FullListPageProps } from '../../calm/FullListPage';
import { NameWithId } from '../../calm/NameWithId';
import { OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { Meter } from '../../calm/Meter';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { knownPersonName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { LoadError } from '../errors/pages';
import { ActionDialog, BUTTON, DANGER, PRIMARY } from '../members/ActionDialog';
import { usePagedList } from '../members/usePagedList';
import { readLinkedTask, useTaskNames } from '../task/TaskLinks';
import { type ListOrders, useListSorts } from '../task/work/sorts';
import { useDirectory, useOrgView, useTitle } from '../tasks/hooks';
import {
  BackLink,
  Failure,
  Loading,
  MilestoneStateLabel,
  milestonePath,
  PR_TONE,
  reasonWords,
  useMilestoneDetail,
  useMilestoneName,
} from './parts';
import { PAGE, PAGE_TITLE } from '../../calm/Page';

const MAIN = PAGE;
const FIELD = 'min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2';
const LINK = 'inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]';
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}/gi;

/** The task a pasted text names: its ID, or the last ID of its link (`/o/<org>/t/<task>`); null for none. */
export function taskOfText(value: string): string | null {
  const found = value.match(UUID);
  return found === null ? null : found[found.length - 1]!.toLowerCase();
}

/** What the rows and forms of one milestone need from its page. */
interface Context {
  readonly org: string;
  readonly milestone: Milestone;
  readonly directory: Directory;
  /** The person may link, unlink and change the checklist now (a contributor of a milestone that has not ended). */
  readonly change: boolean;
  /** Reads the milestone again (after a change). */
  readonly reload: () => void;
}

/** The milestone of the address with the first `limit` rows of its parts, the reader's rights on it and the names. */
function useDetailPage(limit: number) {
  const { org, milestone: id } = useParams() as { readonly org: string; readonly milestone: string };
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const read = useMilestoneDetail(org, id, limit);
  const detail = read.value;
  const known = state !== null && userId !== null && detail !== null;
  const manage = known && canManage(state, userId, detail.milestone);
  const contribute = known && canContribute(state, userId, detail.milestone);
  const context: Context | null =
    detail === null
      ? null
      : {
          org,
          milestone: detail.milestone,
          directory,
          change: contribute && !ended(detail.milestone),
          reload: read.reload,
        };
  return { org, id, read, detail, manage, context, state, userId };
}

/** Runs one change of the milestone, then reads it again; its failure in words beside the control. */
function useChange(reload: () => void) {
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  /** Runs `change`; `changes` false for a step that only reads (nothing to read again). */
  const run = async (change: () => Promise<unknown>, changes = true): Promise<boolean> => {
    setBusy(true);
    setCode(null);
    try {
      await change();
      if (changes) reload();
      return true;
    } catch (failure) {
      setCode(milestoneErrorCode(failure));
      return false;
    } finally {
      setBusy(false);
    }
  };
  return { busy, code, run };
}

// --- the rows ---

interface PrItem {
  readonly context: Context;
  readonly row: PrRow;
}

/** One pull request: its address (opened from its link row) with the way to GitHub, its state as the hub computed
 *  it, its task, and "Remove from the milestone". */
function PrLine({ item }: RowProps<PrItem>) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const { context, row } = item;
  const change = useChange(context.reload);
  const pull = row.link?.pull ?? null;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
      {pull === null ? (
        <span className="text-gray-700" data-testid="milestone.pr.unavailable">
          {t(row.pr.state === 'missing' ? 'milestone.pr.missing-link' : 'milestone.pr.unavailable')}
        </span>
      ) : (
        <a
          className={`${LINK} font-mono`}
          href={pullUrl(pull)}
          target="_blank"
          rel="noreferrer"
          data-testid="milestone.pr.github"
        >
          {pullLabel(pull)}
        </a>
      )}
      <StateLabel
        label={t(`milestone.pr.state.${row.pr.state}`)}
        tone={PR_TONE[row.pr.state]}
        code={row.pr.state}
        testId="milestone.pr.state"
      />
      <Link
        className={LINK}
        to={`/o/${encodeURIComponent(context.org)}/t/${encodeURIComponent(row.pr.task_id)}`}
        data-testid="milestone.pr.task"
      >
        {t('milestone.pr.task')}
      </Link>
      {context.change && (
        <ActionGroup
          label={t('milestone.pr.actions')}
          destructive={[
            {
              id: 'unlink',
              label: t('milestone.pr.unlink'),
              disabled: change.busy,
              onSelect: () => void change.run(() => unlinkPr(app.tasks, context.org, context.milestone.id, row.pr.id)),
              testId: 'milestone.pr.unlink',
            },
          ]}
          testId="milestone.pr.actions"
        />
      )}
      {change.code !== null && <Failure code={change.code} testId="milestone.pr.error" />}
    </div>
  );
}

/** The opened address of a pull request of the milestone, '' when it is not readable here. */
function pullText(row: PrRow): string {
  const pull = row.link?.pull ?? null;
  return pull === null ? '' : pullLabel(pull);
}

const prKey = (item: PrItem): string => item.row.pr.id;
const prAttributes = (item: PrItem) => ({
  'data-testid': 'milestone.pr',
  'data-pr': item.row.pr.id,
  'data-state': item.row.pr.state,
  'data-pull': pullText(item.row),
});

interface TaskItem {
  readonly context: Context;
  readonly task: MilestoneTask;
}

/** The title of a linked task as the task page shows it (its row read once, its title from its verified events). */
function TaskTitle({ task }: { readonly task: string }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const row = useStore((state) => state.tasks.tasks[task], app.store);
  useEffect(() => {
    // a task that cannot be read stays named by the neutral word (the read never fails outward)
    void ensureTask(app.tasks, task);
  }, [app, task]);
  if (row === undefined) return <>{t('milestone.task.unnamed')}</>;
  return <KnownTitle row={row} />;
}

function KnownTitle({ row }: { readonly row: Parameters<typeof useTitle>[0] }) {
  const { t } = useI18n();
  const title = useTitle(row);
  return <>{title.status === 'verified' ? title.text : t('milestone.task.unnamed')}</>;
}

/** One linked task: its title as the way to it (its ID behind the copy control), and "Remove from the milestone". */
function TaskLine({ item }: RowProps<TaskItem>) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const { context, task } = item;
  const change = useChange(context.reload);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
      <NameWithId name={t('milestone.task.label')} id={task.task_id} testId="milestone.task.name">
        <Link
          className={LINK}
          to={`/o/${encodeURIComponent(context.org)}/t/${encodeURIComponent(task.task_id)}`}
          data-testid="milestone.task.link"
        >
          <TaskTitle task={task.task_id} />
        </Link>
      </NameWithId>
      {context.change && (
        <ActionGroup
          label={t('milestone.task.actions')}
          destructive={[
            {
              id: 'unlink',
              label: t('milestone.task.unlink'),
              disabled: change.busy,
              onSelect: () => void change.run(() => unlinkTask(app.tasks, context.org, context.milestone.id, task.id)),
              testId: 'milestone.task.unlink',
            },
          ]}
          testId="milestone.task.actions"
        />
      )}
      {change.code !== null && <Failure code={change.code} testId="milestone.task.error" />}
    </div>
  );
}

const taskKey = (item: TaskItem): string => item.task.id;
const taskAttributes = (item: TaskItem) => ({ 'data-testid': 'milestone.task', 'data-task': item.task.task_id });

interface ChecklistItem {
  readonly context: Context;
  readonly row: ItemRow;
}

/** One checklist item: done or not (a contributor ticks it), its text, who ticked it when, and "Remove". */
function ItemLine({ item }: RowProps<ChecklistItem>) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const { context, row } = item;
  const change = useChange(context.reload);
  const id = useId();
  const text = row.text ?? t('milestone.item.unreadable');
  const by = row.item.done_by === null ? null : knownPersonName(t, context.directory, row.item.done_by);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
      <span className="flex min-h-11 min-w-0 items-center gap-2">
        <input
          id={id}
          type="checkbox"
          className="h-5 w-5"
          checked={row.item.done}
          disabled={!context.change || change.busy}
          onChange={(event) =>
            void change.run(() =>
              tickItem(app.tasks, context.org, context.milestone.id, row.item.id, event.target.checked),
            )
          }
          data-testid="milestone.item.done"
        />
        <label htmlFor={id} className="min-w-0 break-words" data-testid="milestone.item.text">
          {text}
        </label>
      </span>
      {row.item.done_at !== null && (
        <span className="text-sm text-gray-700" data-testid="milestone.item.ticked">
          {t('milestone.item.ticked', { name: by ?? t('milestone.person.unknown') })}{' '}
          <TimeLabel at={Date.parse(row.item.done_at)} testId="milestone.item.ticked.time" />
        </span>
      )}
      {context.change && (
        <ActionGroup
          label={t('milestone.item.actions')}
          destructive={[
            {
              id: 'remove',
              label: t('milestone.item.remove'),
              disabled: change.busy,
              onSelect: () =>
                void change.run(() => removeItem(app.tasks, context.org, context.milestone.id, row.item.id)),
              testId: 'milestone.item.remove',
            },
          ]}
          testId="milestone.item.actions"
        />
      )}
      {change.code !== null && <Failure code={change.code} testId="milestone.item.error" />}
    </div>
  );
}

const itemKey = (item: ChecklistItem): string => item.row.item.id;
const itemAttributes = (item: ChecklistItem) => ({
  // not the bare name of the event kind of an item's text: only the code of the kinds names it (`core/work/kinds.ts`)
  'data-testid': 'milestone.checklist-item',
  'data-item': item.row.item.id,
  'data-done': String(item.row.item.done),
});

// --- the forms of a contributor ---

/** Whether the milestone holds the pull request `ref` already under another link row than `link` (repository and
 *  number compared as GitHub does, the repository without case); the same link row again is no duplicate (the hub
 *  answers it with `created` false). */
export function heldElsewhere(
  rows: readonly PrRow[],
  ref: PullRef,
  link: Pick<PullLink, 'wg' | 'epoch' | 'tag'>,
): boolean {
  return rows.some((row) => {
    const pull = row.link?.pull ?? null;
    const same = row.pr.wg_id === link.wg && row.pr.epoch === link.epoch && row.pr.tag === link.tag;
    return !same && pull !== null && pull.number === ref.number && pull.repo.toLowerCase() === ref.repo.toLowerCase();
  });
}

/**
 * "Add a pull request": the pasted address is looked up among the link rows of the workgroups the milestone may hold
 * (its own, or every one the person reads for a milestone of the organization). None: it is linked to no task yet
 * (`pr_not_linked`, the way is the "Pull requests" view); one: it is added; several: the person chooses the workgroup.
 * A pull request the milestone holds already under another link row (linked to another task or in another workgroup)
 * is refused before anything is sent (`pr_in_milestone`, as `agent-platform milestone link-pr` refuses it): the hub
 * cannot compare repository and number, only this browser can. So it reads the milestone's pull requests for the
 * comparison when one is about to be added, never for the page.
 */
function LinkPrForm({ context, workgroups }: { readonly context: Context; readonly workgroups: readonly string[] }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const id = useId();
  const [address, setAddress] = useState('');
  const [asked, setAsked] = useState<{ readonly ref: PullRef; readonly links: readonly PullLink[] } | null>(null);
  const change = useChange(context.reload);
  const [local, setLocal] = useState<string | null>(null);
  const add = async (link: PullLink, ref: PullRef) => {
    let held: PrRow[] = [];
    const looked = await change.run(async () => {
      held = await readEveryPr(app.tasks, context.org, context.milestone.id);
    }, false);
    if (!looked) return;
    if (heldElsewhere(held, ref, link)) {
      setAsked(null);
      setLocal('pr_in_milestone');
      return;
    }
    if (!(await change.run(() => linkPr(app.tasks, context.org, context.milestone.id, link)))) return;
    setAddress('');
    setAsked(null);
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setLocal(null);
    setAsked(null);
    const ref = parsePullAddress(address);
    if (ref === null) {
      setLocal('invalid');
      return;
    }
    let found: PullLink[] = [];
    const looked = await change.run(async () => {
      found = await findPullLinks(app.tasks, context.org, workgroups, ref);
    }, false);
    if (!looked) return;
    if (found.length === 0) setLocal('pr_not_linked');
    else if (found.length === 1) await add(found[0]!, ref);
    else setAsked({ ref, links: found });
  };
  return (
    <form
      className="flex min-w-0 flex-col gap-2"
      onSubmit={(event) => void submit(event)}
      data-testid="milestone.link-pr"
    >
      <label htmlFor={id} className="text-sm text-gray-700">
        {t('milestone.link-pr.label')}
      </label>
      <span className="flex min-w-0 flex-wrap gap-2">
        <input
          id={id}
          className={`${FIELD} w-full sm:w-96`}
          value={address}
          placeholder={t('milestone.link-pr.placeholder')}
          onChange={(event) => setAddress(event.target.value)}
          data-testid="milestone.link-pr.input"
        />
        <button
          type="submit"
          className={PRIMARY}
          disabled={change.busy || address.trim() === ''}
          data-testid="milestone.link-pr.submit"
        >
          {t('milestone.link-pr.submit')}
        </button>
      </span>
      {local === 'invalid' && (
        <p className="text-sm text-red-800" role="alert" data-testid="milestone.link-pr.invalid">
          {t('milestone.link-pr.invalid')}
        </p>
      )}
      {local === 'pr_not_linked' && <Failure code="pr_not_linked" testId="milestone.link-pr.not-linked" />}
      {local === 'pr_in_milestone' && <Failure code="pr_in_milestone" testId="milestone.link-pr.held" />}
      {asked !== null && (
        <div className="flex min-w-0 flex-col gap-1" data-testid="milestone.link-pr.choices">
          <p className="text-sm text-gray-700">{t('milestone.link-pr.choose')}</p>
          {asked.links.map((link) => (
            <button
              key={`${link.wg} ${link.epoch} ${link.tag}`}
              type="button"
              className={`${BUTTON} self-start`}
              disabled={change.busy}
              onClick={() => void add(link, asked.ref)}
              data-testid="milestone.link-pr.choice"
              data-wg={link.wg}
            >
              {t('milestone.link-pr.in', {
                wg: context.directory.workgroups.get(link.wg) ?? t('milestone.wg.unnamed'),
              })}
            </button>
          ))}
        </div>
      )}
      {change.code !== null && <Failure code={change.code} testId="milestone.link-pr.error" />}
    </form>
  );
}

/** "Add a task": its link or its ID. */
function LinkTaskForm({ context }: { readonly context: Context }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const id = useId();
  const [value, setValue] = useState('');
  const [invalid, setInvalid] = useState(false);
  const change = useChange(context.reload);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const task = taskOfText(value);
    setInvalid(task === null);
    if (task === null) return;
    void change
      .run(() => linkTask(app.tasks, context.org, context.milestone.id, task))
      .then((done) => {
        if (done) setValue('');
      });
  };
  return (
    <form className="flex min-w-0 flex-col gap-2" onSubmit={submit} data-testid="milestone.link-task">
      <label htmlFor={id} className="text-sm text-gray-700">
        {t('milestone.link-task.label')}
      </label>
      <span className="flex min-w-0 flex-wrap gap-2">
        <input
          id={id}
          className={`${FIELD} w-full sm:w-96`}
          value={value}
          onChange={(event) => setValue(event.target.value)}
          data-testid="milestone.link-task.input"
        />
        <button
          type="submit"
          className={PRIMARY}
          disabled={change.busy || value.trim() === ''}
          data-testid="milestone.link-task.submit"
        >
          {t('milestone.link-task.submit')}
        </button>
      </span>
      {invalid && (
        <p className="text-sm text-red-800" role="alert" data-testid="milestone.link-task.invalid">
          {t('milestone.link-task.invalid')}
        </p>
      )}
      {change.code !== null && <Failure code={change.code} testId="milestone.link-task.error" />}
    </form>
  );
}

/** "Add a checklist item": its text, sealed under the key of the milestone's scope. */
function AddItemForm({ context }: { readonly context: Context }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const id = useId();
  const [value, setValue] = useState('');
  const change = useChange(context.reload);
  const valid = itemValid(value);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void change
      .run(() => addItem(app.tasks, context.org, context.milestone, value))
      .then((done) => {
        if (done) setValue('');
      });
  };
  return (
    <form className="flex min-w-0 flex-col gap-2" onSubmit={submit} data-testid="milestone.add-item">
      <label htmlFor={id} className="text-sm text-gray-700">
        {t('milestone.add-item.label', { max: ITEM_MAX })}
      </label>
      <span className="flex min-w-0 flex-wrap gap-2">
        <input
          id={id}
          className={`${FIELD} w-full sm:w-96`}
          value={value}
          aria-invalid={value !== '' && !valid}
          onChange={(event) => setValue(event.target.value)}
          data-testid="milestone.add-item.input"
        />
        <button
          type="submit"
          className={PRIMARY}
          disabled={change.busy || !valid}
          data-testid="milestone.add-item.submit"
        >
          {t('milestone.add-item.submit')}
        </button>
      </span>
      {change.code !== null && <Failure code={change.code} testId="milestone.add-item.error" />}
    </form>
  );
}

// --- the page of one milestone ---

/** The workgroups a pull request of the milestone may come from (section 5): its own, or every one the person reads. */
function useLinkWorkgroups(page: ReturnType<typeof useDetailPage>): string[] {
  const { state, userId, detail } = page;
  return useMemo(() => {
    if (detail === null || state === null || userId === null) return [];
    if (detail.milestone.wg_id !== null) return [detail.milestone.wg_id];
    return state.readableScopes(userId).flatMap(([scope, id]) => (scope === WG ? [id] : []));
  }, [detail, state, userId]);
}

/** The summary: state with its reasons, target, responsible person and the hub's figures. */
function Summary({ detail, directory }: { readonly detail: Detail; readonly directory: Directory }) {
  const { t, locale } = useI18n();
  const { milestone, hidden } = detail;
  const { figures, target } = milestone;
  const number = (value: number) => formatNumber(value, locale);
  const reasons = reasonWords(t, milestone.reasons);
  const responsible = knownPersonName(t, directory, milestone.responsible_id) ?? t('milestone.person.unknown');
  const due = Date.parse(milestone.due_at);
  const inZone = { locale, timeZone: target.zone };
  return (
    <dl className="grid min-w-0 grid-cols-1 gap-4 text-sm sm:grid-cols-2" data-testid="milestone.summary">
      <div className="flex min-w-0 flex-col gap-1">
        <dt className="text-xs text-gray-600">{t('milestone.summary.state')}</dt>
        <dd className="flex min-w-0 flex-col gap-1">
          <MilestoneStateLabel milestone={milestone} />
          {reasons.length > 0 && (
            <span className="text-gray-700" data-testid="milestone.reasons">
              {reasons.join(' · ')}
            </span>
          )}
        </dd>
      </div>
      <div className="flex min-w-0 flex-col gap-1">
        <dt className="text-xs text-gray-600">{t('milestone.summary.target')}</dt>
        <dd className="flex min-w-0 flex-col" data-testid="milestone.target">
          <TimeLabel at={due} testId="milestone.due" />
          {/* the target as it was set: in its own zone (the time label above is in the reader's), the day alone when
              it has no time - its due time is the first instant of the next day, so the day is the instant before */}
          <span className="text-gray-700" data-testid="milestone.target.text">
            {target.time === null
              ? t('milestone.target.day', { day: exactDate(due - 1, inZone), zone: target.zone })
              : t('milestone.target.time', { time: exactTime(due, inZone), zone: target.zone })}
          </span>
        </dd>
      </div>
      <div className="flex min-w-0 flex-col gap-1">
        <dt className="text-xs text-gray-600">{t('milestone.summary.responsible')}</dt>
        <dd data-testid="milestone.responsible">{responsible}</dd>
      </div>
      <div className="flex min-w-0 flex-col gap-1">
        <dt className="text-xs text-gray-600">{t('milestone.summary.progress')}</dt>
        <dd className="flex min-w-0 flex-col" data-testid="milestone.progress">
          {/* each part with the design's meter of its count (the hub's figures, as the prototype's "Progress") */}
          <span className="flex min-w-0 flex-wrap items-center gap-x-2">
            <span data-testid="milestone.progress.prs">
              {t('milestone.progress.prs', { merged: number(figures.prs.merged), total: number(figures.prs.total) })}
            </span>
            <Meter
              value={figures.prs.merged}
              max={figures.prs.total}
              unit={t('milestone.prs.heading')}
              testId="milestone.progress.prs.meter"
            />
          </span>
          <span className="flex min-w-0 flex-wrap items-center gap-x-2">
            <span data-testid="milestone.progress.items">
              {t('milestone.progress.items', { done: number(figures.items.done), total: number(figures.items.total) })}
            </span>
            <Meter
              value={figures.items.done}
              max={figures.items.total}
              unit={t('milestone.items.heading')}
              testId="milestone.progress.items.meter"
            />
          </span>
          <span data-testid="milestone.progress.tasks">
            {t('milestone.progress.tasks', { total: number(figures.tasks.total) })}
          </span>
        </dd>
      </div>
      {(hidden.prs > 0 || hidden.tasks > 0) && (
        <p className="text-gray-700 sm:col-span-2" data-testid="milestone.hidden">
          {t('milestone.hidden', { prs: number(hidden.prs), tasks: number(hidden.tasks) })}
        </p>
      )}
    </dl>
  );
}

/** The way to the list of only what is missing of one part, with the hub's number of it. */
function MissingWay(props: { readonly part: 'prs' | 'items'; readonly total: number; readonly context: Context }) {
  const { t, locale } = useI18n();
  const { part, total, context } = props;
  return (
    <Link
      className={LINK}
      to={milestonePath(context.org, context.milestone.id, `${part}?${MISSING}=1`)}
      data-testid={`milestone.missing.${part}`}
      data-total={total}
    >
      {t(`milestone.missing.${part}.all`, { count: formatNumber(total, locale) })}
    </Link>
  );
}

/** "What is missing": the pull requests not merged and the items not done, as the hub names them (at most ten), and
 *  the ways to the lists of only these with the hub's number of them. */
function Missing({ detail, context }: { readonly detail: Detail; readonly context: Context }) {
  const { t } = useI18n();
  const { missing } = detail;
  const { missingPrs, missingItems } = detail.total;
  if (ended(detail.milestone)) return null;
  const lines = [
    ...missing.prs.map((row) => ({ key: row.pr.id, kind: 'pr' as const, row })),
    ...missing.items.map((row) => ({ key: row.item.id, kind: 'item' as const, row })),
  ].slice(0, OVERVIEW_LIMIT);
  if (lines.length === 0) return null;
  const prs = lines.filter((line) => line.kind === 'pr').length;
  const morePrs = missingPrs !== null && missingPrs > prs;
  const moreItems = missingItems !== null && missingItems > lines.length - prs;
  return (
    <section className="flex min-w-0 flex-col gap-2" data-testid="milestone.missing">
      <h2 className="font-semibold">{t('milestone.missing.heading')}</h2>
      <ul className="flex min-w-0 flex-col gap-1 text-sm" data-calm-list="" data-testid="milestone.missing.list">
        {lines.map((line) => (
          <li
            key={line.key}
            className="min-h-11 min-w-0"
            data-calm-item=""
            data-testid="milestone.missing.item"
            data-kind={line.kind}
          >
            {line.kind === 'pr'
              ? t(`milestone.missing.pr.${line.row.pr.state}`, {
                  pull: pullText(line.row) || t('milestone.pr.unavailable'),
                })
              : t('milestone.missing.item', { text: line.row.text ?? t('milestone.item.unreadable') })}
          </li>
        ))}
      </ul>
      {(morePrs || moreItems) && (
        <span className="flex min-w-0 flex-wrap gap-x-6" data-testid="milestone.missing.more">
          {morePrs && <MissingWay part="prs" total={missingPrs} context={context} />}
          {moreItems && <MissingWay part="items" total={missingItems} context={context} />}
        </span>
      )}
    </section>
  );
}

/** One of the three sections: closed until asked for (what is missing of it stands once, above, C6), at most ten
 *  rows, "Show all" beyond. */
function Section(props: {
  readonly id: 'prs' | 'tasks' | 'items';
  readonly summary: string;
  readonly hint: string;
  /** The hub's number of the rows; null: none it names. */
  readonly total: number | null;
  readonly allTo: string;
  readonly children: ReactNode;
}) {
  const { t, locale } = useI18n();
  return (
    <section className="rounded-lg border border-gray-200 bg-white px-4" data-testid={`milestone.${props.id}`}>
      <Disclosure summary={props.summary} hint={props.hint} urlKey={props.id} testId={`milestone.${props.id}.section`}>
        <div className="flex min-w-0 flex-col gap-4">
          {props.children}
          {props.total !== null && props.total > OVERVIEW_LIMIT && (
            <Link
              className={LINK}
              to={props.allTo}
              data-testid={`milestone.${props.id}.show-all`}
              data-total={props.total}
            >
              {t(`milestone.${props.id}.all`, { count: formatNumber(props.total, locale) })}
            </Link>
          )}
        </div>
      </Disclosure>
    </section>
  );
}

/** "Cancel milestone": apart from every other control, with its confirmation (C13). */
function CancelSection({ context }: { readonly context: Context }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const [open, setOpen] = useState(false);
  return (
    <section className="flex min-w-0 flex-col gap-2 border-t border-gray-200 pt-4" data-testid="milestone.cancel">
      <button
        type="button"
        className={`${DANGER} self-start`}
        onClick={() => setOpen(true)}
        data-testid="milestone.cancel.open"
      >
        {t('milestone.cancel.open')}
      </button>
      {open && (
        <ActionDialog
          title={t('milestone.cancel.title')}
          testId="milestone.cancel.dialog"
          confirmLabel={t('milestone.cancel.confirm')}
          danger
          run={() => cancelMilestone(app.tasks, context.org, context.milestone.id)}
          onDone={() => {
            setOpen(false);
            context.reload();
          }}
          onClose={() => setOpen(false)}
          errorText={(code) => <Failure code={code} testId="milestone.cancel.error" />}
        >
          <p>{t('milestone.cancel.what')}</p>
        </ActionDialog>
      )}
    </section>
  );
}

export function MilestoneScreen() {
  const { t, locale } = useI18n();
  const navigate = useNavigate();
  const page = useDetailPage(PART_LIMIT);
  const name = useMilestoneName();
  const workgroups = useLinkWorkgroups(page);
  const { org, id, read, detail, context } = page;
  const prs = useMemo(
    () => (detail === null || context === null ? [] : detail.prs.map((row) => ({ context, row }))),
    [detail, context],
  );
  const tasks = useMemo(
    () => (detail === null || context === null ? [] : detail.tasks.map((task) => ({ context, task }))),
    [detail, context],
  );
  const items = useMemo(
    () => (detail === null || context === null ? [] : detail.items.map((row) => ({ context, row }))),
    [detail, context],
  );
  const back = <BackLink to={milestonePath(org)} label={t('milestone.title')} testId="milestone.back" />;
  // a failed read is the shared error page (06-web.md section 12.6): not found and forbidden alike "not available"
  if (read.code !== null) return <LoadError code={read.code} testId="milestone.error" retry={read.reload} />;
  if (detail === null || context === null) {
    return (
      <main className={MAIN} data-testid="milestone.screen">
        {back}
        <Loading testId="milestone.loading" />
      </main>
    );
  }
  const { milestone, profile } = detail;
  const number = (value: number) => formatNumber(value, locale);
  return (
    <main className={MAIN} data-testid="milestone.screen" data-milestone={id} data-state={milestone.state}>
      <header className="flex min-w-0 flex-col gap-1">
        {back}
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
          <h1 className={`${PAGE_TITLE} mr-auto`} data-testid="milestone.title">
            <NameWithId name={name(profile)} id={milestone.id} testId="milestone.name" />
          </h1>
          {page.manage && (
            <ActionGroup
              primary={{
                id: 'edit',
                label: t('milestone.edit'),
                onSelect: () => void navigate(milestonePath(org, milestone.id, 'edit')),
                testId: 'milestone.edit',
              }}
              testId="milestone.actions"
            />
          )}
        </div>
        {profile !== null && (
          <p className="whitespace-pre-wrap break-words text-gray-800" data-testid="milestone.goal">
            {profile.goal}
          </p>
        )}
      </header>
      <Summary detail={detail} directory={context.directory} />
      <Missing detail={detail} context={context} />
      <Section
        id="prs"
        summary={t('milestone.prs.heading')}
        hint={t('milestone.progress.prs', {
          merged: number(milestone.figures.prs.merged),
          total: number(milestone.figures.prs.total),
        })}
        total={detail.total.prs}
        allTo={milestonePath(org, milestone.id, 'prs')}
      >
        {prs.length > 0 && (
          <OverviewList
            items={prs}
            getKey={prKey}
            Row={PrLine}
            label={t('milestone.prs.heading')}
            rowAttributes={prAttributes}
            testId="milestone.prs.list"
          />
        )}
        {context.change && <LinkPrForm context={context} workgroups={workgroups} />}
      </Section>
      <Section
        id="tasks"
        summary={t('milestone.tasks.heading')}
        hint={t('milestone.progress.tasks', { total: number(milestone.figures.tasks.total) })}
        total={detail.total.tasks}
        allTo={milestonePath(org, milestone.id, 'tasks')}
      >
        {tasks.length > 0 && (
          <OverviewList
            items={tasks}
            getKey={taskKey}
            Row={TaskLine}
            label={t('milestone.tasks.heading')}
            rowAttributes={taskAttributes}
            testId="milestone.tasks.list"
          />
        )}
        {context.change && <LinkTaskForm context={context} />}
      </Section>
      <Section
        id="items"
        summary={t('milestone.items.heading')}
        hint={t('milestone.progress.items', {
          done: number(milestone.figures.items.done),
          total: number(milestone.figures.items.total),
        })}
        total={detail.total.items}
        allTo={milestonePath(org, milestone.id, 'items')}
      >
        {items.length > 0 && (
          <OverviewList
            items={items}
            getKey={itemKey}
            Row={ItemLine}
            label={t('milestone.items.heading')}
            rowAttributes={itemAttributes}
            testId="milestone.items.list"
          />
        )}
        {context.change && <AddItemForm context={context} />}
      </Section>
      {page.manage && !ended(milestone) && <CancelSection context={context} />}
    </main>
  );
}

// --- the full lists of the three sections ---

type Part = 'prs' | 'tasks' | 'items';

/** The filter "only what is missing" of the lists of the pull requests and of the checklist (`?missing=1`). */
const MISSING = 'missing';
const NO_FILTERS: readonly FilterDef[] = [];

const prId = (row: PrRow): string => row.pr.id;
const taskId = (row: MilestoneTask): string => row.id;
const itemId = (row: ItemRow): string => row.item.id;

/** The list of one part, read page by page once the milestone is known, and again with every new answer of it (after a
 *  change and a reconnect). */
function usePart<T>(
  detail: Detail | null,
  read: (milestone: Pick<Milestone, 'id' | 'wg_id'>, cursor: string | null) => Promise<PartPage<T>>,
  id: (row: T) => string,
) {
  const milestone = detail?.milestone.id ?? null;
  const wg = detail?.milestone.wg_id ?? null;
  const load = useCallback(
    // read only while the milestone is known (`active` below)
    (cursor: string | null) => read({ id: milestone!, wg_id: wg }, cursor),
    [read, milestone, wg],
  );
  return usePagedList(load, id, detail, detail !== null);
}

/** The page of one part: what all three share, and the list as its caller reads it. */
function usePartPage(part: Part) {
  const { t } = useI18n();
  // the milestone's name, state and rights; the rows are the list's own read
  const page = useDetailPage(1);
  const [value] = useQueryParam(MISSING);
  const filters = useMemo<readonly FilterDef[]>(
    () =>
      part === 'tasks'
        ? NO_FILTERS
        : [
            {
              key: MISSING,
              label: t('milestone.filter.missing'),
              options: [{ value: '1', label: t(`milestone.filter.missing.${part}`) }],
            },
          ],
    [part, t],
  );
  return { ...page, filters, missing: part !== 'tasks' && value === '1' };
}

/** The full list of one part of the milestone of the address. */
function PartList<T, R>({
  part,
  page,
  list,
  form,
  rows,
}: {
  readonly part: Part;
  readonly page: ReturnType<typeof usePartPage>;
  readonly list: ReturnType<typeof usePagedList<T>>;
  /** What a contributor adds to the list with. */
  readonly form: (context: Context) => ReactNode;
  readonly rows: Pick<FullListPageProps<R>, 'listId' | 'getKey' | 'Row' | 'rowAttributes'> & {
    readonly item: (context: Context, row: T) => R;
    readonly text: (item: R) => string;
    readonly orders: Pick<ListOrders<R>, 'given' | 'back'>;
  };
}) {
  const { t } = useI18n();
  const name = useMilestoneName();
  const { org, id, read, detail, context } = page;
  const { item, orders, ...shown } = rows;
  const ready = detail !== null && context !== null && list.rows !== null;
  const items = ready ? list.rows.map((row) => item(context, row)) : [];
  const sorts = useListSorts(items, shown.getKey, { ...orders, name: shown.text }, list.paging);
  // the first page of the list decides like the milestone's own read: a failure of either is the shared error page
  const code = read.code ?? (list.rows === null ? list.code : null);
  if (code !== null) return <LoadError code={code} testId={`milestone.${part}.page.error`} retry={read.reload} />;
  return (
    <FullListPage<R>
      {...shown}
      searchLabel={t(`milestone.${part}.search`)}
      searchPlaceholder={t(`milestone.${part}.search`)}
      sorts={sorts}
      title={t(`milestone.${part}.heading`)}
      back={{ to: milestonePath(org, id), label: name(detail?.profile ?? null) }}
      items={items}
      ready={ready}
      filters={page.filters}
      filteredByHub={page.missing}
      hasMore={list.more}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      intro={
        <>
          {detail !== null && (
            <MilestoneStateLabel milestone={detail.milestone} testId={`milestone.${part}.page.state`} />
          )}
          {context?.change === true && form(context)}
          {list.code !== null && <Failure code={list.code} testId={`milestone.${part}.page.more-error`} />}
        </>
      }
      empty={
        ready ? (
          <p className="text-gray-600" data-testid={`milestone.${part}.page.empty`}>
            {t(page.missing ? `milestone.${part}.empty.missing` : `milestone.${part}.empty`)}
          </p>
        ) : (
          <Loading testId={`milestone.${part}.page.loading`} />
        )
      }
      testId={`milestone.${part}.page`}
    />
  );
}

const PR_ROWS = {
  listId: 'milestone.prs',
  getKey: prKey,
  Row: PrLine,
  rowAttributes: prAttributes,
  text: (item: PrItem) => pullText(item.row),
  item: (context: Context, row: PrRow): PrItem => ({ context, row }),
} as const;
const TASK_ROWS = {
  listId: 'milestone.tasks',
  getKey: taskKey,
  Row: TaskLine,
  rowAttributes: taskAttributes,
  item: (context: Context, task: MilestoneTask): TaskItem => ({ context, task }),
} as const;
const ITEM_ROWS = {
  listId: 'milestone.items',
  getKey: itemKey,
  Row: ItemLine,
  rowAttributes: itemAttributes,
  text: (item: ChecklistItem) => item.row.text ?? '',
  item: (context: Context, row: ItemRow): ChecklistItem => ({ context, row }),
} as const;

export function MilestonePrsScreen() {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const page = usePartPage('prs');
  const workgroups = useLinkWorkgroups(page);
  const { org, missing } = page;
  const read = useCallback(
    (milestone: Pick<Milestone, 'id'>, cursor: string | null) =>
      listPrs(app.tasks, org, milestone.id, { missing, cursor }),
    [app, org, missing],
  );
  return (
    <PartList<PrRow, PrItem>
      part="prs"
      page={page}
      list={usePart(page.detail, read, prId)}
      form={(context) => <LinkPrForm context={context} workgroups={workgroups} />}
      rows={{ ...PR_ROWS, orders: { given: { label: t('milestone.sort.unmerged') } } }}
    />
  );
}

const NO_TASKS: readonly MilestoneTask[] = [];

export function MilestoneTasksScreen() {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const page = usePartPage('tasks');
  const { org } = page;
  const read = useCallback(
    (milestone: Pick<Milestone, 'id'>, cursor: string | null) => listTasks(app.tasks, org, milestone.id, { cursor }),
    [app, org],
  );
  const list = usePart(page.detail, read, taskId);
  const linked = list.rows ?? NO_TASKS;
  // a row reads its task when it is shown; the search and the order by name need the title of every task
  const [query] = useQueryParam(SEARCH_KEY);
  const [sort] = useQueryParam(SORT_KEY);
  const whole = query.trim() !== '' || sort === 'name';
  useEffect(() => {
    if (whole) for (const { task_id: task } of linked) void readLinkedTask(app, task);
  }, [app, whole, linked]);
  const known = useStore(
    useMemo(() => selectTaskRows(linked.map((task) => task.task_id)), [linked]),
    app.store,
  );
  const name = useTaskNames(org, known, whole);
  const named = useMemo(() => new Map(known.map((row) => [row.task_id, row])), [known]);
  const text = ({ task }: TaskItem): string => {
    const row = named.get(task.task_id);
    return row === undefined ? '' : name(row);
  };
  return (
    <PartList<MilestoneTask, TaskItem>
      part="tasks"
      page={page}
      list={list}
      form={(context) => <LinkTaskForm context={context} />}
      rows={{
        ...TASK_ROWS,
        text,
        orders: { given: { label: t('calm.list.sort.oldest') }, back: { label: t('calm.list.sort.newest') } },
      }}
    />
  );
}

export function MilestoneItemsScreen() {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const page = usePartPage('items');
  const { org, missing } = page;
  const read = useCallback(
    (milestone: Pick<Milestone, 'id' | 'wg_id'>, cursor: string | null) =>
      listItems(app.tasks, org, milestone, { missing, cursor }),
    [app, org, missing],
  );
  return (
    <PartList<ItemRow, ChecklistItem>
      part="items"
      page={page}
      list={usePart(page.detail, read, itemId)}
      form={(context) => <AddItemForm context={context} />}
      rows={{ ...ITEM_ROWS, orders: { given: { label: t('milestone.sort.position') } } }}
    />
  );
}
