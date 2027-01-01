// "With your GitHub account" on the page of a pull request (ADR-3726, rule E-102): beside what the platform refuses, a
// person does what GitHub lets them do - merge, mark ready, approve, close, reopen, run a workflow again or start one.
//
// - The page of every pull request mounts it, linked by a task or not. It asks every organization of the person; for one
//   that does not keep the repository the page names the pull request (`askPull`), the hub reads it in the background
//   and the page reads the stored state (`outside`): quiet words while it waits, when GitHub did not answer, and when
//   GitHub does not show it. A read is asked for again every `ASK_MS` while the page is visible, and at once after GitHub
//   confirmed the account. The runs of the branch and the start of a workflow are there for a kept repository only; for
//   any other one the person names the run to run again (`OutsideRun`), and GitHub judges it.
// - It reads on mount, on every live frame `pulls` of the organization, on a reconnect and when the page becomes visible
//   again: also after a `404`, which a pull request the hub does not know yet answers, so a new release brings its
//   workgroup to the open page at once. Only the timer below leaves such an organization out, unless its newest read
//   failed or did not answer yet.
// - The right is GitHub's own for the person's account, which the hub reads in the background. The page names the account
//   to the hub from the person's sealed record once each time it is opened (`reportAccount`, which names a failure to
//   the person), so another account the person connected since takes the place of the old one, whose right is then
//   offered no more. For a pull request outside the kept repositories the hub reads nothing before GitHub confirmed
//   that account (`useProof`).
// - Only an account the person connected themselves counts (`useOwnAccount`). Without one the section says so and offers
//   the connection: it shows no right and offers no act, also when the hub knows the right of an account an operator
//   installed for the person. A release needs none of this (ADR-1821 section 7). For organizations that know nothing
//   else of the pull request the page says it once, in one line.
// - An act GitHub would refuse has no button: the wrong state shows nothing, a conflict or missing facts say why, a
//   missing right says so once. Every other one is offered, with the number of open conditions it passes over, and is
//   confirmed in a dialog that lists them all (`ActDialog.tsx`).
// - The newest acts with their state, read again every `EVERY_MS` while the page is visible, faster while one is being
//   written. What GitHub made of an act shows the page of the pull request itself. Of what an act passed over a row
//   shows the first ten, which is all the page reads of it, and their stored number, with the link to all of them
//   (`PassedAll.tsx`).
// - A release of DFXswiss/agent is merged with its approval (`ui/release`): the answer names the workgroup it is given
//   in, which the page hands to the release action (`onPlaces`), so that needs neither a merge grant nor a linked task.
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { meOrgs } from '../../core/account/session';
import type { PullRef } from '../../core/pulls/address';
import { ACT_KEY, deepLinkPath, LIST_KEY, PASSED_LIST } from '../../core/pulls/deeplink';
import {
  askPull,
  type Facts,
  loadAct,
  loadActs,
  loadRuns,
  type Offer,
  type Order,
  type PersonAct,
  type PersonActs as Answer,
  reportAccount,
  type Run,
  RUN_UNREAD,
  WORKFLOW,
} from '../../core/personacts/acts';
import { CARD_SECTION, CARD_TITLE, FORM_LABEL } from '../calm/Card';
import { Disclosure } from '../calm/Disclosure';
import { Info, InfoField, InfoRow } from '../calm/Info';
import { OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useFreshReload } from '../hooks/useFreshReload';
import { usePullChanges } from '../hooks/usePullChanges';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { Again, PersonName } from '../merges/parts';
import { SETTINGS_PAGES } from '../settings/pages';
import { BUTTON as KIT_BUTTON, FIELD } from '../screens/members/ActionDialog';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { ActDialog, type Asked, useActLabel } from './ActDialog';
import { useOwnAccount } from './useOwnAccount';
import { useProof } from './useProof';
import { FirstConditions, reasonText, refusalText } from './words';
import '../../core/i18n/lazy/acts';

/** How often the page reads again while it is visible, and while an act is being written. */
export const EVERY_MS = 30_000;
export const WAITING_MS = 3_000;
/** How often a visible page asks for a new read of a pull request outside the kept repositories. */
export const ASK_MS = 60_000;
const BUTTON = `${KIT_BUTTON} disabled:opacity-50`;
const LINK = 'inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline';
const SHORT = 12;
/** The refusals that say only that the pull request is in another state than the act needs, or that another place of the
 *  page has the act: nothing to show. */
