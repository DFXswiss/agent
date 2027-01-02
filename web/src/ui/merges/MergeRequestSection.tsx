// "Merge by the hub" of one pull request (ADR-1660; contracts/changes/HUB-MERGE-REQUESTS.md): shown on the page of the
// pull request for each workgroup that links it, named with that workgroup, only while the hub has the switch
// `merge_requests` on. It says what the hub does; nobody asks the hub for a merge here.
//
// - The exact target as the hub's own reader keeps it: the pull request, the base and the head (12 digits, the whole
//   head on request) and when the hub read it. Nothing is read from GitHub.
// - One line of state (`core/merges/conditions.ts` `lineOf`): the hub merges once every condition holds, the merge waits
//   in its queue, runs, happened at a time, or ended with its reason and what happens next.
// - The conditions of the merge as a tree (`ConditionTree`), as the hub answers them: while the hub waits for them their
//   answer comes first and the line of state stands quietly below it. Target, tree and merge are read again on every
//   live frame `pulls` of the organization, which the hub sends when something shown here changed (KONZEPT E-105), after
//   a reconnect of the live channel and when the page is visible again: one read at a time, and what comes meanwhile is
//   one more read after it. The read every half minute of an open pull request is only the net for a lost frame. The
//   tree is shown only for the head and the base it is of; until the one of the shown target is read, the card says so.
// - The approval of a person is a condition of a release into `main` only. For DFXswiss/agent the page's production
//   release gives it (ADR-1821), so the card only points there; for another repository a person with write access,
//   or an admin, gives it here for exactly the shown head, after a confirmation. A refusal is said in words with its code on request; a
//   moved head reads the target again; a lost answer keeps its idempotency key, so a repeated approval is the same one.
// - It never offers a GitHub merge or names a GitHub command: GitHub's merge button is not used, whatever the person's
//   role there.
// - The merge of this pull request the hub queued: who or what started it, its reason, and its decision history from the
//   audit the hub writes, the newest ten transitions (`MergeHistory.tsx`); read again every few seconds while it
//   waits or runs and the page is visible (`core/merges/live.ts`), the history again when its state changed. The
//   person who started it or an admin stops it.
//
// The look is the DFX Work design's, as the other cards of the page: one card (`CARD_SECTION`) whose title names the
// workgroup, the state as ring and words, the target as a quiet list of labels and values, and the history as the kit's
// card table.
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { exactTime } from '../../core/calm/time';
import { uuid7 } from '../../core/encoding/ids';
import {
  cancelRequest,
  loadConditions,
  loadTarget,
  mergeErrorReason,
  type MergeTarget,
  newestRequest,
  requestMerge,
} from '../../core/merges/api';
import { type Line, lineOf, needsApproval } from '../../core/merges/conditions';
import { loadHistory } from '../../core/merges/history';
import { nextReadIn, WATCH_MS } from '../../core/merges/live';
import { isLive, type MergeRequest } from '../../core/merges/model';
import type { ConditionTree as Tree } from '../../core/merges/tree';
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';
import { requestErrorCode } from '../../core/requests/client';
import { localTimeZone } from '../../core/i18n';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Info, InfoRow } from '../calm/Info';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import type { RingKind } from '../calm/ring';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useLiveReload } from '../hooks/useLiveReload';
import { usePullChanges } from '../hooks/usePullChanges';
import { useI18n } from '../i18n';
import { ActionDialog, BUTTON as KIT_BUTTON, PRIMARY as KIT_PRIMARY } from '../screens/members/ActionDialog';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { ConditionTree } from './ConditionTree';
import { ConfirmDanger } from './ConfirmDanger';
import { type HistoryLoad, MergeHistory } from './MergeHistory';
import { Reason, STATE_RING } from './parts';
import '../../core/i18n/lazy/merge';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
const PRIMARY = `${KIT_PRIMARY} self-start`;
const SHORT = 12;

