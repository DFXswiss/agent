// The list page of the decision history of a pull request's merge in one workgroup (ADR-1660;
// `/github/:owner/:repo/pull/:number/merge-history/:org/:wg`), below the card "Merge by the hub" of the pull request's
// page (`MergeRequestSection.tsx`), which shows the newest ten transitions of the same merge: the newest one of the
// pull request there. Every transition, newest first, the hub's pages of its audit one after the other while
// scrolling; the introduction names the state of the merge and what started it. An audit the reader may not see says
// so in words, a malformed address that it names none, and while the hub has the switch `merge_requests` off the page
// says so and reads nothing.
import { useCallback, useMemo } from 'react';
import { newestRequest } from '../../core/merges/api';
import { type History, loadHistory } from '../../core/merges/history';
import { type MergeRequest, reasonKey, reasonValues } from '../../core/merges/model';
import { pullLabel } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import { mergeRequestsOn } from '../../core/work/features';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, useWholeList } from '../calm/orders';
import { StateLabel } from '../calm/StateLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { knownPersonName } from '../names/names';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { type HistoryItem, historyItemKey, historyRow, useHistoryColumns } from './MergeHistory';
import { PAGE_ROWS, useHubPages } from './pages';
import { ColumnsLine, ListState, STATE_RING } from './parts';
import { type PullPlace, usePullPlace } from './place';
import '../../core/i18n/lazy/merge';

/** A page of the history with the merge it belongs to; `request` null: the pull request has none here. */
interface HistoryPage {
  readonly request: MergeRequest | null;
  readonly history: History | null;
  readonly next: string | null;
}

function HistoryRow({ item }: RowProps<HistoryItem>) {
  return <ColumnsLine columns={useHistoryColumns()} item={item} />;
}

export function MergeHistoryAllScreen() {
  const { place, key } = usePullPlace();
  return <Transitions key={key} place={place} />;
}

/** The page of one merge; `place` null: the address names none. */
function Transitions({ place }: { readonly place: PullPlace | null }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = useStore(mergeRequestsOn, app.store);
  const read = useHubPages<HistoryPage>(
    'history',
    on && place !== null
      ? async (before, first) => {
          const { pull, org, wg } = place;
          // every later page belongs to the merge of the first one, also when a new merge began meanwhile
          const request = first === null ? await newestRequest(app.tasks, wg, pull.repo, pull.number) : first.request;
          if (request === null) return { request, history: null, next: null };
          const history = await loadHistory(app.tasks, org, wg, request, PAGE_ROWS, before);
          return { request, history, next: history.kind === 'events' ? history.next : null };
        }
      : null,
  );
  const request = read.pages[0]?.request ?? null;
  const refused = read.pages[0]?.history?.kind === 'refused';
  const items =
    place === null
      ? []
      : read.pages
          .flatMap((page) => (page.history?.kind === 'events' ? page.history.events : []))
          .map((event, index) => ({ org: place.org, event, index }));
  const name = place === null ? '' : pullLabel(place.pull);
  const directory = useDirectory(place?.org ?? '', on && place !== null);
  const text = useCallback(
    ({ event }: HistoryItem) =>
      [
        t(`merge.state.${event.state}`),
        event.actorKind === 'user' && event.actorId !== null
          ? (knownPersonName(t, directory, event.actorId) ?? '')
          : t('merge.history.by.hub'),
        event.reason === null ? '' : t(reasonKey(event.reason), reasonValues(event.reason)),
      ].join(' '),
    [t, directory],
  );
  const sorts = useMemo<readonly SortDef<HistoryItem>[]>(
    () => [
      { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven },
      // the hub's order the other way round: two transitions may have the same time
      { id: 'oldest', label: t('calm.list.sort.oldest'), compare: (a, b) => b.index - a.index },
    ],
    [t],
  );
  useWholeList(sorts, read);
  return (
    <FullListPage<HistoryItem>
      title={t('merge.history.title', { name })}
      back={{
        to: place === null ? '/app' : deepLinkPath(place.pull),
        label: t(place === null ? 'merge.history.back.app' : 'merge.history.back', { name }),
      }}
      listId="merge.history"
      items={items}
      getKey={historyItemKey}
      Row={HistoryRow}
      rowAttributes={historyRow}
      text={text}
      searchLabel={t('merge.history.search')}
      searchPlaceholder={t('merge.history.search')}
      sorts={sorts}
      {...(request !== null && {
        intro: (
          <p
            className="m-0 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-sm"
            data-testid="merge.history.all.request"
            data-state={request.state}
          >
            <StateLabel label={t(`merge.state.${request.state}`)} ring={STATE_RING[request.state]} wrap />
            <span className="text-gray-600">{t(`merge.origin.${request.origin}`)}</span>
          </p>
        ),
      })}
      ready={read.status === 'ready' && !refused}
      hasMore={read.hasMore}
      loading={read.loading}
      failed={read.failed}
      onLoadMore={read.loadMore}
      testId="merge.history.all"
      empty={
        place === null ? (
          <p className="text-sm text-gray-700" data-testid="merge.history.all.invalid">
            {t('merge.history.invalid')}
          </p>
        ) : refused ? (
          <p className="text-sm text-gray-700" data-testid="merge.history.all.refused">
            {t('merge.history.refused')}
          </p>
        ) : (
          <ListState
            on={on}
            read={read}
            words={{ loading: 'merge.history.loading', failed: 'merge.history.failed', none: 'merge.history.empty' }}
            testId="merge.history.all"
          />
        )
      }
    />
  );
}