const SILENT: readonly string[] = ['not_open', 'not_closed', 'not_draft', 'own_pull', 'release_approval_required'];
/** The refusals the line of the person's right says for every act at once. */
const OF_THE_RIGHT: readonly string[] = ['account_unknown', 'account_unconfirmed', 'right_unread'];

/** A workgroup of the release action (`ReleaseSection.tsx`). */
export interface OwnPlace {
  readonly org: string;
  readonly wg: string;
}

type Read = { readonly kind: 'loading' | 'absent' | 'failed' } | { readonly kind: 'ready'; readonly answer: Answer };

/** Whether the page asks the hub to read the pull request now: the organization does not keep it, or its last read is
 *  over; one that GitHub does not show the platform is asked for once per visit (`last` null: not yet). */
function asksNow(answer: Answer | null, last: number | null): boolean {
  if (last === null) return answer === null || answer.outside?.waiting === false;
  if (answer === null) return Date.now() - last >= ASK_MS;
  if (answer.outside === null || answer.outside.waiting || answer.outside.outcome === 'unknown') return false;
  return Date.now() - last >= ASK_MS;
}

/** The acts of one organization (module comment); `connected` is null until the page knows whether the person has an
 *  account of their own. */
function useActs(org: string, pull: PullRef) {
  const { app } = useAppEnv();
  const [read, setRead] = useState<Read>({ kind: 'loading' });
  const changes = usePullChanges(org);
  const absent = useRef(false);
  const asked = useRef<number | null>(null);
  // the reads started, and the one shown (as in `release/useRelease.ts`): an older answer that arrives late never replaces a
  // newer one, and a new frame never takes away the answer that is on its way
  const newest = useRef(0);
  const shown = useRef(0);
  // the hub is being asked to read the pull request: a read beside it that finds nothing or fails leaves it the word
  const asking = useRef(false);
  const load = useCallback(async () => {
    newest.current += 1;
    const mine = newest.current;
    // until this read says so again: the timer goes on while it hangs, and after it failed
    absent.current = false;
    let next: Read;
    try {
      let answer = await loadActs(app.tasks, org, pull, OVERVIEW_LIMIT);
      if (mine <= shown.current || (answer === null && asking.current)) return;
      if (asksNow(answer, asked.current)) {
        asked.current = Date.now();
        asking.current = true;
        answer = await askPull(app.tasks, org, pull, OVERVIEW_LIMIT).finally(() => {
          asking.current = false;
        });
      }
      next = answer === null ? { kind: 'absent' } : { kind: 'ready', answer };
    } catch {
      // the request's own failure comes here after it ended, so it is said
      if (asking.current) return;
      next = { kind: 'failed' };
    }
    if (mine <= shown.current) return;
    shown.current = mine;
    // only the newest read's word counts: a later one may have failed beside the request
    absent.current = next.kind === 'absent' && mine === newest.current;
    // an organization that knew nothing of the pull request says nothing of a failed read either; the timer tries again
    setRead((old) => (next.kind === 'failed' && old.kind === 'absent' ? old : next));
  }, [app, org, pull]);
  const reload = useCallback(() => void load(), [load]);
  // no answer for another pull request counts any more
  useEffect(
    () => () => {
      shown.current = newest.current;
    },
    [reload],
  );
  useEffect(() => reload(), [reload, changes]);
  // the timer leaves an absent one out: a new pull request comes by the frame alone, so no timer hides a lost one
  useFreshReload(app.store, reload, EVERY_MS, { timed: () => absent.current || reload() });
  const answer = read.kind === 'ready' ? read.answer : null;
  const waiting =
    answer !== null && (answer.outside?.waiting === true || answer.newest.some((item) => item.state === 'waiting'));
  useEffect(() => {
    if (!waiting) return undefined;
    const timer = setInterval(reload, WAITING_MS);
    return () => clearInterval(timer);
  }, [waiting, reload]);
  const account = useOwnAccount(answer !== null);
  // the page names the account once, and the hub reads its right in the background
  const named = useRef(false);
  const id = account?.id ?? null;
  const known = answer?.right.account_id;
  useEffect(() => {
    if (known === undefined || id === null || named.current) return;
    named.current = true;
    void reportAccount(app.tasks, id).then((reported) => reported && id !== known && reload());
  }, [app, known, id, reload]);
  // the hub may still know the right of another account: it is not this person's until the new one was named and read
  const own = id !== null && id === known;
  const other = id !== null && !own;
  const connected = account?.connected ?? null;
  // GitHub is asked whose the account is once the hub knows the person's own one
  const asks = connected === true && !other && answer?.right.reason === 'account_unconfirmed';
  // nothing was read for the account before: the page names the pull request again at once
  const onProven = useCallback(() => {
    asked.current = null;
    reload();
  }, [reload]);
  // by any executor of the person: one organization's own may be offline while another's is there
  const unproven = useProof(asks, null, onProven);
  return { read, reload, connected, own, other, unproven };
}