/** The ring of the line of state. */
const LINE_RING: Readonly<Record<Line, RingKind>> = { ...STATE_RING, closed: 'cancel', waits: 'wait' };
/** The ended states at the shown head: the line says the reason and what happens next. */
const ENDED: readonly Line[] = ['refused', 'failed', 'cancelled'];
/** The reasons of a merge that waits after a refusal that may hide it (`executor.UNCONFIRMED_WAITING`): a stop of it
 * lets the hub's facts decide first, so it ends merged where they show the merge. */
const UNCONFIRMED: readonly string[] = ['merge_unconfirmed', 'merge_unconfirmed_workflows'];
/** A label of the target's lines (the design's field label). */
const TERM = 'text-xs font-medium text-gray-600';

/** Whether the page is visible (the live progress reads only then). */
function useVisible(): boolean {
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden');
  useEffect(() => {
    const changed = () => setVisible(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', changed);
    return () => document.removeEventListener('visibilitychange', changed);
  }, []);
  return visible;
}

type Load<T> =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly value: T }
  | { readonly kind: 'failed'; readonly code: string };

function Head({ sha }: { readonly sha: string }) {
  const { t } = useI18n();
  return (
    <span className="flex min-w-0 flex-col">
      <code className="font-mono text-xs" data-testid="merge.target.head" data-sha={sha}>
        {sha.slice(0, SHORT)}
      </code>
      <details className="text-xs text-gray-500">
        <summary className="min-h-11 cursor-pointer py-3">{t('merge.target.head.full')}</summary>
        <code className="font-mono [overflow-wrap:anywhere]" data-testid="merge.target.head.full">
          {sha}
        </code>
      </details>
    </span>
  );
}

function Target({ target }: { readonly target: MergeTarget }) {
  const { t } = useI18n();
  return (
    // the design's label and value lines: the label in the quiet 12 px, the value beside it, 8 px between the lines
    <dl
      className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-baseline gap-x-4 gap-y-2 text-sm"
      data-testid="merge.target"
    >
      <dt className={TERM}>{t('merge.target.pull')}</dt>
      <dd className="min-w-0 font-mono text-xs [overflow-wrap:anywhere]" data-testid="merge.target.pull">
        {`${target.repo}#${target.number}`}
      </dd>
      <dt className={TERM}>{t('merge.target.base')}</dt>
      <dd className="min-w-0 font-mono text-xs" data-testid="merge.target.base">
        {target.base}
      </dd>
      <dt className={TERM}>{t('merge.target.head')}</dt>
      <dd className="min-w-0">
        <Head sha={target.headSha} />
      </dd>
      {target.readAt !== null && (
        <>
          <dt className={TERM}>{t('merge.target.read_at')}</dt>
          <dd className="min-w-0">
            <TimeLabel at={Date.parse(target.readAt)} testId="merge.target.read_at" />
          </dd>
        </>
      )}
    </dl>
  );
}

/** The one line of state, with the reason of an ended merge and what happens next. */
function StateLine({ target, request }: { readonly target: MergeTarget; readonly request: MergeRequest | null }) {
  const { t, locale } = useI18n();
  const line = lineOf(target, request);
  const at = line === 'merged' && target.mergedAt !== null ? Date.parse(target.mergedAt) : NaN;
  const label = Number.isNaN(at)
    ? t(`merge.line.${line}`)
    : t('merge.line.merged_at', { time: exactTime(at, { locale, timeZone: localTimeZone() }) });
  const ended = ENDED.includes(line);
  return (
    <div className="flex min-w-0 flex-col gap-2" role="status" aria-live="polite">
      <StateLabel label={label} ring={LINE_RING[line]} wrap code={line} testId="merge.line" />
      {ended && request !== null && request.reason !== null && (
        <Reason code={request.reason} testId="merge.request.reason" />
      )}
      {ended && (
        <p className="m-0 text-sm text-gray-600" data-testid="merge.line.next">
          {t('merge.line.next')}
        </p>
      )}
    </div>
  );
}

