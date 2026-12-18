// "Merge through the hub" of one pull request (ADR-1660; contracts/changes/HUB-MERGE-REQUESTS.md): shown on the page of
// the pull request for each workgroup that links it, named with that workgroup, only while the hub has the switch
// `merge_requests` on.
//
// - The exact target as the hub's own reader keeps it: the pull request, the base and the head (12 digits, the whole
//   head on request) and when the hub read it. Nothing is read from GitHub.
// - A person with write access to the workgroup confirms exactly that head into that base (one checkbox), a release base
//   once more as a release (a second one), and asks the hub. The hub checks the grant, the head and everything else again
//   and pins the request; a refusal is said in words with its code on request. A moved head reads the target again and
//   asks for a new confirmation; a lost answer keeps its idempotency key, so asking again is the same request; a
//   duplicate shows the open request.
// - Without write access the section says why and offers no control (the hub would refuse it anyway). It never offers a
//   GitHub merge or names a GitHub command: GitHub's merge button is not used, whatever the person's role there.
// - The request of this pull request (the person's own or anybody's, also the hub's): its state in words, who or what
//   decided it (a person, or automatically by auto-merge, a merge order or the coordinator), its reason, and its
//   decision history from the audit the hub writes (`core/merges/api.ts` `loadHistory`); read again every few seconds
//   while it waits or runs and the page is visible (`core/merges/live.ts`), the history again when its state changed.
//   Its requester or an admin cancels it.
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { uuid7 } from '../../core/encoding/ids';
import {
  cancelRequest,
  findRequest,
  type History,
  listRequests,
  loadHistory,
  loadTarget,
  mergeErrorReason,
  type MergeTarget,
  requestMerge,
} from '../../core/merges/api';
import { nextReadIn, requestOf } from '../../core/merges/live';
import { isLive, type MergeEvent, type MergeRequest, reasonKey } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import { Disclosure } from '../calm/Disclosure';
import { OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import { TimeLabel } from '../calm/TimeLabel';
import type { RowProps } from '../lists/WindowedList';
import { useI18n } from '../i18n';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { ConfirmDanger } from './ConfirmDanger';
import { PersonName } from './parts';
import '../../core/i18n/lazy/merge';

const BUTTON =
  'min-h-11 self-start rounded border border-gray-400 px-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 disabled:opacity-60';
const PRIMARY =
  'min-h-11 self-start rounded bg-blue-700 px-4 text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700 disabled:opacity-60';
const SHORT = 12;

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

/** A reason in words, its code on request (calm pages C8). */
function Reason({ code, testId }: { readonly code: string; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <span className="flex flex-col" data-testid={testId} data-reason={code}>
      <span>{t(reasonKey(code))}</span>
      <details className="text-xs text-gray-700">
        <summary className="min-h-11 cursor-pointer py-3">{t('merge.reason')}</summary>
        {t('merge.reason.code', { code })}
      </details>
    </span>
  );
}

function Head({ sha }: { readonly sha: string }) {
  const { t } = useI18n();
  return (
    <span className="flex flex-col">
      <code className="font-mono" data-testid="merge.target.head" data-sha={sha}>
        {sha.slice(0, SHORT)}
      </code>
      <details className="text-xs">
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
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm" data-testid="merge.target">
      <dt className="font-medium">{t('merge.target.pull')}</dt>
      <dd data-testid="merge.target.pull">{`${target.repo}#${target.number}`}</dd>
      <dt className="font-medium">{t('merge.target.base')}</dt>
      <dd data-testid="merge.target.base">{target.base}</dd>
      <dt className="font-medium">{t('merge.target.head')}</dt>
      <dd>
        <Head sha={target.headSha} />
      </dd>
      {target.readAt !== null && (
        <>
          <dt className="font-medium">{t('merge.target.read_at')}</dt>
          <dd className="text-gray-700">
            <TimeLabel at={Date.parse(target.readAt)} testId="merge.target.read_at" />
          </dd>
        </>
      )}
    </dl>
  );
}

/** A transition of the history with what its row needs. */
interface HistoryItem {
  readonly org: string;
  readonly event: MergeEvent;
  readonly index: number;
}

const historyItemKey = (item: HistoryItem): string => `${item.event.at} ${item.index}`;

/** One transition of the decision history: when, the state it led to, who (a person by name, never the bare ID, or
 *  the hub), the attempt and the reason. */
function HistoryRow({ item }: RowProps<HistoryItem>) {
  const { org, event } = item;
  const { t } = useI18n();
  return (
    <div className="flex flex-col gap-0.5 px-3 py-2 text-sm" data-testid="merge.history.row" data-state={event.state}>
      <span className="flex flex-wrap gap-x-2">
        <TimeLabel at={Date.parse(event.at)} testId="merge.history.at" />
        <span className="font-medium">{t(`merge.state.${event.state}`)}</span>
        {event.actorKind === 'user' && event.actorId !== null ? (
          <PersonName org={org} id={event.actorId} testId="merge.history.person" />
        ) : (
          <span>{t('merge.history.by.hub')}</span>
        )}
        {event.attempts > 0 && (
          <span data-testid="merge.history.attempt">
            {t('merge.history.attempt', { attempt: String(event.attempts) })}
          </span>
        )}
      </span>
      {event.reason !== null && <Reason code={event.reason} testId="merge.history.reason" />}
    </div>
  );
}

function HistoryView({
  org,
  history,
  onRetry,
}: {
  readonly org: string;
  readonly history: Load<History>;
  readonly onRetry: () => void;
}) {
  const { t } = useI18n();
  if (history.kind === 'loading') return null;
  if (history.kind === 'failed')
    return (
      <div role="alert" className="flex flex-col gap-2" data-testid="merge.history.failed" data-code={history.code}>
        <p className="text-sm text-red-800">{t('merge.history.failed')}</p>
        <button type="button" className={BUTTON} onClick={onRetry} data-testid="merge.history.retry">
          {t('merge.target.retry')}
        </button>
      </div>
    );
  if (history.value.kind === 'refused')
    return (
      <p className="text-sm text-gray-700" data-testid="merge.history.refused" data-code={history.value.code}>
        {t('merge.history.refused')}
      </p>
    );
  const { events, cut } = history.value;
  // the newest ten transitions on the page, the older ones in place on request (calm pages C3); oldest first in each
  const items = events.map((event, index) => ({ org, event, index }));
  const older = items.slice(0, Math.max(0, items.length - OVERVIEW_LIMIT));
  const newest = items.slice(older.length);
  return (
    <>
      {events.length === 0 ? (
        <p className="text-sm text-gray-700" data-testid="merge.history.empty">
          {t('merge.history.empty')}
        </p>
      ) : (
        <>
          {older.length > 0 && (
            <Disclosure summary={t('merge.history.all', { count: String(items.length) })} testId="merge.history.all">
              <OverviewList
                items={older}
                getKey={historyItemKey}
                Row={HistoryRow}
                label={t('merge.history')}
                limit={older.length}
                testId="merge.history.older"
              />
            </Disclosure>
          )}
          <OverviewList
            items={newest}
            getKey={historyItemKey}
            Row={HistoryRow}
            label={t('merge.history')}
            testId="merge.history"
          />
        </>
      )}
      {cut && (
        <p className="text-xs text-gray-700" data-testid="merge.history.cut">
          {t('merge.history.cut')}
        </p>
      )}
    </>
  );
}

/** The request of this pull request, its decision history and its cancel. */
function Current({
  org,
  request,
  history,
  onRetryHistory,
  mayCancel,
  onCancel,
  busy,
}: {
  readonly org: string;
  readonly request: MergeRequest;
  readonly history: Load<History>;
  readonly onRetryHistory: () => void;
  readonly mayCancel: boolean;
  readonly onCancel: () => void;
  readonly busy: boolean;
}) {
  const { t } = useI18n();
  const headingId = useId();
  const live = isLive(request);
  return (
    <section className="flex flex-col gap-2" aria-labelledby={headingId} data-testid="merge.request">
      <h3 id={headingId} className="text-sm font-semibold">
        {t('merge.request.title')}
      </h3>
      <p
        role="status"
        aria-live="polite"
        className="text-sm"
        data-testid="merge.request.state"
        data-state={request.state}
        data-origin={request.origin}
      >
        <span className="font-medium">{t(`merge.state.${request.state}`)}</span>
        {' – '}
        {t(`merge.origin.${request.origin}`)}
        {request.cancel_requested && live && (
          <span className="block" data-testid="merge.request.cancel_requested">
            {t('merge.state.cancel_requested')}
          </span>
        )}
      </p>
      {request.reason !== null && <Reason code={request.reason} testId="merge.request.reason" />}
      {request.merge_sha !== null && (
        <p className="text-sm" data-testid="merge.request.merge_sha">
          {t('merge.merge_commit', { sha: request.merge_sha.slice(0, SHORT) })}
        </p>
      )}
      {live && <p className="text-xs text-gray-700">{t('merge.progress.live')}</p>}
      <h4 className="text-sm font-semibold">{t('merge.history')}</h4>
      <HistoryView org={org} history={history} onRetry={onRetryHistory} />
      {live && mayCancel && !request.cancel_requested && (
        <ConfirmDanger
          label={t('merge.cancel')}
          menuLabel={`${t('merge.cancel')}: ${request.repo}#${request.number}`}
          question={t('merge.cancel.question', { pull: `${request.repo}#${request.number}`, base: request.base })}
          busy={busy}
          onConfirm={onCancel}
          testId="merge.cancel"
        />
      )}
    </section>
  );
}

/** The section for one workgroup that links the pull request (module comment). */
export function MergeRequestSection({
  org,
  wg,
  repo,
  number,
}: {
  readonly org: string;
  readonly wg: string;
  readonly repo: string;
  readonly number: number;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const headingId = useId();
  const visible = useVisible();
  const { state: log, userId } = useOrgView(org);
  const directory = useDirectory(org, log !== null);
  const writer = log !== null && userId !== null && log.canWriteWg(userId, wg);
  const admin = log !== null && userId !== null && log.isAdmin(userId);
  const [target, setTarget] = useState<Load<MergeTarget>>({ kind: 'loading' });
  const [current, setCurrent] = useState<MergeRequest | null>(null);
  // the last read history with the request and the state it was read for: a new state reads it again
  const [historyRead, setHistoryRead] = useState<{
    readonly key: string;
    readonly id: string;
    readonly load: Load<History>;
  } | null>(null);
  const [historyAttempt, setHistoryAttempt] = useState(0);
  const [readFailed, setReadFailed] = useState<string | null>(null);
  // every finished read of the request, also a failed one: the next tick of the live progress follows each
  const [reads, setReads] = useState(0);
  // the request and ended state the target was read again for
  const [targetAfter, setTargetAfter] = useState<string | null>(null);
  // the request this page saw waiting or running
  const [followed, setFollowed] = useState<string | null>(null);
  const [exact, setExact] = useState(false);
  const [release, setRelease] = useState(false);
  const [busy, setBusy] = useState(false);
  const [refusal, setRefusal] = useState<{ readonly reason: string | null; readonly code: string } | null>(null);
  // the key of the request asked last: a retry after a lost answer is the same request (ADR-1660 section 2)
  const [key, setKey] = useState<string | undefined>(undefined);

  const fetchTarget = useCallback(
    () =>
      loadTarget(app.tasks, org, wg, repo, number).then(
        (value) => setTarget({ kind: 'ready', value }),
        (caught: unknown) => setTarget({ kind: 'failed', code: requestErrorCode(caught) }),
      ),
    [app, org, wg, repo, number],
  );

  // a new read of the target asks for a new confirmation: the head may have moved
  const readTarget = useCallback(() => {
    setTarget({ kind: 'loading' });
    setExact(false);
    setRelease(false);
    setKey(undefined);
    void fetchTarget();
  }, [fetchTarget]);

  const readRequest = useCallback(
    (known: MergeRequest | null): Promise<void> =>
      (known !== null
        ? findRequest(app.tasks, wg, known.id)
        : listRequests(app.tasks, wg).then((list) => requestOf(list.requests, repo, number))
      ).then(
        (found) => {
          setCurrent(found);
          if (found !== null && isLive(found)) setFollowed(found.id);
          setReadFailed(null);
          setReads((value) => value + 1);
        },
        // the last answer stays; the next tick reads again
        (caught: unknown) => {
          setReadFailed(requestErrorCode(caught));
          setReads((value) => value + 1);
        },
      ),
    [app, wg, repo, number],
  );

  useEffect(() => {
    void fetchTarget();
    void readRequest(null);
  }, [fetchTarget, readRequest]);

  // the history of the request, read again when its state changed or on "Read again"; a history read for another
  // request is never shown for this one
  const currentId = current?.id ?? null;
  const createdAt = current?.created_at ?? null;
  const historyKey = current === null ? null : `${current.id} ${current.state} ${historyAttempt}`;
  const readKey = historyRead?.key ?? null;
  useEffect(() => {
    if (currentId === null || createdAt === null || historyKey === null || historyKey === readKey) return undefined;
    let live = true;
    loadHistory(app.tasks, org, wg, { id: currentId, created_at: createdAt }).then(
      (value) => live && setHistoryRead({ key: historyKey, id: currentId, load: { kind: 'ready', value } }),
      (caught: unknown) =>
        live &&
        setHistoryRead({ key: historyKey, id: currentId, load: { kind: 'failed', code: requestErrorCode(caught) } }),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, currentId, createdAt, historyKey, readKey]);
  const history: Load<History> =
    historyRead !== null && historyRead.id === currentId ? historyRead.load : { kind: 'loading' };

  // the live progress: read again while the request waits or runs and the page is visible
  const wait = nextReadIn(current, visible);
  useEffect(() => {
    if (wait === null || current === null) return undefined;
    const timer = window.setTimeout(() => void readRequest(current), wait);
    return () => window.clearTimeout(timer);
  }, [wait, current, readRequest, reads]);

  // an ended request changed the pull request (merged, or a new head may follow): read the target again once
  // only a request this page followed while it waited or ran: a request that had ended before the page opened changes
  // nothing the first read of the target did not see
  const endedKey =
    current !== null && !isLive(current) && followed === current.id ? `${current.id} ${current.state}` : null;
  // the target the person sees and confirms, for the read after an ended request
  const shownTarget = useRef<MergeTarget | null>(null);
  useEffect(() => {
    shownTarget.current = target.kind === 'ready' ? target.value : null;
  }, [target]);
  useEffect(() => {
    if (endedKey === null || endedKey === targetAfter) return undefined;
    let live = true;
    loadTarget(app.tasks, org, wg, repo, number).then(
      (value) => {
        if (!live) return;
        // another base or head than the one shown: a confirmation of the one shown never counts for it
        const shown = shownTarget.current;
        if (shown === null || shown.base !== value.base || shown.headSha !== value.headSha) {
          setExact(false);
          setRelease(false);
          setKey(undefined);
        }
        setTarget({ kind: 'ready', value });
        setTargetAfter(endedKey);
      },
      (caught: unknown) => {
        if (!live) return;
        // a target read fine stays; the failure is said only where there is none
        if (shownTarget.current === null) setTarget({ kind: 'failed', code: requestErrorCode(caught) });
        setTargetAfter(endedKey);
      },
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, repo, number, endedKey, targetAfter]);

  const ask = async (value: MergeTarget) => {
    setBusy(true);
    setRefusal(null);
    const chosen = key ?? uuid7(app.tasks.now());
    setKey(chosen);
    try {
      const request = await requestMerge(app.tasks, value, chosen);
      setFollowed(request.id);
      setKey(undefined);
      setExact(false);
      setRelease(false);
      setCurrent(request);
    } catch (caught) {
      const code = requestErrorCode(caught);
      const reason = mergeErrorReason(caught);
      setRefusal({ reason, code });
      // the hub answered: the next ask is a new request; a lost answer keeps the key for the same request
      if (code !== 'unavailable') setKey(undefined);
      // a moved head or base: read the target again and confirm anew
      if (reason === 'stale_head' || reason === 'base_mismatch' || reason === 'not_open') readTarget();
      // another request of the pull request is open: show it
      if (reason === 'duplicate') await readRequest(null);
    } finally {
      setBusy(false);
    }
  };

  const cancel = async (id: string) => {
    setBusy(true);
    setRefusal(null);
    try {
      setCurrent(await cancelRequest(app.tasks, wg, id));
    } catch (caught) {
      setRefusal({ reason: mergeErrorReason(caught), code: requestErrorCode(caught) });
    } finally {
      setBusy(false);
    }
  };

  const liveRequest = current !== null && isLive(current);
  const ready = target.kind === 'ready' ? target.value : null;
  // the target a new request may be asked for: an open pull request without a live request, for a writer
  const askable = writer && ready !== null && ready.state === 'open' && !liveRequest ? ready : null;
  const confirmed = exact && (ready === null || !ready.release || release);
  const workgroup = directory.workgroups.get(wg) ?? t('pulls.wg.unnamed');

  return (
    <section
      className="flex flex-col gap-3 rounded border border-gray-300 p-3"
      aria-labelledby={headingId}
      data-testid="merge.section"
      data-wg={wg}
    >
      <h2 id={headingId} className="text-base font-semibold">
        {t('merge.title')}
        <span className="block text-sm font-normal" data-testid="merge.workgroup">
          {t('merge.workgroup', { name: workgroup })}
        </span>
      </h2>
      <p className="text-sm text-gray-800">{t('merge.intro')}</p>
      <p className="text-sm text-gray-800" data-testid="merge.github_note">
        {t('merge.github_note')}
      </p>
      {target.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-700" data-testid="merge.target.loading">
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
          <h3 className="text-sm font-semibold">{t('merge.target')}</h3>
          <Target target={ready} />
          {ready.state !== 'open' && (
            <p className="text-sm text-gray-800" data-testid="merge.target.not_open">
              {t('merge.target.not_open')}
            </p>
          )}
          {ready.state === 'open' && ready.draft && (
            <p className="text-sm text-amber-900" data-testid="merge.target.draft">
              {t('merge.target.draft')}
            </p>
          )}
        </>
      )}
      {!writer && (
        <p className="text-sm text-gray-800" data-testid="merge.no_write">
          {t('merge.no_write')}
        </p>
      )}
      {askable !== null && (
        <form
          className="flex flex-col gap-2"
          data-testid="merge.form"
          onSubmit={(event) => {
            event.preventDefault();
            if (confirmed && !busy) void ask(askable);
          }}
        >
          <label className="flex min-h-11 items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-1 h-5 w-5"
              checked={exact}
              onChange={(event) => setExact(event.target.checked)}
              data-testid="merge.confirm.exact"
            />
            <span>{t('merge.confirm.exact')}</span>
          </label>
          {askable.release && (
            <>
              <label className="flex min-h-11 items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-1 h-5 w-5"
                  checked={release}
                  onChange={(event) => setRelease(event.target.checked)}
                  data-testid="merge.confirm.release"
                />
                <span>{t('merge.confirm.release', { base: askable.base })}</span>
              </label>
              <p className="text-xs text-gray-700">{t('merge.confirm.release.note')}</p>
            </>
          )}
          <button type="submit" className={PRIMARY} disabled={!confirmed || busy} data-testid="merge.ask">
            {busy ? t('merge.requesting') : t('merge.request')}
          </button>
        </form>
      )}
      {refusal !== null && (
        <div
          role="alert"
          className="flex flex-col gap-1 text-sm text-red-800"
          data-testid="merge.refusal"
          data-code={refusal.code}
        >
          <p>{t(refusal.code === 'unavailable' ? 'merge.unavailable' : 'merge.failed')}</p>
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
      {current === null ? (
        <p className="text-sm text-gray-700" data-testid="merge.request.none">
          {t('merge.request.none')}
        </p>
      ) : (
        <Current
          org={org}
          request={current}
          history={history}
          onRetryHistory={() => setHistoryAttempt((value) => value + 1)}
          // the requester or an admin; a request of the hub names no person
          mayCancel={admin || (current.actor_id !== null && current.actor_id === userId)}
          onCancel={() => void cancel(current.id)}
          busy={busy}
        />
      )}
    </section>
  );
}