/** That no account of the person is connected, with the way to connect one. */
function Unconnected({ layout }: { readonly layout: string }) {
  const { t } = useI18n();
  return (
    <div className={`flex min-w-0 text-sm ${layout}`} data-testid="acts.right">
      <span className="text-gray-700">{t('acts.right.unconnected')}</span>
      <Link className={LINK} to={SETTINGS_PAGES.connections} data-testid="acts.connect">
        {t('acts.connect')}
      </Link>
    </div>
  );
}

/** Where an organization would say that no account is connected: `alone`, it knows nothing else of the pull request, or
 *  `beside` what it shows. */
type Notice = 'alone' | 'beside';

/** The person's right on GitHub, or that no account of theirs is connected, with the way to connect one. */
function RightLine({
  answer,
  connected,
  own,
  other,
  unproven,
}: {
  readonly answer: Answer;
  readonly connected: boolean;
  /** The person's record names an account of their own; else the right the hub knows is not said to be theirs. */
  readonly own: boolean;
  /** The right the hub knows is another account's: the one of this account is not read yet. */
  readonly other: boolean;
  /** GitHub did not confirm the connected account as the person's. */
  readonly unproven: boolean;
}) {
  const { t } = useI18n();
  const { role, reason } = other ? { role: null, reason: 'right_unread' } : answer.right;
  if (!connected) return <Unconnected layout="flex-col gap-1" />;
  if (!own && role !== null) return null;
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid="acts.right" data-role={role} data-reason={reason}>
      <span>
        <span className="text-gray-600">{t('acts.role')}</span> <strong>{t(`acts.role.${role ?? 'unread'}`)}</strong>
      </span>
      {reason !== null && (
        <span className="text-gray-700">{t(unproven ? 'acts.right.unproven' : 'acts.right.waiting')}</span>
      )}
      {unproven && (
        <Link className={LINK} to={SETTINGS_PAGES.connections} data-testid="acts.connect">
          {t('acts.connect')}
        </Link>
      )}
    </div>
  );
}

/** What a pull request outside the kept repositories says of its own read, while nothing of it is known. */
function Unread({ answer }: { readonly answer: Answer }) {
  const { t } = useI18n();
  const { waiting, outcome } = answer.outside!;
  const state = waiting ? 'waiting' : outcome === 'unknown' ? 'unknown' : 'unread';
  return (
    <p role="status" className="m-0 text-sm text-gray-700" data-testid="acts.outside" data-state={state}>
      {t(`acts.outside.${state}`)}
    </p>
  );
}

/** Why an act has no button, with what else holds it. */
function Held({ offer }: { readonly offer: Offer }) {
  const { t } = useI18n();
  return (
    <div
      className="flex min-w-0 flex-col gap-1 text-sm"
      data-testid={`acts.held.${offer.act}`}
      data-reason={offer.refusal}
    >
      <span className="font-medium">{t('acts.held', { act: t(`acts.do.${offer.act}`) })}</span>
      <span className="text-gray-700">{refusalText(t, offer.refusal!)}</span>
    </div>
  );
}

const RING = { waiting: 'work', done: 'ok', failed: 'bad' } as const;

