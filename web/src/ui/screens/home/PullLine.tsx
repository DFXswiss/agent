// The compact pull-request line of a situation-view entry (KOR-48, ADR-084 section 3, 06-web.md section 4.0): an entry
// whose task has linked pull requests names each with its state and conflict state, and offers "Fix conflicts" right
// there for a conflict (users who may write in the task's workgroup). Whether the task has links, and how many, the hub
// says on its row (`pr_links`, contracts/changes/PR-LINKS.md): only then the task's own links are loaded
// (`GET .../pr-links?task=`, again when `pr_links` or `pr_open` changes - a new, removed or ended link) - never the
// links of the whole workgroup. The states are
// read lazily – only for the entries on the screen (the window of a group), batched into one device request, and never
// for a link the hub knows as merged or closed; the state the platform keeps (`watch`) shows meanwhile (PR-LIST-OPEN).
// A link past the bound of ADR-608 shows the hub's `untold` - why its conflict was not told to the agent, or why nobody
// read it, and since when - the reason the task's attention text `blocked/conflict_untold` points to. A merged link
// whose reviews or fixes are still owed shows "merged, review pending" or "merged, fix pending" (ADR-1153,
// `pulls/Obligation`). At most
// `LINE_MAX` links are named (ADR-086 section 1); with more of them one link with the
// hub's number leads to the task's "Pull requests" tab (the windowed list of all of them).
import '../../../core/i18n/lazy/calm';
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { pullLabel } from '../../../core/pulls/address';
import { fixConflicts } from '../../../core/pulls/fix';
import { loadLinks } from '../../../core/pulls/links';
import { watchQuery } from '../../../core/pulls/queries';
import { canFix, endedOf, stateOf, storedOf } from '../../../core/pulls/view';
import { linkList, listKey, type PullLink } from '../../../core/pulls/state';
import type { PullUntold } from '../../../core/store/slices/pulls';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { sendErrorCode } from '../../../core/tasks/send';
import { TimeLabel } from '../../calm/TimeLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { usePull } from '../../pulls/hooks';
import { MergeObligation } from '../../pulls/Obligation';
import { ReadDetailText } from '../../pulls/ReadDetail';
import { useAppEnv } from '../../shell/context';

/** The most links one entry names. */
export const LINE_MAX = 3;

type Status = { kind: 'idle' } | { kind: 'sending' } | { kind: 'sent' } | { kind: 'error'; code: string };

/** The loaded links of the task's own list (the same array while the list and the links are unchanged). */
export function selectTaskLinks(wg: string, task: string) {
  let last: { list: unknown; links: unknown; items: readonly PullLink[] } | null = null;
  return (state: StoreState): readonly PullLink[] => {
    const list = linkList(state.pulls, listKey(wg, task));
    if (last !== null && last.list === list && last.links === state.pulls.links) return last.items;
    const items = list.ids.map((id) => state.pulls.links[id]!);
    last = { list, links: state.pulls.links, items };
    return items;
  };
}

/**
 * The hub's `untold` of a link (ADR-608, the bound): why its conflict was not told to the task's agent, or why nobody
 * read it, in the catalog's words, and the time the hub counts from with what that time is (`basis`: the conflict's
 * first report, the last read, or the link's creation) - all three the hub's (`agent_hub.contexts.watch._untold`),
 * shown and not decided here (E-58).
 */
function Untold({ untold }: { readonly untold: PullUntold }) {
  const { t } = useI18n();
  return (
    <span
      className={`sm:basis-full ${untold.basis === 'conflict' ? 'text-red-800' : 'text-gray-700'}`}
      data-testid="attention.pull.untold"
      data-basis={untold.basis}
      data-reason={untold.reason}
    >
      {t(`pulls.untold.head.${untold.basis}`, { reason: t(`pulls.untold.reason.${untold.reason}`) })}
      {' · '}
      {t(`pulls.untold.since.${untold.basis}`)}{' '}
      <TimeLabel at={Date.parse(untold.since)} testId="attention.pull.untold.since" />
      {/* the cause of the hub's reason `reader` (ADR-1316 section 4): GitHub's error, the hold and the quota */}
      {untold.read !== undefined && (
        <>
          {' · '}
          <ReadDetailText detail={untold.read} testId="attention.pull.untold.read" />
        </>
      )}
    </span>
  );
}

