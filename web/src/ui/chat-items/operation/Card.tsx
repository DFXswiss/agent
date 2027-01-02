// The operation card (06-web.md sections 5.2 and 5.4), shared by the chat items `operation.params` /
// `operation.result` and the Operations tab: type, live state badge (from the `operation` frames), "Triggered by
// <name>" for the person whose instruction it followed from (`triggered_by`, ADR-083), a short subject from the
// decrypted parameters, the result links and values (PR URL, commit SHA, comment URL, branch, subagent session, issue,
// login), "Renamed by session" for `task.set_title`, on the Operations tab a test run's summary with "Open log"
// (`test.run`, ADR-080; in the conversation the run's own card shows it, rule E-61, ADR-642 section 3), the
// error code with the device's sentence of a failed operation (it names the one next step, e.g. when a rule of the
// GitHub account refuses a commit; plain React text from the verified result), and "Duplicate of …" linking the
// original. Listed issues and pull requests show number (linked), title,
// state and labels; a read issue shows its text and its comments. A card shows the first ten of them and, with more,
// "Show all" to their list page (`resultLink`, `screens/task/ResultScreen.tsx`); ten labels of an entry, all of them on
// that page as well ("All labels"), since not every reader of the task may read the entry at GitHub. The list page lies
// below the address its reader reads the task at (`task-pages.ts`). Text from GitHub is untrusted: it is only
// rendered as React text (never as HTML or Markdown), links are https only (`httpsUrl`, and bare URLs in an issue's
// text and comments through `LinkedText` with `HTTPS_ONLY`). Bare URLs of the subject follow the chat's link rules. Unverifiable parameters or
// results are shown as such with their code, never as content.
import { createContext, useContext, useEffect, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { exactTime } from '../../../core/calm/time';
import { LINK_REL } from '../../../core/chat/links';
import { runFailed, type TestRunResult } from '../../../core/chat/testrun';
import { parseTime } from '../../../core/encoding/time';
import { localTimeZone } from '../../../core/i18n';
import { ensureOperations, loadOperation } from '../../../core/operations/load';
import { goneParts } from '../../../core/operations/parts';
import {
  type Fact,
  ISSUE_VALUES,
  type IssueComment,
  type IssueContent,
  type ListEntry,
  type Listing,
  type OperationView,
  STOP_VALUES,
  selectOperation,
} from '../../../core/operations/view';
import { useStore } from '../../hooks/useStore';
import { OpenLog } from '../../logs/LogView';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import type { RingKind } from '../../calm/ring';
import { StateLabel } from '../../calm/StateLabel';
import { useSummaryText } from '../test.run';
import { TriggeredBy } from '../../task-tabs/people';
import { HTTPS_ONLY, LinkedText } from '../../task-tabs/chat/LinkedText';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useTaskPages } from '../../task-pages';
import { useKeyedText } from '../../work/TaskName';
import '../../../core/i18n/lazy/operations';
import '../../../core/i18n/lazy/testrun';

/** The task a succeeded `person.request` captured (its verified result), else '' (no task). */
export function capturedTask(view: OperationView): string {
  if (view.type !== 'person.request' || view.result.status !== 'verified') return '';
  const id = view.result.value.result?.task_id;
  return typeof id === 'string' ? id : '';
}

export const KNOWN_TYPES: ReadonlySet<string> = new Set([
  'github.list_repositories',
  'github.checkout',
  'github.get_pull_request',
  'github.create_branch',
  'github.commit',
  'github.push',
  'github.create_pull_request',
  'github.comment',
  'github.list_issues',
  'github.get_issue',
  'github.create_issue',
  'github.update_issue',
  'github.update_pull_request',
  'github.list_pull_requests',
  'github.request_connection',
  'subagent.request',
  'subagent.instruct',
  'subagent.stop',
  'task.set_title',
  'human.question',
  'human.approval',
  'workvm.request',
  'workvm.release',
  'test.run',
  'browser.open',
  'browser.close',
  'mac.request',
  'mac.release',
]);

/** The ring of an operation's state (the design's ring and word); a state that waits (received, accepted) has the idle
 *  ring. */
