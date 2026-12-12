// What every page of milestones shares (ADR-1049 section 9): the addresses, the reads of the hub (read when a page
// opens, again after every (re)connect of the live channel and after every change - never kept across pages,
// CONTRIBUTING.md "The frontend shows what the database holds"), the state in words with its tone (ADR-796: a state
// in words, the words from the catalog, C8), the hub's figures as a sentence, the name of a milestone (its sealed
// title, else the neutral word) and a failed read in words with its code on request.
import '../../../core/i18n/lazy/milestone';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import {
  type Detail,
  type ListQuery,
  listMilestones,
  type MilestonePage,
  milestoneErrorCode,
  showMilestone,
} from '../../../core/milestones/api';
import type { Figures, Milestone, MilestoneState, PrState, Reason } from '../../../core/milestones/model';
import type { Profile } from '../../../core/milestones/sealed';
import { Disclosure } from '../../calm/Disclosure';
import { StateLabel } from '../../calm/StateLabel';
import type { Tone } from '../../calm/tone';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

/** The address of the overview, of one milestone, or of a page below it. */
export function milestonePath(org: string, milestone?: string, below?: string): string {
  const root = `/o/${encodeURIComponent(org)}/milestones`;
  if (milestone === undefined) return below === undefined ? root : `${root}/${below}`;
  const one = `${root}/${encodeURIComponent(milestone)}`;
  return below === undefined ? one : `${one}/${below}`;
}

/** The tone of each state: reached is good, at risk a warning, overdue bad. */
export const STATE_TONE: Readonly<Record<MilestoneState, Tone>> = {
  open: 'neutral',
  at_risk: 'warn',
  overdue: 'bad',
  reached: 'good',
  cancelled: 'neutral',
};

/** The tone of the state of one pull request of a milestone. */
export const PR_TONE: Readonly<Record<PrState, Tone>> = {
  open: 'busy',
  merged: 'good',
  closed: 'bad',
  missing: 'warn',
};

/** The state of a milestone in words. */
export function MilestoneStateLabel({
  milestone,
  testId = 'milestone.state',
}: {
  readonly milestone: Pick<Milestone, 'state'>;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  return (
    <StateLabel
      label={t(`milestone.state.${milestone.state}`)}
      tone={STATE_TONE[milestone.state]}
      code={milestone.state}
      testId={testId}
    />
  );
}

/** The reasons of the state in words, in the hub's order. */
export function reasonWords(t: (key: string) => string, reasons: readonly Reason[]): string[] {
  return reasons.map((reason) => t(`milestone.reason.${reason}`));
}

/** "3 of 7 pull requests merged, 1 of 2 checklist items done" from the hub's figures. */
export function useFiguresText(): (figures: Figures) => string {
  const { t, locale } = useI18n();
  return (figures) =>
    t('milestone.figures', {
      merged: formatNumber(figures.prs.merged, locale),
      prs: formatNumber(figures.prs.total, locale),
      done: formatNumber(figures.items.done, locale),
      items: formatNumber(figures.items.total, locale),
    });
}

/** The name of a milestone: its opened title, else the neutral word (ADR-906 invariant 16). */
export function useMilestoneName(): (profile: Profile | null) => string {
  const { t } = useI18n();
  return (profile) => profile?.title ?? t('milestone.unnamed');
}

/** A failed read or change in words; its code on request (ADR-796, C11). */
export function Failure({
  code,
  onRetry,
  testId,
}: {
  readonly code: string;
  readonly onRetry?: () => void;
  readonly testId: string;
}) {
  const { t, error } = useI18n();
  const own = code === 'milestone_ended' || code === 'pr_not_linked' || code === 'request_invalid';
  return (
    <div
      role="alert"
      className="flex min-w-0 flex-wrap items-center gap-x-3 text-red-800"
      data-testid={testId}
      data-code={code}
    >
      <span>{own ? t(`milestone.error.${code}`) : error(code).title}</span>
      <Disclosure summary={t('milestone.error.detail')} inline testId={`${testId}.detail`}>
        <code className="text-sm">{code}</code>
      </Disclosure>
      {onRetry !== undefined && (
        <button
          type="button"
          className="min-h-11 rounded border border-gray-400 px-4 text-gray-900"
          onClick={onRetry}
          data-testid={`${testId}.retry`}
        >
          {t('milestone.retry')}
        </button>
      )}
    </div>
  );
}

/** A read of the hub for one page: the answer (null until the first one), the code of the last failure, and a reload. */
export interface Read<T> {
  readonly value: T | null;
  readonly code: string | null;
  readonly reload: () => void;
}

/** Reads `load` when the page opens, when `key` changes, after a reconnect and on `reload`; a failed read shows its
 *  failure instead of an older answer (the older answer is no longer what the database holds). */
export function useHubRead<T>(key: string, load: () => Promise<T>, enabled = true): Read<T> {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  const [read, setRead] = useState<{ readonly key: string; readonly value: T | null; readonly code: string | null }>({
    key,
    value: null,
    code: null,
  });
  const reload = useCallback(() => setRound((n) => n + 1), []);
  useLiveReload(app.store, reload);
  // the newest `load` (the caller builds it from `key`); runs before the effect below
  const latest = useRef(load);
  useEffect(() => {
    latest.current = load;
  });
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    latest.current().then(
      (value) => live && setRead({ key, value, code: null }),
      (failure: unknown) => live && setRead({ key, value: null, code: milestoneErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [key, round, enabled]);
  const current = read.key === key ? read : { value: null, code: null };
  return { value: current.value, code: current.code, reload };
}

/** The list of `org` for `query`. */
export function useMilestoneList(org: string, query: ListQuery, enabled = true): Read<MilestonePage> {
  const { app } = useAppEnv();
  const key = JSON.stringify([org, query]);
  return useHubRead(key, () => listMilestones(app.tasks, org, query), enabled);
}

/** One milestone with its scope. */
export function useMilestoneDetail(org: string, milestone: string): Read<Detail> {
  const { app } = useAppEnv();
  return useHubRead(JSON.stringify([org, milestone]), () => showMilestone(app.tasks, org, milestone));
}

/** The way back to a page above. */
export function BackLink({ to, label, testId }: { readonly to: string; readonly label: string; readonly testId: string }) {
  return (
    <Link
      className="inline-flex min-h-11 items-center gap-1 self-start text-sm text-blue-800 underline"
      to={to}
      data-testid={testId}
    >
      <span aria-hidden="true">←</span>
      {label}
    </Link>
  );
}

/** "Loading …" while the first answer is not there. */
export function Loading({ testId }: { readonly testId: string }) {
  const { t } = useI18n();
  return (
    <p className="text-gray-600" role="status" data-testid={testId}>
      {t('milestone.loading')}
    </p>
  );
}
