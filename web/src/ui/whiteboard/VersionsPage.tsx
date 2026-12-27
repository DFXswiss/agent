// The full list of the versions of a whiteboard entry (06-web.md section 6.1; calm pages C4), behind "Show all" of the
// dialog of its history (`History.tsx`): every version newest first with its author, its time and the line diff to the
// version before it, read in pages of 50 while the list is scrolled. The history alone names the versions, so nothing of
// the board is read; an entry without any is said to be not available.
import { useCallback, useEffect, useMemo } from 'react';
import { historyPaging, loadHistory } from '../../core/whiteboards/actions';
import { type BoardLocation, boardPath, boardScope } from '../../core/whiteboards/location';
import { projectVersions } from '../../core/whiteboards/project';
import { FullListPage } from '../calm/FullListPage';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { personName } from '../names/names';
import { useListSorts } from '../screens/task/work/sorts';
import { FailedRead } from '../screens/task/work/TaskOfPage';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import {
  ACTION,
  NameContext,
  readFrom,
  sameVersion,
  versionAttributes,
  type VersionItem,
  versionItems,
  versionKey,
  VersionRow,
} from './History';
import { selectBoardEvents } from './select';

export interface VersionsPageProps {
  /** Must be stable (memoized by the caller): a new object reads the history again. */
  readonly location: BoardLocation;
  readonly entry: string;
}

export function VersionsPage({ location, entry }: VersionsPageProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { state } = useOrgView(location.org);
  const directory = useDirectory(location.org, state !== null);
  const { scopeId } = boardScope(location);
  const scope = useStore(
    useMemo(() => selectBoardEvents(scopeId), [scopeId]),
    app.store,
  );
  const load = useStore((s) => s.whiteboards.histories[entry] ?? null, app.store);
  const read = useCallback(() => void loadHistory(app.tasks, location, entry), [app, location, entry]);
  useEffect(read, [read]);
  const from = readFrom(load);
  const items = useMemo(
    () => versionItems(projectVersions(scope, location, entry), from),
    [scope, location, entry, from],
  );
  const name = useCallback((principal: string) => personName(t, directory, principal), [directory, t]);
  const paging = historyPaging(app.tasks, location, entry, load);
  const failed = load?.status === 'error' ? load.code : null;
  const reading = load === null || load.status === 'loading';
  const sorts = useListSorts(items, versionKey, { given: 'newest', back: true }, paging);
  // the search covers what the row says and what the version holds
  const text = ({ version }: VersionItem): string =>
    [t(ACTION[version.kind]!), name(version.author), version.text ?? ''].join(' ');
  const retry = paging.failed && paging.hasMore ? paging.loadMore : read;
  return (
    <NameContext.Provider value={name}>
      <FullListPage<VersionItem>
        title={t('whiteboard.history.title')}
        back={{ to: boardPath(location), label: t('whiteboard.history.back') }}
        searchLabel={t('whiteboard.history.search')}
        searchPlaceholder={t('whiteboard.history.search')}
        text={text}
        sorts={sorts}
        listId="whiteboard.history"
        items={items}
        getKey={versionKey}
        Row={VersionRow}
        same={sameVersion}
        rowAttributes={versionAttributes}
        page={20}
        maxRows={60}
        ready={items.length > 0}
        hasMore={paging.hasMore}
        loading={paging.loading}
        failed={paging.failed}
        onLoadMore={paging.loadMore}
        testId="whiteboard.versions"
        {...(items.length > 0 &&
          failed !== null && {
            intro: (
              <FailedRead
                textKey="whiteboard.history.failed"
                code={failed}
                retry={retry}
                testId="whiteboard.versions.failed"
              />
            ),
          })}
        empty={
          failed !== null ? (
            <FailedRead
              textKey="whiteboard.history.failed"
              code={failed}
              retry={read}
              testId="whiteboard.versions.failed"
            />
          ) : (
            <p className="text-sm text-gray-600" data-testid="whiteboard.versions.empty">
              {t(reading ? 'whiteboard.loading' : 'whiteboard.item.missing')}
            </p>
          )
        }
      />
    </NameContext.Provider>
  );
}