type ActItem = PersonAct & { readonly org: string; readonly pull: PullRef };
const actKey = (item: ActItem): string => item.id;

function ActRow({ item }: RowProps<ActItem>) {
  const { t } = useI18n();
  const unclear = item.outcome === 'act_unclear' || item.outcome === 'act_unanswered';
  // an act read or ordered alone comes with its whole list
  const total = item.passed_over_total ?? item.passed_over.length;
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid="acts.row" data-act={item.act}>
      <span className="flex min-w-0 flex-wrap items-center gap-x-4">
        <StateLabel
          label={t(`acts.state.${unclear ? 'unclear' : item.state}`)}
          ring={unclear ? 'wait' : RING[item.state]}
          code={item.state}
        />
        <span>{t(`acts.do.${item.act}`)}</span>
        <PersonName org={item.org} id={item.person_id} testId="acts.row.person" />
        <TimeLabel at={Date.parse(item.created_at)} testId="acts.row.at" />
      </span>
      {item.outcome !== null && item.outcome !== 'done' && (
        <span className="text-red-800" data-testid="acts.row.reason" data-reason={item.outcome}>
          {reasonText(t, item.outcome)}
        </span>
      )}
      {total > 0 && (
        <Disclosure summary={t('acts.passed', { count: String(total) })} testId="acts.row.passed">
          <FirstConditions
            codes={item.passed_over}
            total={total}
            allTo={`${deepLinkPath(item.pull)}/all`}
            filters={{ [LIST_KEY]: PASSED_LIST, org: item.org, [ACT_KEY]: item.id }}
            testId="acts.row.conditions"
          />
        </Disclosure>
      )}
    </div>
  );
}

/** GitHub's words for a run, in the order of what they say: the conclusion of a completed one, else its status. */
const RUNS: readonly string[] = ['success', 'failure', 'cancelled', 'skipped', 'timed_out', 'queued', 'in_progress'];
const RUN_RING: Readonly<Record<string, 'ok' | 'bad' | 'cancel' | 'wait' | 'work'>> = {
  success: 'ok',
  failure: 'bad',
  timed_out: 'bad',
  cancelled: 'cancel',
  skipped: 'cancel',
  in_progress: 'work',
};

type RunItem = Run & { readonly repo: string; readonly onAgain: (failedOnly: boolean) => void };
/** The conclusions with a job GitHub counts as failed. */
const FAILED: readonly (string | null)[] = ['failure', 'timed_out', 'cancelled'];
const runKey = (item: RunItem): string => String(item.id);

function RunRow({ item }: RowProps<RunItem>) {
  const { t } = useI18n();
  const state = item.conclusion ?? item.status;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 text-sm" data-testid="acts.run" data-run={item.id}>
      <StateLabel
        label={t(`acts.run.${RUNS.includes(state) ? state : 'other'}`)}
        ring={RUN_RING[state] ?? 'wait'}
        code={state}
      />
      <a
        className={`${LINK} min-w-0 [overflow-wrap:anywhere]`}
        href={`https://github.com/${item.repo}/actions/runs/${item.id}`}
        target="_blank"
        rel="noopener noreferrer"
      >
        {item.workflow ?? item.id}
      </a>
      <code className="font-mono text-xs">{item.head_sha.slice(0, SHORT)}</code>
      <TimeLabel at={Date.parse(item.created_at)} testId="acts.run.at" />
      {item.conclusion !== null && (
        <button type="button" className={BUTTON} onClick={() => item.onAgain(false)} data-testid="acts.run.again">
          {t('acts.do.rerun')}
        </button>
      )}
      {FAILED.includes(item.conclusion) && (
        <button type="button" className={BUTTON} onClick={() => item.onAgain(true)} data-testid="acts.run.failed">
          {t('acts.do.rerun_failed')}
        </button>
      )}
    </div>
  );
}

