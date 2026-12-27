// The list page of everything a release brings (ADR-1821 section 12; `/github/:owner/:repo/pull/:number/release/:org/:wg`),
// below the release section of the pull request's page (`ReleaseOverview.tsx`), which shows the first ten entries of
// each list: every check of the head, the pull requests, the migrations and the feature switches in one list, each with
// its part. `?part=` shows one of them, as the links of that section do; the search finds a name, a title or a number.
// The page reads the hub's pages of one list after the other while the reader scrolls. All of them belong to one head:
// when the release moved meanwhile, the page starts anew. The hub keeps the newest 1000 pull requests of a release, and
// the page says so when there are more. While the hub has the switch `merge_requests` off the page says so and reads
// nothing, and a malformed address names no release.
import { useMemo, useState } from 'react';
import { type Entry, loadEntries, type PartPage, PARTS } from '../../core/release/overview';
import { pullLabel } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import { mergeRequestsOn } from '../../core/work/features';
import type { FilterDef } from '../calm/FilterBar';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../calm/orders';
import { useQueryParam } from '../calm/useQuery';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { PAGE_ROWS, useHubPages } from '../merges/pages';
import { ListState } from '../merges/parts';
import { type PullPlace, releasePlace, usePullPlace } from '../merges/place';
import { useAppEnv } from '../shell/context';
import { CheckRow, MigrationRow, NameRow, PART_KEY, PullRow } from './ReleaseOverview';
import '../../core/i18n/lazy/merge';
import '../../core/i18n/lazy/release';

/** What names an entry within its part: a check, a switch and a migration by name, a pull request by its number. */
function nameOf(entry: Entry): string {
  switch (entry.part) {
    case 'pulls':
      return `#${entry.pull.number}`;
    case 'migrations':
      return `${entry.migration.series} ${entry.migration.name}`;
    case 'switches':
      return entry.name;
    default:
      return entry.check.name;
  }
}

const entryKey = (entry: Entry): string => `${entry.part} ${nameOf(entry)}`;
const entryText = (entry: Entry): string =>
  entry.part === 'pulls' ? `${nameOf(entry)} ${entry.pull.title ?? ''}` : nameOf(entry);
/** What an entry is ordered by: a pull request by its title. */
const entrySort = (entry: Entry): string => (entry.part === 'pulls' ? (entry.pull.title ?? '') : nameOf(entry));
const entryRow = (entry: Entry) => ({ 'data-part': entry.part });
const inPart = (entry: Entry, values: Readonly<Record<string, string>>): boolean =>
  (values[PART_KEY] ?? '') === '' || values[PART_KEY] === entry.part;

function EntryRow({ item }: RowProps<Entry>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1">
      <span className="text-xs text-gray-600" data-testid="release.brings.part">
        {t(`release.brings.part.${item.part}`)}
      </span>
      {item.part === 'pulls' ? (
        <PullRow item={item.pull} />
      ) : item.part === 'migrations' ? (
        <MigrationRow item={item.migration} />
      ) : item.part === 'switches' ? (
        <NameRow item={item.name} />
      ) : (
        <CheckRow item={item.check} />
      )}
    </div>
  );
}

export function ReleaseListAllScreen() {
  const { place, key } = usePullPlace();
  return <Entries key={key} place={releasePlace(place)} />;
}

/** The page of one release; `place` null: the address names none. */
function Entries({ place }: { readonly place: PullPlace | null }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const on = useStore(mergeRequestsOn, app.store);
  const [chosen] = useQueryParam(PART_KEY);
  // how often the list began anew, since the release moved while it was read
  const [round, setRound] = useState(0);
  const parts = PARTS.filter((part) => part === chosen);
  const read = useHubPages<PartPage>(
    `${chosen ?? ''} ${round}`,
    on && place !== null
      ? async (at, first) => {
          const page = await loadEntries(app.tasks, place.wg, place.pull.number, {
            parts: parts.length > 0 ? parts : PARTS,
            at,
            limit: PAGE_ROWS,
          });
          if (first === null || (page.head === first.head && page.base === first.base)) return page;
          setRound((value) => value + 1);
          return { ...page, entries: [], next: null };
        }
      : null,
  );
  const { pages } = read;
  const items = useMemo(() => pages.flatMap((page) => page.entries), [pages]);
  const pulls = pages.filter((page) => page.part === 'pulls');
  const listed = pulls.reduce((sum, page) => sum + page.entries.length, 0);
  const total = pulls[0]?.total ?? 0;
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: PART_KEY,
        label: t('release.brings.part'),
        options: PARTS.map((part) => ({ value: part, label: t(`release.brings.part.${part}`) })),
      },
    ],
    [t],
  );
  const sorts = useMemo<readonly SortDef<Entry>[]>(
    () => [
      { id: 'part', label: t('release.brings.sort.part'), compare: asGiven },
      { id: 'name', label: t('calm.list.sort.name'), compare: byText(entrySort, locale) },
    ],
    [t, locale],
  );
  useWholeList(sorts, read);
  const name = place === null ? '' : pullLabel(place.pull);
  // the hub's pages of the pull requests ended before their number
  const cut = total > listed && !(pages.at(-1)?.next?.startsWith('pulls:') ?? false);
  // the hub has not read what the commit brings yet: beside the checks it knows, or in place of the empty list
  const unread = pages[0]?.known === false;
  return (
    <FullListPage<Entry>
      title={t('release.brings.title', { name })}
      back={{
        to: place === null ? '/app' : deepLinkPath(place.pull),
        label: t(place === null ? 'merge.history.back.app' : 'merge.history.back', { name }),
      }}
      listId="release.brings"
      items={items}
      getKey={entryKey}
      Row={EntryRow}
      rowAttributes={entryRow}
      text={entryText}
      searchLabel={t('release.brings.search')}
      searchPlaceholder={t('release.brings.search')}
      filters={filters}
      matches={inPart}
      sorts={sorts}
      {...((cut || (unread && items.length > 0)) && {
        intro: (
          <p className="m-0 text-sm text-gray-700" data-testid="release.brings.note">
            {cut
              ? t('release.brings.cut', { count: String(listed), total: String(total) })
              : t('release.overview.missing')}
          </p>
        ),
      })}
      ready={read.status === 'ready'}
      hasMore={read.hasMore}
      loading={read.loading}
      failed={read.failed}
      onLoadMore={read.loadMore}
      testId="release.brings"
      empty={
        place === null ? (
          <p className="text-sm text-gray-700" data-testid="release.brings.invalid">
            {t('release.brings.invalid')}
          </p>
        ) : (
          <ListState
            on={on}
            read={read}
            words={{
              loading: 'release.overview.loading',
              failed: 'release.brings.failed',
              none: unread ? 'release.overview.missing' : 'release.brings.none',
            }}
            testId="release.brings"
          />
        )
      }
    />
  );
}
