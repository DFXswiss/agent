// One linked pull request (KOR-48, ADR-084; the workgroup's "Pull requests" view and the task's panel): the pull
// request (`owner/name#n` and its title, or "details unavailable" for a link whose body is missing or does not open),
// which GitHub account opened it ("Opened by <login>": the task owner's own account or a company account, ADR-113,
// ADR-636), its state (open, draft, merged, closed - for a link the hub knows as merged or closed its outcome, without
// a device read, contracts/changes/PR-LINKS.md) and for an open one the conflict state ("Conflict", "Being
// checked" – never "No conflict" before GitHub computed it – or "No conflict"), the link to GitHub (https only), the
// task it is linked to, "Conflicts fixed, branch updated" with the merge commit, the migration check (HOT-54, ADR-504:
// "Not mergeable" with what to rename, the new migrations, late IDs, other pull requests taking the same number or ID),
// the task's newest review verdict with its head (marked when the head has moved on since), and the controls:
//
// - "Fix conflicts" only for a conflict of a pull request in the same repository and only for users who may write
//   prompts to the task; a fork's pull request says that the button is not available there;
// - "Check again" reads the state once more;
// - a request the device refused with `github_not_connected` offers "Connect GitHub" right in the row (E-05), then
//   reads again;
// - "Unlink" for a link a person made (users with write access to the workgroup);
// - "Who worked on it" (ADR-650, `Involved`): every task and session that took part in the pull request;
// - the auto-merge line as the hub decided it and, for writers, "Auto-merge settings" (ADR-695, `AutoMerge.tsx`);
// - the conflict auto-fix line as the hub decided it and, for writers, its switch (ADR-1088, `AutoFix.tsx`).
//
// Text from GitHub (the title, the branch) is untrusted and only ever rendered as text. The row stacks on a phone.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { pullLabel } from '../../core/pulls/address';
import { fixConflicts } from '../../core/pulls/fix';
import { linkErrorCode, unlinkPull } from '../../core/pulls/links';
import { checkPulls } from '../../core/pulls/status';
import { type Verdict, verdictApplies } from '../../core/pulls/verdict';
import type { MigrationCheck } from '../../core/pulls/checks';
import { canFix, endedOf, isMigrationId, migrationNumber, stateOf } from '../../core/pulls/view';
import type { PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import { useI18n } from '../i18n';
import { GithubConnect } from '../settings/sections/github/Connect';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { AutoFixBlock } from './AutoFix';
import { AutoMergeBlock } from './AutoMerge';
import { usePull, useTaskTitle } from './hooks';
import { Involved } from './Involved';

const BUTTON = 'min-h-11 rounded px-4 disabled:opacity-50';
const PRIMARY = `${BUTTON} bg-blue-700 text-white`;
const SECONDARY = `${BUTTON} border border-gray-300`;

const STATE_BADGE: Readonly<Record<string, string>> = {
  open: 'bg-green-100 text-green-900',
  draft: 'bg-gray-200 text-gray-800',
  merged: 'bg-purple-100 text-purple-900',
  closed: 'bg-red-100 text-red-900',
};

const CONFLICT_BADGE: Readonly<Record<string, string>> = {
  conflict: 'bg-red-100 text-red-900',
  checking: 'bg-amber-100 text-amber-900',
  clean: 'bg-green-100 text-green-900',
};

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
  return (
    <Link
      className="inline-flex min-h-11 items-center break-words text-blue-800 underline"
      to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`}
      data-testid="pulls.task"
    >
      {t('pulls.task', { title: text })}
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

/** The migration check of an open pull request (HOT-54, ADR-504 section 6): "not mergeable" with the findings, or
 * its new migrations (a late one with the ID it applies after on existing databases), and the other pull requests that
 * take one of its numbers or IDs. A finding with a suggested ID and an overlap on an ID have their own texts. */
function MigrationLines({ check }: { readonly check: MigrationCheck }) {
  const { t } = useI18n();
  if (!check.blocked && check.added.length === 0) return null;
  const numbers = check.added.map((item) => `${item.series} ${migrationNumber(item.version)}`).join(', ');
  const late = check.added.flatMap(({ series, version, late: after }) =>
    after === undefined ? [] : [{ series, version, after }],
  );
  return (
    <div
      className="flex flex-col gap-1 text-sm"
      data-testid="pulls.migrations"
      data-blocked={check.blocked ? 'yes' : 'no'}
    >
      {check.blocked ? (
        <span className="self-start rounded bg-red-100 px-2 text-red-900">{t('pulls.migrations.blocked')}</span>
      ) : (
        <span className="text-gray-700">{t('pulls.migrations.ok', { numbers })}</span>
      )}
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
          className="text-amber-900"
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
    <p
      className={`text-sm ${verdict.outcome === 'passed' ? 'text-green-800' : 'text-red-800'}`}
      data-testid="pulls.verdict"
      data-outcome={verdict.outcome}
      data-head={verdict.head}
      data-applies={applies === null ? '' : applies ? 'yes' : 'no'}
    >
      {t(`pulls.verdict.${verdict.outcome}`, { head: verdict.head.slice(0, 7) })}
      {applies === false && <span className="block text-gray-700">{t('pulls.verdict.outdated')}</span>}
    </p>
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
  /** Name the linked task (the workgroup's view; not inside the task's own panel). */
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
  const conflict = display.kind === 'found' || display.kind === 'kept' ? display.conflict : null;
  const url = display.kind === 'found' || display.kind === 'ended' || display.kind === 'kept' ? display.url : null;
  return (
    <div
      className="flex min-w-0 flex-col gap-2 border-b border-gray-100 px-2 py-3"
      data-testid="pulls.item"
      data-pull={pull === null ? '' : pullLabel(pull)}
      data-task={task}
      data-state={state}
      data-conflict={conflict ?? ''}
      data-source={display.kind === 'kept' ? 'platform' : display.kind === 'found' ? 'device' : ''}
    >
      <div className="flex min-w-0 flex-col gap-1 sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-3">
        <span className="break-all font-mono" data-testid="pulls.name">
          {pull === null ? t('pulls.unavailable') : pullLabel(pull)}
        </span>
        {display.kind === 'found' && (
          <span className="break-words" data-testid="pulls.title">
            {display.title}
          </span>
        )}
      </div>
      {display.kind === 'found' && display.openedBy !== null && (
        <p className="break-all text-sm text-gray-700" data-testid="pulls.opened-by">
          {t('pulls.opened-by', { login: display.openedBy })}
        </p>
      )}
      {pull === null && (
        <p className="text-sm text-gray-700" data-testid="pulls.unavailable" data-code={link.code!}>
          {t(link.code === 'legacy' ? 'pulls.unavailable.legacy' : 'pulls.unavailable.body')}
        </p>
      )}
      {pull !== null && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span
            className={`rounded px-2 ${STATE_BADGE[state] ?? 'bg-gray-100 text-gray-800'}`}
            data-testid="pulls.state"
            data-state={state}
            data-at={display.kind === 'ended' ? display.at : undefined}
          >
            {display.kind === 'failed'
              ? t('pulls.state.failed', { reason: reason(display.code) })
              : t(`pulls.state.${state}`)}
          </span>
          {display.kind === 'kept' && !display.current && display.failed === null && (
            <span className="text-gray-700" data-testid="pulls.kept-updating" data-at={display.at}>
              {t('pulls.kept.updating')}
            </span>
          )}
          {display.kind === 'kept' && display.failed !== null && (
            <span className="text-gray-700" data-testid="pulls.kept-failed" data-code={display.failed}>
              {t('pulls.state.failed', { reason: reason(display.failed) })}
            </span>
          )}
          {display.kind === 'missing' && (
            <span className="text-gray-700" data-testid="pulls.missing" data-code={display.code}>
              {t(`pulls.missing.${display.code}`)}
            </span>
          )}
          {conflict !== null && (
            <span
              className={`rounded px-2 ${CONFLICT_BADGE[conflict]}`}
              data-testid="pulls.conflict"
              data-conflict={conflict}
            >
              {t(`pulls.conflict.${conflict}`)}
            </span>
          )}
          {url !== null && (
            <a
              className="inline-flex min-h-11 items-center text-blue-800 underline"
              href={url}
              target="_blank"
              rel="noopener noreferrer"
              data-testid="pulls.github"
            >
              {t('pulls.github')}
            </a>
          )}
          {showTask && <TaskLink org={org} task={task} />}
        </div>
      )}
      {pull === null && showTask && (
        <div className="text-sm">
          <TaskLink org={org} task={task} />
        </div>
      )}
      {fixed !== null && (
        <p role="status" className="text-sm text-green-800" data-testid="pulls.fixed" data-commit={fixed.commit}>
          {t('pulls.fixed', { commit: fixed.commit.slice(0, 7) })}
        </p>
      )}
      {display.kind === 'found' && display.migrations !== null && <MigrationLines check={display.migrations} />}
      {verdict !== null && <VerdictLine verdict={verdict} applies={verdictApplies(verdict, head)} />}
      <AutoMergeBlock link={link} writer={writer} />
      <AutoFixBlock link={link} writer={writer} />
      {display.kind === 'found' && display.conflict === 'conflict' && display.fork && (
        <p className="text-sm text-gray-700" data-testid="pulls.fork">
          {t('pulls.fork')}
        </p>
      )}
      {((display.kind === 'failed' && display.code === 'github_not_connected') ||
        (display.kind === 'kept' && display.failed === 'github_not_connected')) && (
        <div className="flex flex-col gap-2" data-testid="pulls.connect">
          <p className="text-sm">{t('pulls.connect')}</p>
          <GithubConnect onConnected={recheck} />
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        {canFix(display, writer) && (
          <button
            type="button"
            className={PRIMARY}
            disabled={busy}
            onClick={() =>
              void run(() => fixConflicts(app.tasks, task, pull!, { org, wg }), sendErrorCode, { kind: 'sent' })
            }
            data-testid="pulls.fix"
          >
            {t('pulls.fix')}
          </button>
        )}
        {pull !== null && display.kind !== 'checking' && (
          <button type="button" className={SECONDARY} onClick={recheck} data-testid="pulls.recheck">
            {t('pulls.recheck')}
          </button>
        )}
        {writer && link.linkedBy !== null && (
          <button
            type="button"
            className={SECONDARY}
            disabled={busy}
            onClick={() => void run(() => unlinkPull(app.tasks, link), linkErrorCode, { kind: 'idle' })}
            data-testid="pulls.unlink"
          >
            {t('pulls.unlink')}
          </button>
        )}
      </div>
      <Involved org={org} link={link} />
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