/** The runs of the head branch, each to run again, and the start of a workflow on it. */
function Runs({
  org,
  answer,
  onAsk,
}: {
  readonly org: string;
  readonly answer: Answer & Facts;
  readonly onAsk: (order: Order, target: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { repo, head } = answer;
  const [found, setFound] = useState<Awaited<ReturnType<typeof loadRuns>> | 'failed' | null>(null);
  const [workflow, setWorkflow] = useState('');
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    loadRuns(app.tasks, org, repo, head).then(
      (runs) => live && setFound(runs),
      () => live && setFound('failed'),
    );
    return () => {
      live = false;
    };
  }, [app, org, repo, head, round]);
  const named = workflow.trim();
  if (found === null) return null;
  if (found === 'failed')
    return (
      <div role="alert" className="flex flex-col text-sm" data-testid="acts.runs.failed">
        <span className="text-red-800">{t('acts.runs.failed')}</span>
        <Again onClick={() => setRound((value) => value + 1)} testId="acts.runs.retry" />
      </div>
    );
  const items = found.runs.map((run): RunItem => ({
    ...run,
    repo,
    onAgain: (failedOnly) =>
      onAsk(
        { act: 'rerun', repo, run_id: run.id, ...(failedOnly && { failed_only: true as const }) },
        `${run.workflow ?? ''} #${run.id}`.trim(),
      ),
  }));
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="acts.runs">
      {items.length === 0 ? (
        <p className="m-0 text-sm text-gray-700" data-testid="acts.runs.none">
          {t('acts.runs.none')}
        </p>
      ) : (
        <OverviewList items={items} getKey={runKey} Row={RunRow} label={t('acts.runs')} testId="acts.runs.list" />
      )}
      <form
        className="flex min-w-0 flex-col gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          onAsk({ act: 'dispatch', repo, workflow: named, branch: head }, `${named} @ ${head}`);
        }}
      >
        <InfoField
          info={
            <Info topic={t('acts.workflow')} testId="acts.workflow.info">
              {t('acts.workflow.explain')}
            </Info>
          }
        >
          <label className={FORM_LABEL}>
            {t('acts.workflow')}
            <input
              className={FIELD}
              value={workflow}
              onChange={(event) => setWorkflow(event.target.value)}
              list="acts-workflows"
              autoComplete="off"
              data-testid="acts.workflow"
            />
          </label>
        </InfoField>
        <datalist id="acts-workflows">
          {found.workflows.map((name) => (
            <option key={name} value={name} />
          ))}
        </datalist>
        <button
          type="submit"
          className={`${BUTTON} self-start`}
          disabled={!WORKFLOW.test(named)}
          data-testid="acts.dispatch"
        >
          {t('acts.do.dispatch')}
        </button>
      </form>
    </div>
  );
}

const RUN_ID = /^[1-9][0-9]{0,15}$/;

/** A re-run where the hub keeps no run: the person names it by its ID, for all jobs or the failed ones, and GitHub judges
 *  run and right. No page lists such an act, so what came of the last one (`made`) is read here. */
