// One linked pull request (KOR-48, ADR-084; the workgroup's "Pull requests" pages and the task's tab), a calm row
// (ADR-796, calm pages WP-6): what a person needs to see at once on two short lines, the rest behind "Details".
//
// The first line: the state in words with its tone (open, draft, merged, closed - for a link the hub knows as merged or
// closed its outcome, without a device read, contracts/changes/PR-LINKS.md - or what keeps it from being known: being
// read, not readable, the reason of a failed read), for an open one the conflict state ("Conflict", "Being checked" –
// never "No conflict" before GitHub computed it – or "No conflict"), the pull request `owner/name#n` as the link to
// GitHub (https only; "details unavailable" for a link whose body is missing or does not open) and its title, and the
// actions (`ActionGroup`, C13):
//
// - "Fix conflicts" only for a conflict of a pull request in the same repository and only for users who may write
//   prompts to the task; a fork's pull request says that the button is not available there;
// - "Check again" (reads the state once more) in the quiet menu, and "Unlink" for a link a person made (users with
//   write access to the workgroup) apart in it, in the danger tone.
//
// The second line: the task it is linked to (the workgroup's pages), its responsible person and its age (`Person.tsx`,
// PR-AGE-RESPONSIBLE: "Older than 24 h" where the hub says so), the migration check in one sentence (HOT-54,
// ADR-504: "Not mergeable" or the new migrations), the task's newest review verdict with its head (marked when the head
// has moved on since), the auto-merge line as the hub decided it (ADR-695, `AutoMerge.tsx`), the one-line conflict
// auto-fix state as the hub decided it (ADR-1088, `AutoFix.tsx`), and "Details".
//
// "Details" (C6, closed until asked for): which GitHub account opened it ("Opened by <login>": the task owner's own
// account or a company account, ADR-113, ADR-636), the migration check in full (what to rename, the new migrations,
// late IDs, other pull requests taking the same number or ID), the responsible person by hand and the auto-merge
// settings for writers, a blocked conflict auto-fix's reason and step and its switch for writers, and "Who worked on
// it" (ADR-650, `Involved`).
//
// What asks for a step stays in sight below the lines: "Conflicts fixed, branch updated" with the merge commit, the
// sentence for a fork, "Connect GitHub" right in the row for a read the device refused with `github_not_connected`
// (E-05, then it reads again), and the feedback of an action.
//
// On the task page while its head is the task at a glance, a row of a pull request the head lists leaves out its state
// word and its conflict state, whose one place is then the head (`GlanceListed`, 06-web.md sections 5.1e and 5.6);
// "Fix conflicts" and everything else of the row stay.
//
// Text from GitHub (the title, the branch) is untrusted and only ever rendered as text. The lines wrap on a phone.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { pullLabel, type PullRef } from '../../core/pulls/address';
import { fixConflicts } from '../../core/pulls/fix';
import { linkErrorCode, refreshCounts, unlinkPull } from '../../core/pulls/links';
import { checkPulls } from '../../core/pulls/status';
import { type Verdict, verdictApplies } from '../../core/pulls/verdict';
import type { MigrationCheck } from '../../core/pulls/checks';
import { canFix, endedOf, isMigrationId, migrationNumber, type PullDisplay, stateOf } from '../../core/pulls/view';
import type { PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import { type Action as RowAction, ActionGroup } from '../calm/ActionGroup';
import { Disclosure } from '../calm/Disclosure';
import { StateLabel } from '../calm/StateLabel';
import type { Tone } from '../calm/tone';
import { useI18n } from '../i18n';
import { GithubConnect } from '../settings/sections/github/Connect';
import { useGlanceLists } from '../screens/task/glance/context';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { AutoFixBlock } from './AutoFix';
import { AutoMergeBlock } from './AutoMerge';
import { usePull, useTaskTitle } from './hooks';
import { useKeyedText } from '../work/TaskName';
import { Involved } from './Involved';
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

/** The state words the head with the task at a glance says of a pull request it lists (`GlancePulls.tsx`). */
const GLANCE_STATES = new Set(['open', 'draft', 'merged', 'closed']);

type Action = { kind: 'idle' } | { kind: 'busy' } | { kind: 'sent' } | { kind: 'error'; code: string };

const LINK = 'inline-flex min-h-11 min-w-0 items-center break-words text-blue-800 underline';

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
      // one line: a long title is cut, the whole stands on the task's page
      className="inline-flex min-h-11 min-w-0 max-w-full items-center text-blue-800 underline sm:-my-3"
      to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`}
      data-testid="pulls.task"
    >
      <span className="min-w-0 truncate">{t('pulls.task', { title: named })}</span>
    </Link>
  );
}

/** The text of a finding: `name` and `duplicate` have their own in an ID series - with a suggested ID, or without one
 * (`free` null, which a numbered series never sends for them); every other code has one text. */
const findingText = (code: string, free: number | null): string => {
  if (code !== 'name' && code !== 'duplicate') return code;
  if (free === null) return `${code}-id-bare`;
  return isMigrationId(free) ? `${code}-id` : code;
};

/** Whether the migration check of a pull request says anything: blocked, or new migrations. */
const shownCheck = (check: MigrationCheck | null): check is MigrationCheck =>
  check !== null && (check.blocked || check.added.length > 0);

const numbersOf = (check: MigrationCheck): string =>
  check.added.map((item) => `${item.series} ${migrationNumber(item.version)}`).join(', ');

/** The migration check in one sentence on the row's second line: "not mergeable", or its new migrations. */
function MigrationSummary({ check }: { readonly check: MigrationCheck }) {
  const { t } = useI18n();
  return check.blocked ? (
    <span data-testid="pulls.migrations.summary" data-blocked="yes">
      <StateLabel label={t('pulls.migrations.blocked')} tone="bad" code="blocked" testId="pulls.migrations.state" />
    </span>
  ) : (
    <span data-testid="pulls.migrations.summary" data-blocked="no">
      {t('pulls.migrations.ok', { numbers: numbersOf(check) })}
    </span>
  );
}

/** The migration check in full (HOT-54, ADR-504 section 6), in the row's details: "not mergeable" with the findings,
 * or its new migrations (a late one with the ID it applies after on existing databases), and the other pull requests
 * that take one of its numbers or IDs. A finding with a suggested ID and an overlap on an ID have their own texts. */
function MigrationLines({ check }: { readonly check: MigrationCheck }) {
  const { t } = useI18n();
  const late = check.added.flatMap(({ series, version, late: after }) =>
    after === undefined ? [] : [{ series, version, after }],
  );
  return (
    <div
      className="flex flex-col gap-1 text-sm"
      data-testid="pulls.migrations"
      data-blocked={check.blocked ? 'yes' : 'no'}
    >
      <span className={check.blocked ? 'font-medium text-red-800' : 'text-gray-700'}>
        {check.blocked ? t('pulls.migrations.blocked') : t('pulls.migrations.ok', { numbers: numbersOf(check) })}
      </span>
      {!check.blocked &&
        late.map((item) => (
          <p key={`late/${item.series}/${item.version}`} className="text-gray-700" data-testid="pulls.migrations.late">
            {t('pulls.migrations.late', {
              series: item.series,
              version: migrationNumber(item.version),
              after: migrationNumber(item.after),
            })}
          </p>
        ))}
      {check.findings.map((item) => (
        <p
          key={`${item.series}/${item.code}/${item.file}`}
          className="break-words text-red-800"
          data-testid="pulls.migrations.finding"
        >
          {t(`pulls.migrations.finding.${findingText(item.code, item.free)}`, {
            series: item.series,
            file: item.file,
            free: item.free === null ? '' : migrationNumber(item.free),
          })}
        </p>
      ))}
      {check.overlaps.map((item) => (
        <p
          key={`${item.number}/${item.series}/${item.version}`}
          className="text-yellow-800"
          data-testid="pulls.migrations.overlap"
        >
          {t(isMigrationId(item.version) ? 'pulls.migrations.overlap-id' : 'pulls.migrations.overlap', {
            number: String(item.number),
            series: item.series,
            version: migrationNumber(item.version),
          })}
        </p>
      ))}
    </div>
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
  const reason = useReason();
  const state = stateOf(display);
  return (
    <span
      // "Open" is what every row of the workgroup's list is (it lists the open links only): there it is said to a
      // screen reader, not shown on each row, and the conflict state beside it carries what differs; the task's tab
      // lists every link of the task, so it shows the word (Review 2, defect 3)
      className={hideOpen && state === 'open' ? 'sr-only' : 'inline-flex shrink-0'}
      data-testid="pulls.state"
      data-state={state}
      data-at={display.kind === 'ended' ? display.at : undefined}
    >
      <StateLabel
        label={
          display.kind === 'failed'
            ? t('pulls.state.failed', { reason: reason(display.code) })
            : t(`pulls.state.${state}`)
        }
        tone={STATE_TONE[state] ?? 'neutral'}
        code={state}
        testId="pulls.state.label"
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
    <span className="flex min-w-0 flex-wrap items-baseline gap-x-3">
      {url === null ? (
        name
      ) : (
        <a
          className={`-my-3 ${LINK}`}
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
}: {
  readonly org: string;
  readonly link: PullLink;
  /** The user may write in the link's workgroup (prompts to the task, link and unlink). */
  readonly writer: boolean;
  /** Name the linked task (the workgroup's pages; not inside the task's own tab). */
  readonly showTask: boolean;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const reason = useReason();
  const { pull, wg, taskId: task } = link;
  const { display, fixed, verdict, head } = usePull({ org, wg, task }, pull, endedOf(link), link.watch ?? null);
  const [action, setAction] = useState<Action>({ kind: 'idle' });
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
  // on the task page with the task at a glance, the head is the one place of the state word and the conflict state of
  // the pull requests it lists (`screens/task/glance/context.ts`): the row leaves both out and keeps the rest; a state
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
  return (
    <div
      className="flex min-w-0 flex-col gap-1"
      data-testid="pulls.item"
      data-pull={pull === null ? '' : pullLabel(pull)}
      data-task={task}
      data-state={state}
      data-conflict={conflict ?? ''}
      data-glance={glanced ? 'yes' : 'no'}
      data-source={display.kind === 'kept' ? 'platform' : display.kind === 'found' ? 'device' : ''}
    >
      {/* the pull request and its title, then its state and what belongs to it; the actions at the right of both
          lines (on a phone a row with "Fix conflicts" takes them onto a line of their own) */}
      <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1">
        <PullName pull={pull} url={urlOf(display)} title={display.kind === 'found' ? display.title : null} />
        {(primary !== undefined || more.length + destructive.length > 0) && (
          <div
            className={`row-span-2 flex self-start justify-end ${primary === undefined ? '' : 'max-sm:order-last max-sm:col-span-2 max-sm:row-span-1 max-sm:justify-start'}`}
          >
            <ActionGroup
              {...(primary !== undefined && { primary })}
              more={more}
              destructive={destructive}
              label={t('pulls.actions', { name: pull === null ? t('pulls.unavailable') : pullLabel(pull) })}
              testId="pulls.actions"
            />
          </div>
        )}
        <div className="col-start-1 flex min-w-0 flex-wrap items-center gap-x-4 text-sm text-gray-700 sm:gap-y-1 sm:[&>div>button]:-my-3">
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
          {display.kind === 'missing' && (
            <span data-testid="pulls.missing" data-code={display.code}>
              {t(`pulls.missing.${display.code}`)}
            </span>
          )}
          {pull === null && (
            <span data-testid="pulls.unavailable" data-code={link.code!}>
              {t(link.code === 'legacy' ? 'pulls.unavailable.legacy' : 'pulls.unavailable.body')}
            </span>
          )}
          {showTask && <TaskLink org={org} task={task} />}
          <PersonLine org={org} link={link} />
          <AgeLine link={link} />
          {shownCheck(migrations) && <MigrationSummary check={migrations} />}
          {verdict !== null && <VerdictLine verdict={verdict} applies={verdictApplies(verdict, head)} />}
          <AutoMergeBlock link={link} writer={writer} part="line" />
          <AutoFixBlock org={org} link={link} writer={writer} part="line" />
          <Disclosure inline summary={t('pulls.details')} testId="pulls.details">
            <div className="flex min-w-0 flex-col gap-2 text-sm text-gray-900">
              {display.kind === 'found' && display.openedBy !== null && (
                <p className="break-all text-gray-700" data-testid="pulls.opened-by">
                  {t('pulls.opened-by', { login: display.openedBy })}
                </p>
              )}
              {shownCheck(migrations) && <MigrationLines check={migrations} />}
              {writer && <PersonChange org={org} link={link} />}
              <AutoMergeBlock link={link} writer={writer} part="settings" />
              <AutoFixBlock org={org} link={link} writer={writer} part="details" />
              <Involved org={org} link={link} />
            </div>
          </Disclosure>
        </div>
      </div>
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
    </div>
  );
}