export const STATE_RING: Readonly<Record<string, RingKind>> = {
  succeeded: 'done',
  executing: 'work',
  failed: 'bad',
  rejected: 'bad',
  denied: 'bad',
  expired: 'cancel',
  duplicate: 'cancel',
};

/** The label of an operation type (the raw type for types this client does not know). */
export function useTypeLabel(): (type: string) => string {
  const { t } = useI18n();
  return (type) => (KNOWN_TYPES.has(type) ? t(`operations.type.${type}`) : type);
}

export function StateBadge({ state }: { readonly state: string }) {
  const { t } = useI18n();
  return (
    <StateLabel
      label={t(`operations.state.${state}`)}
      ring={STATE_RING[state] ?? 'idle'}
      code={state}
      testId="operation.state"
    />
  );
}

/** The operations tab of a task with one operation opened. */
export const operationLink = (org: string, task: string, operation: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}?tab=operations&op=${encodeURIComponent(operation)}`;

/** The list page of what one operation answered with, below the task's address `pages`: its issues, pull requests or
 *  comments. */
export const resultLink = (pages: string, operation: string): string =>
  `${pages}/operations/${encodeURIComponent(operation)}/result`;

/** The list page of the shown result: a card names it for its entries; on that page it is the page itself (''). */
export const ResultAddress = createContext('');

export function FactItem({ fact, org }: { readonly fact: Fact; readonly org: string }) {
  const { t } = useI18n();
  const label = t(`operations.fact.${fact.label}`);
  const short = fact.label === 'commit' ? fact.text.slice(0, 12) : fact.text;
  let value;
  if (fact.href !== undefined)
    value = (
      <a className="text-blue-800 underline" href={fact.href} target="_blank" rel={LINK_REL}>
        {short}
      </a>
    );
  else if (fact.session !== undefined)
    value = (
      <Link
        className="text-blue-800 underline"
        to={`/o/${encodeURIComponent(org)}/s/${encodeURIComponent(fact.session)}`}
      >
        {short.slice(0, 8)}
      </Link>
    );
  else if ((fact.label === 'state' || fact.label === 'state_reason') && ISSUE_VALUES.has(fact.text))
    value = <span>{t(`operations.value.${fact.text}`)}</span>;
  else if (fact.label === 'stop_state' && STOP_VALUES.has(fact.text))
    value = <span>{t(`operations.value.${fact.text}`)}</span>;
  else value = <span className={fact.label === 'commit' ? 'font-mono' : ''}>{short}</span>;
  return (
    <li data-testid="operation.fact" data-label={fact.label} title={fact.text}>
      {label}: {value}
    </li>
  );
}

function IssueNumber({ entry }: { readonly entry: ListEntry }) {
  return entry.href === undefined ? (
    <span>#{entry.number}</span>
  ) : (
    <a className="text-blue-800 underline" href={entry.href} target="_blank" rel={LINK_REL}>
      #{entry.number}
    </a>
  );
}

/** Number, title, state (closed, draft) and the first ten labels of an issue or pull request. */
function EntryHead({ entry }: { readonly entry: ListEntry }) {
  const { t } = useI18n();
  return (
    <>
      <IssueNumber entry={entry} /> <span data-testid="operation.entry.title">{entry.title}</span>
      {entry.state === 'closed' && (
        <span className="ml-1 rounded bg-gray-200 px-1 text-xs text-gray-800" data-testid="operation.entry.state">
          {t('operations.value.closed')}
        </span>
      )}
      {entry.draft && (
        <span className="ml-1 rounded bg-gray-200 px-1 text-xs text-gray-800" data-testid="operation.entry.draft">
          {t('operations.draft')}
        </span>
      )}
      {entry.labels.slice(0, OVERVIEW_LIMIT).map((label) => (
        <span key={label} className="ml-1">
          <LabelRow item={label} />
        </span>
      ))}
      <AllLabels entry={entry} className="ml-1 text-xs text-blue-800 underline" />
    </>
  );
}

/** A label of an issue or pull request. */
export function LabelRow({ item: label }: RowProps<string>) {
  return (
    <span className="rounded bg-indigo-50 px-1 text-xs text-indigo-900" data-testid="operation.entry.label">
      {label}
    </span>
  );
}

/** "All labels" of an entry with more than ten: they stand on the list page of the result (`?labels=<number>`). */
export function AllLabels({ entry, className }: { readonly entry: ListEntry; readonly className: string }) {
  const { t } = useI18n();
  const address = useContext(ResultAddress);
  if (entry.labels.length <= OVERVIEW_LIMIT) return null;
  return (
    <Link
      className={className}
      to={`${address}?labels=${entry.number}`}
      aria-label={t('operations.labels.all-named', { number: entry.number })}
      data-testid="operation.entry.labels-all"
    >
      {t('operations.labels.all')}
    </Link>
  );
}

export const labelKey = (label: string): string => label;
export const entryKey = (entry: ListEntry): string => String(entry.number);
export const commentKey = (comment: IssueComment): string => comment.id;

/** A listed issue or pull request. */
export function EntryRow({ item: entry }: RowProps<ListEntry>) {
  return (
    <div className="break-words" data-testid="operation.entry" data-number={entry.number}>
      <EntryHead entry={entry} />
      {entry.author !== null && <span className="ml-1 text-xs text-gray-600">{entry.author}</span>}
    </div>
  );
}

/** A comment of a read issue. */
export function CommentRow({ item: comment }: RowProps<IssueComment>) {
  return (
    <div data-testid="operation.issue.comment">
      <p className="text-xs text-gray-600">
        {comment.author ?? '?'}
        {comment.createdAt !== null && (
          <time className="ml-1" dateTime={comment.createdAt}>
            {comment.createdAt.slice(0, 10)}
          </time>
        )}
      </p>
      <p className="whitespace-pre-wrap break-words" data-testid="operation.issue.comment.body">
        <LinkedText text={comment.body} schemes={HTTPS_ONLY} />
      </p>
    </div>
  );
}

/** What a listing leaves out: a further page at GitHub, content over the size limit. */
export function ListingNotes({ listing }: { readonly listing: Listing }) {
  const { t } = useI18n();
  return (
    <>
      {listing.nextPage !== null && (
        <p className="text-xs text-gray-600" data-testid="operation.listing.next">
          {t('operations.listing.next', { page: listing.nextPage })}
        </p>
      )}
      {listing.truncated && (
        <p className="text-xs text-gray-600" data-testid="operation.truncated">
          {t('operations.truncated')}
        </p>
      )}
    </>
  );
}

/** What the comments of a read issue leave out, as `ListingNotes`. */
export function CommentNotes({ issue }: { readonly issue: IssueContent }) {
  const { t } = useI18n();
  return (
    <>
      {issue.commentsNextPage !== null && (
        <p className="text-xs text-gray-600" data-testid="operation.issue.next">
          {t('operations.issue.next', { page: issue.commentsNextPage })}
        </p>
      )}
      {issue.truncated && (
        <p className="text-xs text-gray-600" data-testid="operation.truncated">
          {t('operations.truncated')}
        </p>
      )}
    </>
  );
}

function ListingView({ listing, all }: { readonly listing: Listing; readonly all: string }) {
  const { t } = useI18n();
  return (
    <div className="flex flex-col gap-1 text-sm" data-testid="operation.listing" data-kind={listing.kind}>
      {listing.entries.length === 0 ? (
        <p className="text-gray-600" data-testid="operation.listing.empty">
          {t(`operations.listing.empty.${listing.kind}`)}
        </p>
      ) : (
        <Overview
          total={null}
          more={listing.entries.length > OVERVIEW_LIMIT}
          allTo={all}
          testId="operation.listing"
          inner
        >
          <OverviewList<ListEntry>
            items={listing.entries}
            getKey={entryKey}
            Row={EntryRow}
            label={t(`operations.fact.${listing.kind}`)}
            framed={false}
            testId="operation.listing.list"
          />
        </Overview>
      )}
      <ListingNotes listing={listing} />
    </div>
  );
}

function IssueView({ issue, all }: { readonly issue: IssueContent; readonly all: string }) {
  const { t } = useI18n();
  return (
    <div className="flex flex-col gap-1 text-sm" data-testid="operation.issue" data-number={issue.number}>
      <p className="break-words">
        <EntryHead entry={issue} />
      </p>
      <p className="text-xs text-gray-600">
        {issue.author !== null && <span data-testid="operation.issue.author">{issue.author}</span>}
        {issue.stateReason !== null && (
          <span className="ml-1" data-testid="operation.issue.reason">
            ({t(`operations.value.${issue.stateReason}`)})
          </span>
        )}
        {issue.pullRequest && (
          <span className="ml-1" data-testid="operation.issue.pull-request">
            {t('operations.issue.pull-request')}
          </span>
        )}
      </p>
      {issue.body !== null && issue.body !== '' && (
        <p
          className="max-h-64 overflow-y-auto whitespace-pre-wrap break-words rounded bg-gray-50 p-2"
          data-testid="operation.issue.body"
        >
          <LinkedText text={issue.body} schemes={HTTPS_ONLY} />
        </p>
      )}
      <p className="text-xs text-gray-600" data-testid="operation.issue.comments-count">
        {t('operations.issue.comments', { shown: issue.comments.length, total: issue.commentsTotal ?? '?' })}
      </p>
      {issue.comments.length > 0 && (
        <Overview total={null} more={issue.comments.length > OVERVIEW_LIMIT} allTo={all} testId="operation.issue" inner>
          <OverviewList<IssueComment>
            items={issue.comments}
            getKey={commentKey}
            Row={CommentRow}
            label={t('operations.comments.label')}
            framed={false}
            testId="operation.issue.comments"
          />
        </Overview>
      )}
      <CommentNotes issue={issue} />
    </div>
  );
}

/** "Tests: 3 failed" (or the state without a summary) and the button of the run's log. */
export function TestRunLine({
  run,
  wg,
  task,
}: {
  readonly run: TestRunResult;
  readonly wg: string;
  readonly task: string;
}) {
  const { t } = useI18n();
  const summary = useSummaryText()(run.summary);
  return (
    <div
      className="flex flex-wrap items-center gap-x-2 text-sm"
      data-testid="operation.test-run"
      data-state={run.state}
      data-failed={runFailed(run)}
    >
      <span data-testid="operation.test-run.summary">{summary ?? t(`testrun.state.${run.state}`)}</span>
      {run.log !== null && <OpenLog source={{ wg, task, ref: run.run_id, log: run.log }} label={t('testrun.log')} />}
    </div>
  );
}

/** The sentence about the contents of an operation the hub's retention removed, with the time it did (ADR-3022 point 7);
 *  null when none is missing for that reason. */
export function useGoneText(view: OperationView): { readonly which: string; readonly text: string } | null {
  const { t, locale } = useI18n();
  const gone = goneParts(view);
  if (gone === null) return null;
  const time = exactTime(parseTime(gone.at), { locale, timeZone: localTimeZone() });
  return { which: gone.which, text: t(`operations.expired.${gone.which}`, { time }) };
}

export function CardBody({
  view,
  org,
  wg,
  task,
  run = true,
}: {
  readonly view: OperationView;
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  /** The line of a `test.run` operation's run: false in the conversation, where the run's own card shows it with its
   *  log (rule E-61, ADR-642); the tab "Operations" keeps it. */
  readonly run?: boolean;
}) {
  const { t, error } = useI18n();
  const typeLabel = useTypeLabel();
  const renamed = view.type === 'task.set_title';
  // the one task a card names - the task a person request captured (ADR-351) - by its key before its title while work
  // management is on and the store holds its row (ADR-906 section 2; WM-06); the subject as before otherwise
  const subject = useKeyedText(capturedTask(view), view.subject ?? '');
  const all = resultLink(useTaskPages(org, task), view.id);
  const gone = useGoneText(view);
  return (
    <div
      className="flex flex-col gap-1"
      data-testid="operation.card"
      data-operation={view.id}
      data-type={view.type}
      data-state={view.state}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium" data-testid="operation.type">
          {typeLabel(view.type)}
        </span>
        <StateBadge state={view.state} />
        {renamed && (
          <span className="text-xs text-gray-600" data-testid="operation.renamed">
            {t('operations.renamed')}
          </span>
        )}
        <TriggeredBy org={org} user={view.row?.triggered_by} testId="operation.triggered-by" />
      </div>
      {view.subject !== null && (
        <p className="break-all text-sm" data-testid="operation.subject">
          <LinkedText text={subject} />
        </p>
      )}
      {view.facts.length > 0 && (
        <ul className="flex flex-col text-sm" data-testid="operation.facts">
          {view.facts.map((fact) => (
            <FactItem key={`${fact.label} ${fact.text}`} fact={fact} org={org} />
          ))}
        </ul>
      )}
      {run && view.testRun !== null && <TestRunLine run={view.testRun} wg={wg} task={task} />}
      <ResultAddress.Provider value={all}>
        {view.listing !== null && <ListingView listing={view.listing} all={all} />}
        {view.issue !== null && <IssueView issue={view.issue} all={all} />}
      </ResultAddress.Provider>
      {view.duplicateOf !== null && (
        <Link
          className="text-sm text-blue-800 underline"
          to={operationLink(org, task, view.duplicateOf)}
          data-testid="operation.duplicate-of"
        >
          {t('operations.duplicate-of', { id: view.duplicateOf.slice(0, 8) })}
        </Link>
      )}
      {view.errorCode !== null && (
        <p className="text-sm text-red-800" data-testid="operation.error" data-code={view.errorCode}>
          {t('operations.error', { reason: error(view.errorCode).title })}
        </p>
      )}
      {view.errorCode !== null && view.errorMessage !== null && (
        <p className="break-words text-sm text-red-800" data-testid="operation.error.message">
          {view.errorMessage}
        </p>
      )}
      {view.params.status === 'unverifiable' && (
        <p className="text-sm text-gray-500" data-testid="operation.params.unverifiable">
          {t('operations.params.unverifiable', { code: view.params.code })}
        </p>
      )}
      {view.result.status === 'unverifiable' && (
        <p className="text-sm text-gray-500" data-testid="operation.result.unverifiable">
          {t('operations.result.unverifiable', { code: view.result.code })}
        </p>
      )}
      {gone !== null && (
        <p className="text-sm text-gray-500" data-testid="operation.expired" data-parts={gone.which}>
          {gone.text}
        </p>
      )}
    </div>
  );
}

/** The live view of `operation` in workgroup `wg`: the task's list once per live round, the operation by ID if needed. */
export function useOperationView(wg: string, task: string, operation: string): OperationView {
  const { app } = useAppEnv();
  const view = useStore(
    useMemo(() => selectOperation(wg, operation), [wg, operation]),
    app.store,
  );
  const round = useStore((state) => state.operations.round, app.store);
  // the task's list once per live round (lost frames); an operation beyond its first page by ID
  useEffect(() => {
    ensureOperations(app.tasks, task)
      .then(() => app.store.getState().operations.rows[operation] ?? loadOperation(app.tasks, operation))
      .catch(() => undefined);
  }, [app, task, operation, round]);
  return view;
}

/** The card of `operation` in workgroup `wg` with its live row (module comment). */
export function OperationCard({
  org,
  wg,
  task,
  operation,
}: {
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  readonly operation: string;
}) {
  const { t } = useI18n();
  const view = useOperationView(wg, task, operation);
  return (
    // a line of the timeline (the type with the state ring, then its facts), no box (the DFX Work design)
    <div className="flex flex-col gap-1 text-sm">
      <CardBody view={view} org={org} wg={wg} task={task} run={false} />
      <Link
        className="inline-flex min-h-11 items-center self-start text-xs font-medium text-blue-800 hover:underline md:min-h-8"
        to={operationLink(org, task, operation)}
        data-testid="operation.open"
      >
        {t('operations.open')}
      </Link>
    </div>
  );
}
