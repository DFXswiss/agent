// One linked pull request (KOR-48, ADR-084; the workgroup's "Pull requests" pages and the task's tab), a calm row
// (ADR-796, calm pages WP-6): what a person needs to see at once on two short lines, the rest behind "Details".
//
// The first line: the state in words with its tone (open, draft, merged, closed - for a link the hub knows as merged or
// closed its outcome, without a device read, contracts/changes/PR-LINKS.md - or what keeps it from being known: being
// read, not readable, a failed read in three words with its reason in "Details"), for an open one the conflict state ("Conflict", "Being checked" –
// never "No conflict" before GitHub computed it – or "No conflict"), the pull request `owner/name#n` as the link to
// GitHub (https only; "details unavailable" for a link whose body is missing or does not open) and its title, and the
// actions (`ActionGroup`, C13):
//
// - "Fix conflicts" only for a conflict of a pull request in the same repository and only for users who may write
//   prompts to the task; a fork's pull request says that the button is not available there;
// - "Check again" (reads the state once more) in the quiet menu, and "Unlink" for a link a person made (users with
//   write access to the workgroup) apart in it, in the danger tone.
//
// The second line: the task it is linked to (the workgroup's pages) with "Details" right beside it (on a phone one line
// for both; the auto-merge line there says the state alone and Details the whole sentence), its responsible person and its age (`Person.tsx`,
// PR-AGE-RESPONSIBLE: "Older than 24 h" where the hub says so), the hub's reader of the repository when it is not
// `ok` (`ReaderLine`: throttled by GitHub until a time, or without the hub's GitHub App - the row is its last read,
// REVIEW.md E-88), the migration check in one sentence (HOT-54, ADR-386:
// the commit status `agent/migrations` of the head from the hub's row - "Not mergeable" while it fails, else passed or
// running), the task's newest review verdict with its head (marked when the head has moved on since), the auto-merge
// line as the hub decided it (ADR-695, `AutoMerge.tsx`), the one-line conflict auto-fix state as the hub decided it
// (ADR-1088, `AutoFix.tsx`).
//
// "Details" (C6, closed until asked for): which GitHub account opened it ("Opened by <login>": the task owner's own
// account or a company account, ADR-113, ADR-636), the responsible person by hand and the auto-merge settings for
// writers, a blocked conflict auto-fix's reason and step and its switch for writers, and "Who worked on it" (ADR-650,
// `Involved`).
//
// What asks for a step stays in sight below the lines: "Conflicts fixed, branch updated" with the merge commit, the
// sentence for a fork, "Connect GitHub" right in the row for a read refused with `github_not_connected` (E-05, then it
// reads again), and the feedback of an action. A read the hub cannot answer says why in the hub's words (`useFailure`:
// a repository it does not keep, no row yet, GitHub's refusal of its App; `hubState.HUB_CODES`).
//
// On the tab "Pull requests" while the task at a glance shows its pull requests as cards above the rows, a row of a pull
// request a card lists leaves out its state word and its conflict state, whose one place is then the card
// (`GlanceListed`, 06-web.md sections 5.1e and 5.6);
// "Fix conflicts" and everything else of the row stay.
//
// In the lists (`table`: the workgroup's pages and the task's tab "Pull requests") the same parts stand in the columns
// of the design's card table under `PullHead` (the prototype's `pullTable`): the pull request – its title the row's
// target that opens the content of "Details" in the one dialog (`Sheet`, the prototype's `pullDialog`) – and what
// asks for a step, "State" (with the auto-merge and auto-fix lines), "Checks" (the reader, the migration check, the
// verdict), "Task", "Author" (the GitHub account that opened it) with the responsible person, "Updated" (the time the
// link knows: opened or linked, the hub sends no time of a later change) and every action – "Fix conflicts", "Check
// again", "Unlink" in the danger tone – in the row's menu (`RowMenu`); the deep link keeps the two lines.
//
// Text from GitHub (the title, the branch) is untrusted and only ever rendered as text. The lines wrap on a phone.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { pullLabel, type PullRef } from '../../core/pulls/address';
import { fixConflicts } from '../../core/pulls/fix';
import { linkErrorCode, refreshCounts, unlinkPull } from '../../core/pulls/links';
import { checkPulls } from '../../core/pulls/status';
import { type Verdict, verdictApplies } from '../../core/pulls/verdict';
import { formatClock, localTimeZone } from '../../core/i18n';
import type { HubReader, MigrationStatus } from '../../core/pulls/checks';
import { HUB_CODES } from '../../core/pulls/hubState';
import { canFix, endedOf, type PullDisplay, stateOf } from '../../core/pulls/view';
import { lastState, type PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import { type Action as RowAction, ActionGroup } from '../calm/ActionGroup';
import { Disclosure } from '../calm/Disclosure';
import { RowMenu } from '../calm/RowMenu';
import { Sheet } from '../responsive/Sheet';
import { StateLabel } from '../calm/StateLabel';
import type { Tone } from '../calm/tone';
import { useI18n } from '../i18n';
import { GithubConnect } from '../settings/sections/github/Connect';
import { useGlanceLists } from '../screens/task/glance/context';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { useNow } from '../countdown/useNow';
import { AutoFixBlock } from './AutoFix';
import { AutoMergeBlock } from './AutoMerge';
import { usePull, useTaskTitle } from './hooks';
import { useKeyedText } from '../work/TaskName';
import { Involved } from './Involved';
import { LINK } from './look';
import { MergeObligation } from './Obligation';
import { AgeLine, PersonChange, PersonLine } from './Person';

/** The tone of a state word: what is fine is green, what needs a person red, what is not known yet neutral. */
const STATE_TONE: Readonly<Record<string, Tone>> = {
  open: 'neutral',
  draft: 'neutral',
  merged: 'good',
  closed: 'neutral',
  checking: 'busy',
  failed: 'bad',
  missing: 'warn',
};

const CONFLICT_TONE: Readonly<Record<string, Tone>> = { conflict: 'bad', checking: 'warn', clean: 'good' };

/** The state words the card of the task at a glance says of a pull request it lists (`GlancePulls.tsx`). */
const GLANCE_STATES = new Set(['open', 'draft', 'merged', 'closed']);

type Action = { kind: 'idle' } | { kind: 'busy' } | { kind: 'sent' } | { kind: 'error'; code: string };

function TaskLink({ org, task }: { readonly org: string; readonly task: string }) {
  const { t } = useI18n();
  const title = useTaskTitle(task);
  const text =
    title.status === 'verified'
      ? title.text
      : title.status === 'missing'
        ? t('pulls.task.loading')
        : t('pulls.task.unverifiable', { code: title.code });
  // work management on: the task's key before its title (ADR-906 section 2; WM-06)
  const named = useKeyedText(task, text);
  return (
    <Link
      // one line: a long title is cut, the whole stands on the task's page; on a phone it leaves room for "Details"
      // beside it (5.5rem: its toggle and the gap)
      className="relative z-[1] inline-flex min-h-11 min-w-0 max-w-full items-center text-blue-800 underline max-sm:max-w-[calc(100%-5.5rem)] sm:-my-3"
      to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`}
      data-testid="pulls.task"
    >
      <span className="min-w-0 truncate">{t('pulls.task', { title: named })}</span>
    </Link>
  );
}

/** The words of a failed read: a failure of the hub's state (`hubState.HUB_CODES`) in the hub's words
 * (`pulls.hub.<code>`: what the hub can and cannot read), every other code as a request failure or from the error
 * catalog (`useReason`). */
function useFailure(): (code: string) => string {
  const { t } = useI18n();
  const reason = useReason();
  return (code) => (HUB_CODES.includes(code) ? t(`pulls.hub.${code}`) : reason(code));
}

/** The migration check in one sentence on the row's second line (module comment): the commit status
 * `agent/migrations` of the head - "not mergeable" while it fails, else passed or running. */
function MigrationSummary({ status }: { readonly status: MigrationStatus }) {
  const { t } = useI18n();
  return status === 'failed' ? (
    <span data-testid="pulls.migrations.summary" data-status={status}>
      <StateLabel label={t('pulls.migrations.blocked')} tone="bad" code="blocked" testId="pulls.migrations.state" />
    </span>
  ) : (
    <span data-testid="pulls.migrations.summary" data-status={status}>
      {t(`pulls.migrations.${status}`)}
    </span>
  );
}

/** The hub's reader of the repository when it is not `ok`, in one sentence on the row's second line (module comment):
 * `throttled` with the time GitHub's budget returns, `not_configured`; the row is the hub's last read. */
function ReaderLine({ reader }: { readonly reader: HubReader }) {
  const { t, locale } = useI18n();
  // read once: it only decides whether the time needs its date
  const now = useNow(false);
  const at = reader.state === 'throttled' && reader.reset_at !== null ? Date.parse(reader.reset_at) : Number.NaN;
  const words = Number.isNaN(at)
    ? t(`pulls.reader.${reader.state}`)
    : t('pulls.reader.throttled_until', {
        time: formatClock(at, { locale, timeZone: localTimeZone(), now }),
      });
  return (
    <span data-testid="pulls.reader" data-reader={reader.state}>
      {words}
    </span>
  );
}

/** The review verdict of the task on the pull request, and whether it was given on the head GitHub reports now. */
function VerdictLine({ verdict, applies }: { readonly verdict: Verdict; readonly applies: boolean | null }) {
  const { t } = useI18n();
  return (
    <span
      className="inline-flex min-w-0 flex-wrap items-center gap-x-2"
      data-testid="pulls.verdict"
      data-outcome={verdict.outcome}
      data-head={verdict.head}
      data-applies={applies === null ? '' : applies ? 'yes' : 'no'}
    >
      <StateLabel
        label={t(`pulls.verdict.${verdict.outcome}`, { head: verdict.head.slice(0, 7) })}
        tone={applies === false ? 'neutral' : verdict.outcome === 'passed' ? 'good' : 'bad'}
        code={verdict.outcome}
        testId="pulls.verdict.state"
      />
      {applies === false && <span className="text-gray-700">{t('pulls.verdict.outdated')}</span>}
    </span>
  );
}

/** The state in words with its tone (module comment); `data-at` is the hub's time of an outcome. */
function StateWord({ display, hideOpen }: { readonly display: PullDisplay; readonly hideOpen: boolean }) {
  const { t } = useI18n();
  const state = stateOf(display);
  return (
    <span
      // "Open" is what every row of the workgroup's list is (it lists the open links only): there it is said to a
      // screen reader, not shown on each row, and the conflict state beside it carries what differs; the task's tab
      // lists every link of the task, so it shows the word (Review 2, defect 3)
      // a failed read's short state may wrap within the row on a phone (06-web.md section 12.3c, C12)
      className={
        hideOpen && state === 'open'
          ? 'sr-only'
          : display.kind === 'failed'
            ? 'inline-flex min-w-0'
            : 'inline-flex shrink-0'
      }
      data-testid="pulls.state"
      data-state={state}
      data-at={display.kind === 'ended' ? display.at : undefined}
    >
      <StateLabel
        // a failed read in three words on the row; the reason, a sentence of up to four lines on a phone, stands in the
        // row's "Details" (`pulls.state.reason`, ADR-796 C6)
        label={display.kind === 'failed' ? t('pulls.state.failed.short') : t(`pulls.state.${state}`)}
        tone={STATE_TONE[state] ?? 'neutral'}
        code={state}
        testId="pulls.state.label"
        wrap={display.kind === 'failed'}
      />
    </span>
  );
}

/** The URL a row links to: the pull request's page where its address is known. */
const urlOf = (display: PullDisplay): string | null =>
  display.kind === 'found' || display.kind === 'ended' || display.kind === 'kept' ? display.url : null;

/**
 * The identity of a pull request, its one rendering in the app: `owner/name#n` as the link to GitHub where its address
 * is known, and its title once known (null: not shown). The rows of this module and the cards of the task at a glance
 * (`screens/task/glance/GlancePulls.tsx`, which add the hub's facts of a core pull request) render it, each with its
 * own test IDs (`testId`: `<testId>.name`, `.github`, `.title`).
 */
export function PullName({
  pull,
  url,
  title,
  testId = 'pulls',
  titleId,
}: {
  readonly pull: PullRef | null;
  readonly url: string | null;
  readonly title: string | null;
  readonly testId?: string;
  /** The ID of the title, for a card that names itself by it (`aria-labelledby`). */
  readonly titleId?: string;
}) {
  const { t } = useI18n();
  // a long address breaks after the owner's slash, not inside a word
  const [owner, rest] =
    pull === null ? ['', ''] : [`${pull.repo.split('/')[0]}/`, pullLabel(pull).slice(pull.repo.indexOf('/') + 1)];
  const name = (
    <span className="font-mono text-sm [overflow-wrap:anywhere]" data-testid={`${testId}.name`}>
      {pull === null ? (
        t('pulls.unavailable')
      ) : (
        <>
          {owner}
          <wbr />
          {rest}
        </>
      )}
    </span>
  );
  return (
    <span className="flex min-w-0 flex-wrap items-baseline gap-x-4">
      {url === null ? (
        name
      ) : (
        <a
          // above a row's own target (`ROW_DETAILS`), so the link to GitHub stays the link's
          className={`relative z-[1] -my-3 ${LINK}`}
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={t('pulls.github.named', { name: pullLabel(pull!) })}
          data-testid={`${testId}.github`}
        >
          {name}
        </a>
      )}
      {title !== null && (
        <span className="min-w-0 break-words font-medium" id={titleId} data-testid={`${testId}.title`}>
          {title}
        </span>
      )}
    </span>
  );
}

export function PullRow({
  org,
  link,
  writer,
  showTask,
  table = false,
}: {
  readonly org: string;
  readonly link: PullLink;
  /** The user may write in the link's workgroup (prompts to the task, link and unlink). */
  readonly writer: boolean;
  /** Name the linked task (the workgroup's pages; not inside the task's own tab). */
  readonly showTask: boolean;
  /** A row of the design's card table under `PullHead` (the lists), not the stand-alone row (the deep link). */
  readonly table?: boolean;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const reason = useFailure();
  const { pull, wg, taskId: task } = link;
  const { display, fixed, verdict, head, status } = usePull({ org, wg, task }, pull, endedOf(link), link.watch ?? null);
  // the title a list's row names: the read one, else the last one a device read (a kept state carries none)
  const last = lastState(status);
  const rowTitle = display.kind === 'found' ? display.title : last?.found === true ? last.title : null;
  const [action, setAction] = useState<Action>({ kind: 'idle' });
  // the details of a row of a list, in the one dialog (`table`)
  const [detail, setDetail] = useState(false);
  const busy = action.kind === 'busy';
  // offered only for a link whose pull request is known ("Check again", Connect GitHub after a failed read)
  const recheck = () => checkPulls(app.tasks, { org, wg, task }, [pull!], { force: true });
  const run = async (step: () => Promise<unknown>, code: (failure: unknown) => string, done: Action) => {
    setAction({ kind: 'busy' });
    try {
      await step();
      setAction(done);
    } catch (failure) {
      setAction({ kind: 'error', code: code(failure) });
    }
  };
  const state = stateOf(display);
  // on the task page with the task at a glance, its cards are the one place of the state word and the conflict state of
  // the pull requests they list (`screens/task/glance/context.ts`): the row leaves both out and keeps the rest; a state
  // of the row's own read (being read, not readable, failed) stays
  const glanced = useGlanceLists(pull?.repo ?? null, pull?.number ?? null);
  const headWords = glanced && GLANCE_STATES.has(state);
  const conflict = !glanced && (display.kind === 'found' || display.kind === 'kept') ? display.conflict : null;
  const migrations = display.kind === 'found' ? display.migrations : null;
  const primary: RowAction | undefined = canFix(display, writer)
    ? {
        id: 'fix',
        label: t('pulls.fix'),
        disabled: busy,
        onSelect: () =>
          void run(() => fixConflicts(app.tasks, task, pull!, { org, wg }), sendErrorCode, { kind: 'sent' }),
        testId: 'pulls.fix',
      }
    : undefined;
  const more: RowAction[] =
    pull !== null && display.kind !== 'checking'
      ? [{ id: 'recheck', label: t('pulls.recheck'), onSelect: recheck, testId: 'pulls.recheck' }]
      : [];
  const destructive: RowAction[] =
    writer && link.linkedBy !== null
      ? [
          {
            id: 'unlink',
            label: t('pulls.unlink'),
            disabled: busy,
            onSelect: () =>
              void run(
                async () => {
                  await unlinkPull(app.tasks, link);
                  // the hub's figures of the workgroup, read anew (the client counts nothing itself)
                  await refreshCounts(app.tasks, org, wg);
                },
                linkErrorCode,
                { kind: 'idle' },
              ),
            testId: 'pulls.unlink',
          },
        ]
      : [];
  const notConnected =
    (display.kind === 'failed' && display.code === 'github_not_connected') ||
    (display.kind === 'kept' && display.failed === 'github_not_connected');
  const attributes = {
    'data-testid': 'pulls.item',
    'data-pull': pull === null ? '' : pullLabel(pull),
    'data-task': task,
    'data-state': state,
    'data-conflict': conflict ?? '',
    'data-glance': glanced ? 'yes' : 'no',
    'data-source': display.kind === 'kept' ? 'platform' : display.kind === 'found' ? 'hub' : '',
  };
  const name = <PullName pull={pull} url={urlOf(display)} title={display.kind === 'found' ? display.title : null} />;
  const actions = (primary !== undefined || more.length + destructive.length > 0) && (
    <ActionGroup
      {...(primary !== undefined && { primary })}
      more={more}
      destructive={destructive}
      label={t('pulls.actions', { name: pull === null ? t('pulls.unavailable') : pullLabel(pull) })}
      testId="pulls.actions"
    />
  );
  const stateWords = (
    <>
      {pull !== null && !headWords && <StateWord display={display} hideOpen={showTask} />}
      {conflict !== null && (
        <span className="inline-flex shrink-0" data-testid="pulls.conflict" data-conflict={conflict}>
          <StateLabel
            label={t(`pulls.conflict.${conflict}`)}
            tone={CONFLICT_TONE[conflict]!}
            code={conflict}
            testId="pulls.conflict.label"
          />
        </span>
      )}
      <MergeObligation link={link} testId="pulls.obligation" />
      {display.kind === 'kept' && !display.current && display.failed === null && (
        <span data-testid="pulls.kept-updating" data-at={display.at}>
          {t('pulls.kept.updating')}
        </span>
      )}
      {display.kind === 'kept' && display.failed !== null && (
        <span data-testid="pulls.kept-failed" data-code={display.failed}>
          {t('pulls.state.failed', { reason: reason(display.failed) })}
        </span>
      )}
      {pull === null && (
        <span data-testid="pulls.unavailable" data-code={link.code!}>
          {t(link.code === 'legacy' ? 'pulls.unavailable.legacy' : 'pulls.unavailable.body')}
        </span>
      )}
    </>
  );
  const detailsContent = (
    <div className="flex min-w-0 flex-col gap-2 text-sm text-gray-900">
      {display.kind === 'failed' && (
        <p className="[overflow-wrap:anywhere]" data-testid="pulls.state.reason" data-code={display.code}>
          {t('pulls.state.failed', { reason: reason(display.code) })}
        </p>
      )}
      {display.kind === 'found' && display.openedBy !== null && (
        <p className="break-all text-gray-700" data-testid="pulls.opened-by">
          {t('pulls.opened-by', { login: display.openedBy })}
        </p>
      )}
      {writer && <PersonChange org={org} link={link} />}
      <AutoMergeBlock link={link} writer={writer} part="settings" />
      <AutoFixBlock org={org} link={link} writer={writer} part="details" />
      <Involved org={org} link={link} />
    </div>
  );
  const details = (
    <Disclosure inline summary={t('pulls.details')} testId="pulls.details">
      {detailsContent}
    </Disclosure>
  );
  const label = pull === null ? t('pulls.unavailable') : pullLabel(pull);
  const checks = (
    <>
      {display.kind === 'found' && display.reader !== null && <ReaderLine reader={display.reader} />}
      {migrations !== null && <MigrationSummary status={migrations} />}
      {verdict !== null && <VerdictLine verdict={verdict} applies={verdictApplies(verdict, head)} />}
    </>
  );
  const notes = (
    <>
      {fixed !== null && (
        <p role="status" className="text-sm text-green-800" data-testid="pulls.fixed" data-commit={fixed.commit}>
          {t('pulls.fixed', { commit: fixed.commit.slice(0, 7) })}
        </p>
      )}
      {display.kind === 'found' && display.conflict === 'conflict' && display.fork && (
        <p className="text-sm text-gray-700" data-testid="pulls.fork">
          {t('pulls.fork')}
        </p>
      )}
      {notConnected && (
        <div className="flex flex-col gap-2" data-testid="pulls.connect">
          <p className="text-sm">{t('pulls.connect')}</p>
          <GithubConnect onConnected={recheck} />
        </div>
      )}
      {action.kind === 'sent' && (
        <p role="status" className="text-sm text-green-800" data-testid="pulls.fix.sent">
          {t('pulls.fix.sent')}
        </p>
      )}
      {action.kind === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="pulls.error" data-code={action.code}>
          {error(action.code).title}
        </p>
      )}
    </>
  );
  if (table)
    // the design's card table (`PullHead` names the columns, the prototype's `pullTable`): the pull request and what
    // asks for a step, the state, the checks, the task, the author and the responsible person, the time, and every
    // action of the row ("Fix conflicts", "Check again", "Unlink") in the row's menu. The row is the target that opens
    // its details in the one dialog (the prototype's `pullDialog`); its links and its menu stay their own.
    return (
      <div className={`${TABLE_ROW} ${PULL_GRID}`} {...attributes}>
        {/* 12 px between the name and the title: the name's GitHub link reaches 12 px beyond its line for its 44 px
            target (`-my-3`) and would cover the title's target */}
        <div className={`${CELL_TITLE} flex flex-col gap-3`}>
          <PullName pull={pull} url={urlOf(display)} title={null} />
          {/* the row opens its dialog: the title is its target; without a title the whole row is, with no word of its own */}
          <button
            type="button"
            className={rowTitle !== null ? ROW_DETAILS : ROW_TARGET}
            aria-haspopup="dialog"
            // a title it shows starts its name (WCAG 2.5.3, axe `label-content-name-mismatch`), then what it opens
            aria-label={
              rowTitle !== null
                ? `${rowTitle} – ${t('pulls.details.of', { name: label })}`
                : t('pulls.details.of', { name: label })
            }
            onClick={() => setDetail(true)}
            data-testid="pulls.details.toggle"
          >
            {rowTitle !== null && <span data-testid="pulls.title">{rowTitle}</span>}
          </button>
          <div className="relative z-[1] flex min-w-0 flex-col gap-1 empty:hidden">{notes}</div>
        </div>
        {/* the state on one line; the auto-merge and auto-fix lines stand in the row's dialog */}
        <div className={`${CELL} flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-700 md:flex-nowrap`}>
          {stateWords}
        </div>
        {/* checks, task and author: the kind `extra` of the design's card tables, from 1181 px only (`CELL_EXTRA`) */}
        <div
          className={`${CELL_EXTRA} flex-col gap-1 min-[1181px]:flex text-sm text-gray-700`}
          data-testid="pulls.checks"
        >
          {checks}
        </div>
        <div className={`${CELL_EXTRA} text-sm min-[1181px]:block`} data-testid="pulls.cell.task">
          <TaskLink org={org} task={task} />
        </div>
        <div
          className={`${CELL_EXTRA} flex-col gap-1 min-[1181px]:flex text-sm text-gray-700`}
          data-testid="pulls.cell.author"
        >
          {display.kind === 'found' && display.openedBy !== null && (
            <span className="break-all text-gray-900" data-testid="pulls.author">
              {display.openedBy}
            </span>
          )}
          <PersonLine org={org} link={link} plain />
        </div>
        {/* above the row's hit area, as the notes and the menu: the time is a control of its own (C7) that the area
            would cover */}
        <div className={`${CELL} relative z-[1] text-sm text-gray-700`}>
          <AgeLine link={link} />
        </div>
        <div className={CELL_MENU}>
          <RowMenu
            name={label}
            items={[
              ...(primary === undefined ? [] : [primary]),
              ...more,
              ...destructive.map((item) => ({ ...item, danger: true })),
            ]}
            testId="pulls.actions"
            // the last row of a short list on a phone stands just above the bottom navigation, which covered "Unlink"
            flipUp
          />
        </div>
        {detail && (
          // the one dialog of the row (in the row, so a list's row paints it: `[&:has([role=dialog])]`)
          <Sheet title={label} testId="pulls.details" onClose={() => setDetail(false)} dismiss={t('pulls.link.close')}>
            {/* the auto-merge and auto-fix states first (the row's state cell stays one line), then the details */}
            <div
              className="flex min-w-0 flex-col gap-1 text-sm text-gray-700 empty:hidden"
              data-testid="pulls.details.lines"
            >
              <AutoMergeBlock link={link} writer={writer} part="line" />
              <AutoFixBlock org={org} link={link} writer={writer} part="line" />
            </div>
            <div data-testid="pulls.details.panel">{detailsContent}</div>
          </Sheet>
        )}
      </div>
    );
  return (
    <div className="flex min-w-0 flex-col gap-1" {...attributes}>
      {/* the pull request and its title, then its state and what belongs to it; the actions at the right of both
          lines (on a phone a row with "Fix conflicts" takes them onto a line of their own) */}
      <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1">
        {name}
        {actions !== false && (
          <div
            className={`row-span-2 flex self-start justify-end ${primary === undefined ? '' : 'max-sm:order-last max-sm:col-span-2 max-sm:row-span-1 max-sm:justify-start'}`}
          >
            {actions}
          </div>
        )}
        <div className="col-start-1 flex min-w-0 flex-wrap items-center gap-x-4 text-sm text-gray-700 sm:gap-y-1 sm:[&>div>button]:-my-4">
          {stateWords}
          {showTask && <TaskLink org={org} task={task} />}
          {/* "Details" right after the task: on a phone both share one line of 44 px targets instead of two, so ten
              rows of the landing page stay within three screens (calm pages C2); its panel opens below the line */}
          {details}
          <PersonLine org={org} link={link} />
          <AgeLine link={link} />
          {checks}
          <AutoMergeBlock link={link} writer={writer} part="line" />
          <AutoFixBlock org={org} link={link} writer={writer} part="line" />
        </div>
      </div>
      {notes}
    </div>
  );
}

// the card table of the pull requests (the design's `pullTable`): below `md` two lines – the pull request beside the
// actions, then the state and the further cells –, from `md` one grid row per pull request under `PullHead`
const TABLE_ROW = 'relative flex min-w-0 flex-wrap items-start gap-x-4 gap-y-1 md:grid md:items-start';
/** The title of a row as the row's own target: it opens the details, its hit area covers the whole row; the title itself
 *  stays at least 24 px high from `md` (WCAG 2.5.8, axe `target-size`). */
const ROW_DETAILS =
  'min-h-11 min-w-0 self-start text-left text-sm font-semibold text-gray-900 [overflow-wrap:anywhere] hover:underline ' +
  'after:absolute after:inset-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-6';
/** The row as the target of a row without a title: the whole row, no line of its own. */
const ROW_TARGET = 'absolute inset-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
/** The columns: pull request, state, updated and the row's menu from `md`; from 1181 px also checks, task and author
 *  between state and updated (the kind `extra` of the design's card tables, left out on a phone and up to 1180 px:
 *  "Kit tables keep that cell and drop kind extra", proto.css; the prototype's pull requests at 1100 px). */
export const PULL_GRID =
  'md:grid-cols-[minmax(0,3fr)_minmax(0,1.3fr)_minmax(0,1fr)_2.75rem] ' +
  'min-[1181px]:grid-cols-[minmax(0,2.2fr)_minmax(0,1.3fr)_minmax(0,1.1fr)_minmax(0,1.4fr)_minmax(0,1.1fr)_minmax(0,1fr)_2.75rem]';
const CELL_TITLE = 'order-1 min-w-0 flex-1 basis-[calc(100%-60px)] md:order-none md:basis-auto';
const CELL = 'order-3 min-w-0 basis-full empty:hidden md:order-none md:basis-auto md:empty:block';
/** A cell of kind `extra` (checks, task, author): from 1181 px only, as the kit's `extra` columns. */
const CELL_EXTRA = 'hidden min-w-0';
/** Above the time's cell too: on a phone that one is painted later (`order-3`) and would cover the opened menu. */
const CELL_MENU = 'relative z-[2] order-2 ml-auto flex shrink-0 justify-end md:order-none md:ml-0';

const HEAD_EXTRA = 'hidden min-[1181px]:block';

/** The head of the card table of the pull requests (the columns of a `PullRow` with `table`), from `md`: the
 *  workgroup's lists and the task's tab alike. */
export function PullHead() {
  const { t } = useI18n();
  return (
    <div
      className={`hidden min-w-0 gap-x-4 border-b border-gray-200 px-4 py-2 text-xs font-medium text-gray-600 md:grid ${PULL_GRID}`}
      aria-hidden="true"
      data-testid="pulls.head"
    >
      <span>{t('pulls.col.pull')}</span>
      <span>{t('pulls.col.state')}</span>
      {/* the kind `extra`: from 1181 px only, as their cells */}
      <span className={HEAD_EXTRA}>{t('pulls.col.checks')}</span>
      <span className={HEAD_EXTRA}>{t('pulls.col.task')}</span>
      <span className={HEAD_EXTRA}>{t('pulls.col.author')}</span>
      <span>{t('pulls.col.updated')}</span>
      <span className="sr-only">{t('pulls.col.actions')}</span>
    </div>
  );
}