function OutsideRun({
  org,
  pull,
  repo,
  made,
  onAsk,
}: {
  readonly org: string;
  readonly pull: PullRef;
  readonly repo: string;
  readonly made: PersonAct | null;
  readonly onAsk: (order: Order, target: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [typed, setTyped] = useState('');
  const [read, setRead] = useState<PersonAct | null>(null);
  const shown = read !== null && read.id === made?.id ? read : made;
  const waiting = shown?.state === 'waiting' ? shown.id : null;
  useEffect(() => {
    if (waiting === null) return undefined;
    let live = true;
    const timer = setInterval(() => {
      loadAct(app.tasks, org, waiting).then(
        (act) => live && setRead(act),
        () => undefined,
      );
    }, WAITING_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [app, org, waiting]);
  const named = typed.trim();
  const run = Number(named);
  const wrong = !RUN_ID.test(named) || !Number.isSafeInteger(run);
  const ask = (failedOnly: boolean) =>
    onAsk({ act: 'rerun', repo, run_id: run, ...(failedOnly && { failed_only: true as const }) }, `#${run}`);
  return (
    <form
      className="flex min-w-0 flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        ask(false);
      }}
      data-testid="acts.outside.run"
    >
      <InfoField
        info={
          <Info topic={t('acts.run_id')} testId="acts.run_id.info">
            {t('acts.run_id.explain')}
          </Info>
        }
      >
        <label className={FORM_LABEL}>
          {t('acts.run_id')}
          <input
            className={FIELD}
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            inputMode="numeric"
            autoComplete="off"
            data-testid="acts.run_id"
          />
        </label>
      </InfoField>
      <div className="flex min-w-0 flex-wrap gap-2">
        <button type="submit" className={BUTTON} disabled={wrong} data-testid="acts.outside.again">
          {t('acts.do.rerun')}
        </button>
        <button
          type="button"
          className={BUTTON}
          disabled={wrong}
          onClick={() => ask(true)}
          data-testid="acts.outside.failed"
        >
          {t('acts.do.rerun_failed')}
        </button>
      </div>
      {shown !== null && (
        <OverviewList
          items={[{ ...shown, org, pull }]}
          getKey={actKey}
          Row={ActRow}
          label={t('acts.do.rerun')}
          testId="acts.outside.made"
        />
      )}
    </form>
  );
}

/** The acts of one organization that keeps the pull request, or whose GitHub connection reaches it. */
function OrgActs({
  org,
  pull,
  named,
  onPlace,
  onNotice,
}: {
  readonly org: string;
  readonly pull: PullRef;
  /** The organization is said, because the person has several. */
  readonly named: boolean;
  readonly onPlace: (org: string, wg: string | null) => void;
  readonly onNotice: (org: string, notice: Notice | null) => void;
}) {
  const { t } = useI18n();
  const label = useActLabel();
  const directory = useDirectory(org, true);
  const { read, reload, connected, own, other, unproven } = useActs(org, pull);
  const [asked, setAsked] = useState<Asked | null>(null);
  const [rerun, setRerun] = useState<PersonAct | null>(null);
  const answer = read.kind === 'ready' ? read.answer : null;
  const place = answer === null ? undefined : answer.release_wg;
  useEffect(() => {
    if (place !== undefined) onPlace(org, place);
  }, [org, place, onPlace]);
  // of several organizations only those say something that GitHub shows the pull request
  const hidden = named && answer?.outside?.outcome === 'unknown' && !answer.outside.waiting;
  const notice = answer === null || hidden || connected !== false ? null : answer.state === null ? 'alone' : 'beside';
  useEffect(() => onNotice(org, notice), [org, notice, onNotice]);
  if (read.kind === 'loading' || read.kind === 'absent') return null;
  if (answer === null)
    return (
      <section className={CARD_SECTION} aria-label={t('acts.title')} data-testid="acts" data-org={org}>
        <h2 className={CARD_TITLE}>{t('acts.title')}</h2>
        <div role="alert" className="flex flex-col text-sm" data-testid="acts.failed">
          <span className="text-red-800">{t('acts.failed')}</span>
          <Again onClick={reload} testId="acts.retry" />
        </div>
      </section>
    );
  // the page says it once for all organizations (`PersonActs`)
  if (hidden || notice === 'alone') return null;
  const right = connected !== null && (
    <RightLine answer={answer} connected={connected} own={own} other={other} unproven={unproven} />
  );
  if (answer.state === null)
    return (
      <section className={CARD_SECTION} aria-label={t('acts.title')} data-testid="acts" data-org={org}>
        <h2 className={CARD_TITLE}>{t('acts.title')}</h2>
        {named && <span className="text-sm text-gray-600">{directory.orgName}</span>}
        {unproven ? right : <Unread answer={answer} />}
      </section>
    );
  const { repo, number, base, head_sha: head, node_id: node, newest } = answer;
  const { methods, method, ruled } = answer.outside ?? { methods: null, method: null, ruled: [] };
  const writes = answer.right.account_id;
  // an act is written with the person's own account alone
  const acts = connected === true && !other ? answer.acts : [];
  const usable = acts.filter((item) => item.refusal === null);
  const held = acts.filter(
    ({ refusal }) => refusal !== null && !SILENT.includes(refusal) && !OF_THE_RIGHT.includes(refusal),
  );
  const target = `${repo}#${number} @ ${head.slice(0, SHORT)}`;
  return (
    <section className={CARD_SECTION} aria-label={t('acts.title')} data-testid="acts" data-org={org}>
      <InfoRow
        info={
          <Info topic={t('acts.title')} testId="acts.info">
            {t('acts.about')}
          </Info>
        }
      >
        <h2 className={CARD_TITLE}>{t('acts.title')}</h2>
      </InfoRow>
      {named && <span className="text-sm text-gray-600">{directory.orgName}</span>}
      {right}
      {usable.length > 0 && (
        <div className="flex min-w-0 flex-wrap gap-2" data-testid="acts.offered">
          {usable.map(({ act, conditions }) => (
            <button
              key={act}
              type="button"
              className={BUTTON}
              aria-haspopup="dialog"
              onClick={() => {
                const order = { act, repo, number, base, head_sha: head };
                setAsked({ order, conditions, target, node, account: writes, methods, method, ruled });
              }}
              data-testid={`acts.do.${act}`}
              data-count={conditions.length}
            >
              {label(act, conditions.length)}
            </button>
          ))}
        </div>
      )}
      {held.map((offer) => (
        <Held key={offer.act} offer={offer} />
      ))}
      {newest.length > 0 && (
        <div className="flex min-w-0 flex-col gap-1">
          <span className="text-xs font-medium text-gray-600">{t('acts.newest')}</span>
          <OverviewList
            items={newest.map((item): ActItem => ({ ...item, org, pull }))}
            getKey={actKey}
            Row={ActRow}
            label={t('acts.newest')}
            testId="acts.newest"
          />
        </div>
      )}
      {answer.outside === null && connected === true && !other && (
        <Disclosure summary={t('acts.runs')} testId="acts.branch">
          <Runs
            key={newest[0]?.id}
            org={org}
            answer={answer}
            onAsk={(order, about) => setAsked({ order, conditions: [], target: `${repo}: ${about}`, account: writes })}
          />
        </Disclosure>
      )}
      {answer.outside !== null && connected === true && !other && (
        <Disclosure summary={t('acts.runs.outside')} testId="acts.outside.runs">
          <OutsideRun
            org={org}
            pull={pull}
            repo={repo}
            made={rerun}
            onAsk={(order, about) =>
              setAsked({ order, conditions: [RUN_UNREAD], target: `${repo}: ${about}`, account: writes })
            }
          />
        </Disclosure>
      )}
      {asked !== null && (
        <ActDialog
          org={org}
          asked={asked}
          onDone={(made) => {
            if (made.act === 'rerun') setRerun(made);
            setAsked(null);
            reload();
          }}
          onClose={() => {
            // a refusal may have said that the hub knows more than the page shows
            setAsked(null);
            reload();
          }}
        />
      )}
    </section>
  );
}

/** The section of every organization of the person that keeps the pull request (module comment); `onPlaces` takes the
 *  workgroups a release is approved in (one function for the life of the page). That no account is connected is of the
 *  person, not of an organization: where no section says it beside something else, one line says it for all of them. */
export function PersonActs({
  pull,
  onPlaces,
}: {
  readonly pull: PullRef;
  readonly onPlaces?: (places: readonly OwnPlace[]) => void;
}) {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  const orgs = meOrgs(profile).map((item) => item.org_id);
  const known = useRef(new Map<string, string>());
  const onPlace = useCallback(
    (org: string, wg: string | null) => {
      if ((known.current.get(org) ?? null) === wg) return;
      if (wg === null) known.current.delete(org);
      else known.current.set(org, wg);
      onPlaces?.([...known.current].map(([place, found]): OwnPlace => ({ org: place, wg: found })));
    },
    [onPlaces],
  );
  const { t } = useI18n();
  const [notices, setNotices] = useState<Readonly<Record<string, Notice | null>>>({});
  const onNotice = useCallback(
    (org: string, notice: Notice | null) => setNotices((held) => ({ ...held, [org]: notice })),
    [],
  );
  const said = orgs.map((org) => notices[org]);
  return (
    <>
      {said.includes('alone') && !said.includes('beside') && (
        <section className={CARD_SECTION} aria-label={t('acts.title')} data-testid="acts">
          <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
            <h2 className={CARD_TITLE}>{t('acts.title')}</h2>
            <Unconnected layout="flex-wrap items-center gap-x-4" />
          </div>
        </section>
      )}
      {orgs.map((org) => (
        <OrgActs key={org} org={org} pull={pull} named={orgs.length > 1} onPlace={onPlace} onNotice={onNotice} />
      ))}
    </>
  );
}
