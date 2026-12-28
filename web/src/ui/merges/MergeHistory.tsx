// The decision history of a merge (ADR-1660, `core/merges/history.ts`): its newest transitions on the card of the pull
// request as the kit's card table, newest first, with the link to the list page of all of them
// (`MergeHistoryAll.tsx`) and the hub's number of them while the hub has more.
import { type History, HISTORY_COUNTED } from '../../core/merges/history';
import type { MergeEvent } from '../../core/merges/model';
import { Overview } from '../calm/Overview';
import { type Column, ResponsiveTable } from '../calm/ResponsiveTable';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useI18n } from '../i18n';
import { BUTTON } from '../screens/members/ActionDialog';
import { PersonName, Reason, STATE_RING } from './parts';
import { pullListPath } from './place';
import '../../core/i18n/lazy/merge';

/** The read of the history as the card keeps it. */
export type HistoryLoad =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly value: History }
  | { readonly kind: 'failed'; readonly code: string };

/** A transition of the history with what its row needs. */
export interface HistoryItem {
  readonly org: string;
  readonly event: MergeEvent;
  /** The place in the list, for the key: two transitions may have the same time. */
  readonly index: number;
}

export const historyItemKey = (item: HistoryItem): string => `${item.event.at} ${item.index}`;

/** The columns of the decision history (the kit's card table): the state it led to as ring and word, who (a person by
 *  name, never the bare ID, or the hub), the reason, the attempt and when. */
export function useHistoryColumns(): readonly Column<HistoryItem>[] {
  const { t } = useI18n();
  return [
    {
      id: 'state',
      header: t('merge.history.col.state'),
      kind: 'title',
      cell: ({ event }) => (
        <StateLabel
          label={t(`merge.state.${event.state}`)}
          ring={STATE_RING[event.state]}
          wrap
          testId="merge.history.state"
        />
      ),
    },
    {
      id: 'by',
      header: t('merge.history.col.by'),
      cell: ({ org, event }) =>
        event.actorKind === 'user' && event.actorId !== null ? (
          <PersonName org={org} id={event.actorId} testId="merge.history.person" />
        ) : (
          <span>{t('merge.history.by.hub')}</span>
        ),
    },
    {
      id: 'reason',
      header: t('merge.reason'),
      cell: ({ event }) =>
        event.reason !== null ? <Reason code={event.reason} testId="merge.history.reason" /> : null,
    },
    {
      id: 'attempt',
      header: t('merge.history.col.attempt'),
      kind: 'num',
      cell: ({ event }) =>
        event.attempts > 0 ? (
          <span data-testid="merge.history.attempt">
            {t('merge.history.attempt', { attempt: String(event.attempts) })}
          </span>
        ) : null,
    },
    {
      id: 'at',
      header: t('merge.history.col.at'),
      kind: 'time',
      cell: ({ event }) => <TimeLabel at={Date.parse(event.at)} testId="merge.history.at" />,
    },
  ];
}

export const historyRow = (item: HistoryItem) => ({
  'data-testid': 'merge.history.row',
  'data-state': item.event.state,
});

/** The newest transitions of the merge of a pull request in a workgroup (module comment). */
export function MergeHistory({
  place,
  history,
  onRetry,
}: {
  readonly place: { readonly org: string; readonly wg: string; readonly repo: string; readonly number: number };
  readonly history: HistoryLoad;
  readonly onRetry: () => void;
}) {
  const { t } = useI18n();
  const columns = useHistoryColumns();
  if (history.kind === 'loading') return null;
  if (history.kind === 'failed')
    return (
      <div role="alert" className="flex flex-col gap-2" data-testid="merge.history.failed" data-code={history.code}>
        <p className="text-sm text-red-800">{t('merge.history.failed')}</p>
        <button
          type="button"
          className={`${BUTTON} self-start disabled:opacity-50`}
          onClick={onRetry}
          data-testid="merge.history.retry"
        >
          {t('merge.target.retry')}
        </button>
      </div>
    );
  if (history.value.kind === 'refused')
    return (
      <p className="text-sm text-gray-600" data-testid="merge.history.refused" data-code={history.value.code}>
        {t('merge.history.refused')}
      </p>
    );
  const { events, next, total } = history.value;
  if (events.length === 0)
    return (
      <p className="text-sm text-gray-600" data-testid="merge.history.empty">
        {t('merge.history.empty')}
      </p>
    );
  const { org, wg, repo, number } = place;
  return (
    <Overview
      total={total}
      bound={HISTORY_COUNTED}
      more={next !== null}
      allTo={pullListPath({ pull: { repo, number }, org, wg }, 'merge-history')}
      testId="merge.history.overview"
    >
      {/* the table reaches the card's edges */}
      <div className="-mx-4 border-y border-gray-200">
        <ResponsiveTable<HistoryItem>
          label={t('merge.history')}
          columns={columns}
          rows={events.map((event, index) => ({ org, event, index }))}
          getKey={historyItemKey}
          rowAttributes={historyRow}
          testId="merge.history"
        />
      </div>
    </Overview>
  );
}