/** The merge of this pull request the hub queued, its decision history and its stop. */
function Current({
  place,
  request,
  said,
  history,
  onRetryHistory,
  mayCancel,
  onCancel,
  busy,
}: {
  readonly place: { readonly org: string; readonly wg: string; readonly repo: string; readonly number: number };
  readonly request: MergeRequest;
  /** Whether the line of state above says this merge: its state is then not said twice. */
  readonly said: boolean;
  readonly history: HistoryLoad;
  readonly onRetryHistory: () => void;
  readonly mayCancel: boolean;
  readonly onCancel: () => void;
  readonly busy: boolean;
}) {
  const { t, locale } = useI18n();
  const headingId = useId();
  const live = isLive(request);
  const behind = request.waits_behind;
  const at = (time: string) => exactTime(Date.parse(time), { locale, timeZone: localTimeZone() });
  return (
    // the merge as one row of the card (its name, what started it, its stop), set apart by a line
    <section
      className="flex min-w-0 flex-col gap-4 border-t border-gray-200 pt-4"
      aria-labelledby={headingId}
      data-testid="merge.request"
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <InfoRow
          info={
            live && (
              <Info topic={t('merge.request.title')} testId="merge.request.info">
                {t('merge.progress.live')}
              </Info>
            )
          }
        >
          <h3 id={headingId} className="m-0 text-sm font-semibold text-gray-900">
            {t('merge.request.title')}
          </h3>
        </InfoRow>
        <p
          role="status"
          aria-live="polite"
          className="m-0 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-sm"
          data-testid="merge.request.state"
          data-state={request.state}
          data-origin={request.origin}
        >
          {!said && <StateLabel label={t(`merge.state.${request.state}`)} ring={STATE_RING[request.state]} wrap />}
          <span className="text-gray-600">{t(`merge.origin.${request.origin}`)}</span>
          {request.cancel_requested && live && (
            <span className="basis-full text-gray-600" data-testid="merge.request.cancel_requested">
              {/* a merge that waits after a refusal that may hide it: the hub's facts decide before the stop */}
              {t(
                request.reason !== null && UNCONFIRMED.includes(request.reason)
                  ? 'merge.state.cancel_requested_unconfirmed'
                  : 'merge.state.cancel_requested',
              )}
            </span>
          )}
        </p>
        {live && mayCancel && !request.cancel_requested && (
          // the stop in the row's menu, behind the confirmation that says what it does
          <span className="ml-auto">
            <ConfirmDanger
              label={t('merge.cancel')}
              name={`${request.repo}#${request.number}`}
              row
              question={t('merge.cancel.question', { pull: `${request.repo}#${request.number}`, base: request.base })}
              busy={busy}
              onConfirm={onCancel}
              testId="merge.cancel"
            />
          </span>
        )}
      </div>
      {request.reason !== null && !(said && ENDED.includes(request.state)) && (
        <Reason code={request.reason} testId="merge.request.reason" />
      )}
      {behind !== undefined && (
        <p className="m-0 text-sm text-gray-600" data-testid="merge.request.waits_behind" data-number={behind.number}>
          {t('merge.request.waits_behind', {
            number: String(behind.number),
            since: at(behind.since),
            waits: at(behind.waits_since),
            turn: at(behind.turn_by),
          })}
        </p>
      )}
      {request.merge_sha !== null && (
        <p className="m-0 font-mono text-xs text-gray-600" data-testid="merge.request.merge_sha">
          {t('merge.merge_commit', { sha: request.merge_sha.slice(0, SHORT) })}
        </p>
      )}
      <MergeHistory place={place} history={history} onRetry={onRetryHistory} />
    </section>
  );
}