function PullEntry({ org, link, writer }: { readonly org: string; readonly link: PullLink; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const { pull, wg, taskId: task } = link;
  const { display } = usePull({ org, wg, task }, pull, endedOf(link), link.watch ?? null, storedOf(link));
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const state = stateOf(display);
  const conflict = display.kind === 'found' || display.kind === 'kept' ? display.conflict : null;
  const fix = async () => {
    setStatus({ kind: 'sending' });
    try {
      await fixConflicts(app.tasks, task, pull!, { org, wg });
      setStatus({ kind: 'sent' });
    } catch (failure) {
      setStatus({ kind: 'error', code: sendErrorCode(failure) });
    }
  };
  return (
    <li
      className="flex flex-col gap-1 sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-4"
      data-testid="attention.pull"
      data-pull={pull === null ? '' : pullLabel(pull)}
      data-state={state}
      data-conflict={conflict ?? ''}
      data-at={display.kind === 'ended' ? (display.at ?? undefined) : undefined}
    >
      <span className="break-all font-mono">{pull === null ? t('pulls.unavailable') : pullLabel(pull)}</span>
      {(pull !== null || display.kind !== 'unchecked') && (
        <span className="text-gray-700" data-testid="attention.pull.state">
          {display.kind === 'failed' ? t('pulls.state.failed.short') : t(`pulls.state.${state}`)}
          {conflict !== null && ` · ${t(`pulls.conflict.${conflict}`)}`}
        </span>
      )}
      {display.kind === 'unknown' && (
        <span
          className="min-w-0 text-gray-700 [overflow-wrap:anywhere]"
          data-testid="attention.pull.unknown-reason"
          data-reason={display.reason}
        >
          {t(`pulls.unknown.reason.${display.reason}`)}
        </span>
      )}
      <MergeObligation link={link} testId="attention.pull.obligation" />
      {link.untold !== undefined && <Untold untold={link.untold} />}
      {canFix(display, writer) && status.kind !== 'sent' && (
        <button
          type="button"
          className="min-h-11 self-start rounded bg-blue-700 px-4 text-white disabled:opacity-50"
          disabled={status.kind === 'sending'}
          onClick={() => void fix()}
          data-testid="attention.fix-conflicts"
        >
          {t('pulls.fix')}
        </button>
      )}
      {status.kind === 'sent' && (
        <span role="status" className="text-green-800" data-testid="attention.fix-conflicts.sent">
          {t('pulls.fix.sent')}
        </span>
      )}
      {status.kind === 'error' && (
        <span role="alert" className="text-red-800" data-testid="attention.fix-conflicts.error" data-code={status.code}>
          {error(status.code).title}
        </span>
      )}
    </li>
  );
}

export function PullLine({
  org,
  task,
  writer,
  untold = false,
}: {
  readonly org: string;
  readonly task: TaskRow;
  readonly writer: boolean;
  /** The task's record is `blocked/conflict_untold` (the hub's): its list is loaded also when the task has no link of
   *  its own - the untold link may be a closed task's that it works on (ADR-608, adopted links). */
  readonly untold?: boolean;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const select = useMemo(() => selectTaskLinks(task.wg_id, task.task_id), [task.wg_id, task.task_id]);
  const links = useStore(select, app.store);
  const count = task.pr_links ?? 0;
  const open = task.pr_open ?? 0;
  const load = count > 0 || untold;
  useEffect(() => {
    if (load) void loadLinks(app.tasks, org, task.wg_id, task.task_id);
  }, [app, org, task.wg_id, task.task_id, load, count, open]);
  // the hub stored a change of the workgroup's links: the task's list is read again for it
  useEffect(() => {
    if (!load) return undefined;
    const read = (signal: AbortSignal) =>
      loadLinks(app.tasks, org, task.wg_id, task.task_id, false, { again: true, signal });
    return watchQuery(app.store, task.wg_id, read, true);
  }, [app, org, task.wg_id, task.task_id, load]);
  if (!load || links.length === 0) return null;
  return (
    <div className="flex flex-col gap-1 px-2 pb-2 text-sm">
      <ul className="flex flex-col gap-1" aria-label={t('pulls.tab')} data-testid="attention.pulls">
        {links.slice(0, LINE_MAX).map((link) => (
          <PullEntry key={`${link.epoch} ${link.tag}`} org={org} link={link} writer={writer} />
        ))}
      </ul>
      {count > LINE_MAX && (
        <Link
          className="inline-flex min-h-11 items-center self-start text-blue-800 underline"
          to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task.task_id)}?tab=pulls`}
          data-testid="attention.pulls.more"
          data-count={count}
        >
          {t('calm.overview.show-all', { count: formatNumber(count, locale) })}
        </Link>
      )}
    </div>
  );
}