/** The section for one workgroup that links the pull request (module comment). */
export function MergeRequestSection({
  org,
  wg,
  repo,
  number,
  onAnswered,
}: {
  readonly org: string;
  readonly wg: string;
  readonly repo: string;
  readonly number: number;
  /** Told with the workgroup once every first read of the card is answered, also by a failure. */
  readonly onAnswered?: (wg: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const headingId = useId();
  const visible = useVisible();
  const { state: log, userId } = useOrgView(org);
  const directory = useDirectory(org, log !== null);
  const admin = log !== null && userId !== null && log.isAdmin(userId);
  // whom the hub lets ask here: write access, or an admin while the workgroup is not archived (`grants.may_ask`)
  const asker = log !== null && userId !== null && (log.canWriteWg(userId, wg) || (admin && log.writable(wg)));
  const [target, setTarget] = useState<Load<MergeTarget>>({ kind: 'loading' });
  // the last tree read, whatever head and base it is of, and the code of the newest read when that one failed
  const [tree, setTree] = useState<Tree | null>(null);
  const [treeFailed, setTreeFailed] = useState<string | null>(null);
  const [current, setCurrent] = useState<MergeRequest | null>(null);
  // the last read history with the request and the state it was read for: a new state reads it again
  const [historyRead, setHistoryRead] = useState<{
    readonly key: string;
    readonly id: string;
    readonly load: HistoryLoad;
  } | null>(null);
  const [historyAttempt, setHistoryAttempt] = useState(0);
  const [readFailed, setReadFailed] = useState<string | null>(null);
  // every finished read of the request, also a failed one: the next tick of the live progress follows each
  const [reads, setReads] = useState(0);
  // the request and ended state the target was read again for
  const [targetAfter, setTargetAfter] = useState<string | null>(null);
  // the request this page saw waiting or running
  const [followed, setFollowed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [refusal, setRefusal] = useState<{ readonly reason: string | null; readonly code: string } | null>(null);
  // the release a person is asked to approve: exactly the target shown when the dialog opened
  const [approving, setApproving] = useState<MergeTarget | null>(null);
  // the key of the approval sent last and its head: a retry after a lost answer is the same one (ADR-1660 section 2)
  const [sent, setSent] = useState<{ readonly headSha: string; readonly key: string } | null>(null);
  // counts the changes of the merge made here: a read begun before one never overwrites its answer
  const changes = useRef(0);
  // the reads of the target and of the tree asked, and the newest one shown: an older answer never replaces a newer one
  const targets = useRef({ asked: 0, shown: 0 });
  const trees = useRef({ asked: 0, shown: 0 });

  // a target or a tree read fine stays when a later read fails; the failure is said only where there is none, for the
  // tree: none of the head and base shown
  const fetchTree = useCallback(() => {
    const mine = ++trees.current.asked;
    return loadConditions(app.tasks, wg, repo, number).then(
      (value) => {
        if (mine < trees.current.shown) return;
        trees.current.shown = mine;
        setTree(value);
        setTreeFailed(null);
      },
      (caught: unknown) => {
        if (mine > trees.current.shown) setTreeFailed(requestErrorCode(caught));
      },
    );
  }, [app, wg, repo, number]);
  // only an open pull request has conditions: they are read with each read of its target
  const fetchTarget = useCallback(() => {
    const mine = ++targets.current.asked;
    return loadTarget(app.tasks, org, wg, repo, number).then(
      (value) => {
        if (mine < targets.current.shown) return undefined;
        targets.current.shown = mine;
        setTarget({ kind: 'ready', value });
        return value.state === 'open' ? fetchTree() : undefined;
      },
      (caught: unknown) =>
        setTarget((shown) => (shown.kind === 'ready' ? shown : { kind: 'failed', code: requestErrorCode(caught) })),
    );
  }, [app, org, wg, repo, number, fetchTree]);

  const readTarget = useCallback(() => {
    setTarget({ kind: 'loading' });
    void fetchTarget();
  }, [fetchTarget]);

  // the pull request's newest merge: the one that waits or runs, else the one that ended last
  const readRequest = useCallback((): Promise<void> => {
    const begun = changes.current;
    return newestRequest(app.tasks, wg, repo, number).then(
      (found) => {
        setReads((value) => value + 1);
        if (begun !== changes.current) return;
        setCurrent(found);
        if (found !== null && isLive(found)) setFollowed(found.id);
        setReadFailed(null);
      },
      // the last answer stays; the next tick reads again
      (caught: unknown) => {
        setReadFailed(requestErrorCode(caught));
        setReads((value) => value + 1);
      },
    );
  }, [app, wg, repo, number]);

  useEffect(() => {
    void fetchTarget();
    void readRequest();
  }, [fetchTarget, readRequest]);

  // the hub said that something changed: read everything again, one read at a time (module comment)
  const following = useRef({ runs: false, again: false });
  const follow = useCallback(async () => {
    const state = following.current;
    state.again = true;
    if (state.runs) return;
    state.runs = true;
    try {
      while (state.again) {
        state.again = false;
        // each read says its own failure; one that ends in an error stops neither the other nor the next ones
        await Promise.allSettled([fetchTarget(), readRequest()]);
      }
    } finally {
      state.runs = false;
    }
  }, [fetchTarget, readRequest]);
  const pulls = usePullChanges(org);
  // the frames and the visibility the card has read for: a hidden page reads nothing and catches up when it is back
  const readFor = useRef({ pulls, visible });
  useEffect(() => {
    const before = readFor.current;
    readFor.current = { pulls, visible };
    if (visible && (before.pulls !== pulls || !before.visible)) void follow();
  }, [pulls, visible, follow]);
  useLiveReload(app.store, () => {
    if (visible) void follow();
  });

  // the history of the request, read again when its state changed or on "Read again"; a history read for another
  // request is never shown for this one
  const currentId = current?.id ?? null;
  const createdAt = current?.created_at ?? null;
  const historyKey = current === null ? null : `${current.id} ${current.state} ${historyAttempt}`;
  const readKey = historyRead?.key ?? null;
  useEffect(() => {
    if (currentId === null || createdAt === null || historyKey === null || historyKey === readKey) return undefined;
    let live = true;
    loadHistory(app.tasks, org, wg, { id: currentId, created_at: createdAt }, OVERVIEW_LIMIT).then(
      (value) => live && setHistoryRead({ key: historyKey, id: currentId, load: { kind: 'ready', value } }),
      (caught: unknown) =>
        live &&
        setHistoryRead({ key: historyKey, id: currentId, load: { kind: 'failed', code: requestErrorCode(caught) } }),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, currentId, createdAt, historyKey, readKey]);
  const history: HistoryLoad =
    historyRead !== null && historyRead.id === currentId ? historyRead.load : { kind: 'loading' };

  // the target with the conditions of an open pull request, and the merge with its history
  const answered =
    target.kind !== 'loading' &&
    !(target.kind === 'ready' && target.value.state === 'open' && tree === null && treeFailed === null) &&
    reads > 0 &&
    (current === null || history.kind !== 'loading');
  useEffect(() => {
    if (answered) onAnswered?.(wg);
  }, [answered, onAnswered, wg]);

  // the live progress: read again while the request waits or runs and the page is visible
  const wait = nextReadIn(current, visible);
  useEffect(() => {
    if (wait === null || current === null) return undefined;
    const timer = window.setTimeout(() => void readRequest(), wait);
    return () => window.clearTimeout(timer);
  }, [wait, current, readRequest, reads]);

  // the net for a lost frame: while the pull request is open and no merge waits or runs, both are read again
  const watching = visible && !busy && wait === null && target.kind === 'ready' && target.value.state === 'open';
  useEffect(() => {
    if (!watching) return undefined;
    const timer = window.setTimeout(() => {
      void fetchTarget();
      void readRequest();
    }, WATCH_MS);
    return () => window.clearTimeout(timer);
  }, [watching, fetchTarget, readRequest, reads]);

  // an ended request changed the pull request (merged, or a new head may follow): read the target again once
  // only a request this page followed while it waited or ran: a request that had ended before the page opened changes
  // nothing the first read of the target did not see
  const endedKey =
    current !== null && !isLive(current) && followed === current.id ? `${current.id} ${current.state}` : null;
  useEffect(() => {
    if (endedKey === null || endedKey === targetAfter) return undefined;
    let live = true;
    void fetchTarget().then(() => live && setTargetAfter(endedKey));
    return () => {
      live = false;
    };
  }, [fetchTarget, endedKey, targetAfter]);

  // a person's approval of the release of exactly `value`; a refusal is said on the card
  const approve = async (value: MergeTarget) => {
    setBusy(true);
    setRefusal(null);
    const key = sent !== null && sent.headSha === value.headSha ? sent.key : uuid7(app.tasks.now());
    setSent({ headSha: value.headSha, key });
    try {
      const request = await requestMerge(app.tasks, value, key);
      changes.current += 1;
      setFollowed(request.id);
      setSent(null);
      setCurrent(request);
    } catch (caught) {
      const code = requestErrorCode(caught);
      const reason = mergeErrorReason(caught);
      setRefusal({ reason, code });
      // the hub answered: the next approval is a new one; a lost answer keeps the key for the same one
      if (code !== 'unavailable') setSent(null);
      // a moved head or base: read the target again, and the next approval is of what is shown then
      if (reason === 'stale_head' || reason === 'base_mismatch' || reason === 'not_open') readTarget();
      // the merge is queued already: show it
      if (reason === 'duplicate') await readRequest();
    } finally {
      setBusy(false);
    }
  };

  const cancel = async (id: string) => {
    setBusy(true);
    setRefusal(null);
    try {
      const stopped = await cancelRequest(app.tasks, wg, id);
      changes.current += 1;
      setCurrent(stopped);
    } catch (caught) {
      setRefusal({ reason: mergeErrorReason(caught), code: requestErrorCode(caught) });
    } finally {
      setBusy(false);
    }
  };

  const liveRequest = current !== null && isLive(current);
  const ready = target.kind === 'ready' ? target.value : null;
  // the open release that needs a person's approval; that of DFXswiss/agent is given in the page's production release
  const release = ready !== null && ready.state === 'open' && needsApproval(ready) ? ready : null;
  const elsewhere = release !== null && release.repo.toLowerCase() === RELEASE_REPOSITORY.toLowerCase();
  // a tree of another head or base than the target's says nothing of it: its own is on its way, or its read failed
  const ofTarget = ready !== null && tree !== null && tree.headSha === ready.headSha && tree.base === ready.base;
  const shownTree = ready !== null && ready.state === 'open' && ofTarget ? tree : null;
  const noTree = ready !== null && ready.state === 'open' && shownTree === null;
  // while the hub waits for the conditions, their answer comes first; a merge on its way or ended says so first
  const treeLeads = ready !== null && shownTree !== null && lineOf(ready, current) === 'waits';
  const said = ready !== null && current !== null && lineOf(ready, current) === current.state;
  const workgroup = directory.workgroups.get(wg) ?? t('pulls.wg.unnamed');

  return (
    <section className={CARD_SECTION} aria-labelledby={headingId} data-testid="merge.section" data-wg={wg}>
      {/* the card's title with its workgroup beside it in the quiet 12 px */}
      <InfoRow
        info={
          <Info topic={t('merge.title')} testId="merge.info">
            {t('merge.intro')}
            {t('merge.github_note')}
          </Info>
        }
      >
        <h2 id={headingId} className={`${CARD_TITLE} flex min-w-0 flex-wrap items-baseline gap-x-2`}>
          {t('merge.title')}
          <span
            className="min-w-0 text-xs font-normal tracking-normal text-gray-500 [overflow-wrap:anywhere]"
            data-testid="merge.workgroup"
          >
            {t('merge.workgroup', { name: workgroup })}
          </span>
        </h2>
      </InfoRow>
      {target.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-600" data-testid="merge.target.loading">
          {t('merge.target.loading')}
        </p>
      )}
      {target.kind === 'failed' && (
        <div role="alert" className="flex flex-col gap-2" data-testid="merge.target.failed" data-code={target.code}>
          <p className="text-sm text-red-800">{t('merge.target.failed')}</p>
          <button type="button" className={BUTTON} onClick={readTarget} data-testid="merge.target.retry">
            {t('merge.target.retry')}
          </button>
        </div>
      )}
      {ready !== null && (
        <>
          {!treeLeads && <StateLine target={ready} request={current} />}
          {shownTree !== null && (
            <ConditionTree
              tree={shownTree}
              place={{ org, wg, repo, number }}
              line={treeLeads ? <StateLine target={ready} request={current} /> : null}
            />
          )}
          {noTree && treeFailed === null && (
            <p role="status" className="m-0 text-sm text-gray-600" data-testid="merge.conditions.loading">
              {t('merge.tree.loading')}
            </p>
          )}
          {noTree && treeFailed !== null && (
            <div
              role="alert"
              className="flex flex-col gap-2"
              data-testid="merge.conditions.failed"
              data-code={treeFailed}
            >
              <p className="m-0 text-sm text-red-800">{t('merge.tree.failed')}</p>
              <button
                type="button"
                className={BUTTON}
                onClick={() => void fetchTree()}
                data-testid="merge.conditions.retry"
              >
                {t('merge.target.retry')}
              </button>
            </div>
          )}
          <Target target={ready} />
        </>
      )}
      {elsewhere && (
        <p className="m-0 text-sm text-gray-600" data-testid="merge.approve.elsewhere">
          {t('merge.approve.elsewhere')}
        </p>
      )}
      {release !== null && !elsewhere && asker && !liveRequest && (
        <InfoRow
          info={
            <Info topic={t('merge.condition.approval')} testId="merge.approve.info">
              {t('merge.approve.note')}
            </Info>
          }
        >
          <button
            type="button"
            className={PRIMARY}
            disabled={busy}
            onClick={() => setApproving(release)}
            data-testid="merge.approve"
          >
            {t('merge.approve', { base: release.base })}
          </button>
        </InfoRow>
      )}
      {approving !== null && (
        <ActionDialog
          title={t('merge.approve', { base: approving.base })}
          testId="merge.approve.dialog"
          confirmLabel={t('merge.approve.confirm')}
          run={() => approve(approving)}
          onDone={() => setApproving(null)}
          onClose={() => setApproving(null)}
        >
          <p className="m-0 [overflow-wrap:anywhere]" data-testid="merge.approve.question">
            {t('merge.approve.question', {
              pull: `${approving.repo}#${approving.number}`,
              base: approving.base,
              head: approving.headSha.slice(0, SHORT),
            })}
          </p>
        </ActionDialog>
      )}
      {refusal !== null && (
        <div
          role="alert"
          className="flex min-w-0 flex-col gap-2 text-sm text-red-800"
          data-testid="merge.refusal"
          data-code={refusal.code}
        >
          <p className="m-0">{t(refusal.code === 'unavailable' ? 'merge.unavailable' : 'merge.failed')}</p>
          {refusal.reason !== null && <Reason code={refusal.reason} testId="merge.refusal.reason" />}
        </div>
      )}
      {readFailed !== null && (
        <p
          role="status"
          className="text-sm text-amber-900"
          data-testid="merge.request.read_failed"
          data-code={readFailed}
        >
          {t('merge.request.read_failed')}
        </p>
      )}
      {current !== null && (
        <Current
          place={{ org, wg, repo, number }}
          request={current}
          said={said}
          history={history}
          onRetryHistory={() => setHistoryAttempt((value) => value + 1)}
          // the person who started it or an admin; a merge the hub started names no person
          mayCancel={admin || (current.actor_id !== null && current.actor_id === userId)}
          onCancel={() => void cancel(current.id)}
          busy={busy}
        />
      )}
    </section>
  );
}
