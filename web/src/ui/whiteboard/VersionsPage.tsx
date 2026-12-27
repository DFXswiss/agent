// The full list of the versions of a whiteboard entry (06-web.md section 6.1; calm pages C4), behind "Show all" of the
// dialog of its history (`History.tsx`): every version newest first with its author, its time and the line diff to the
// version before it, read in pages of 50 while the list is scrolled. The page reads the board as its dialog does, since
// the versions come only from the board's events; an entry the board does not hold is said to be not available.
import { useCallback, useEffect, useMemo } from 'react';
import { BOARD_FIRST, historyPaging, loadBoard, loadHistory } from '../../core/whiteboards/actions';
import { boardKey, type BoardLocation, boardPath, boardScope } from '../../core/whiteboards/location';
import { projectBoard } from '../../core/whiteboards/project';
import { FullListPage } from '../calm/FullListPage';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { personName } from '../names/names';
import { FailedRead } from '../screens/task/work/TaskOfPage';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import {
  NameContext,
  sameVersion,
  versionAttributes,
  type VersionItem,
  versionItems,
  versionKey,
  VersionRow,
} from './History';
import { selectBoardEvents } from './select';
import '../../core/i18n/lazy/watching';

export interface VersionsPageProps {
  /** Must be stable (memoized by the caller): a new object reads the board again. */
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
  const board = useStore((s) => s.whiteboards.boards[boardKey(location)] ?? null, app.store);
  const load = useStore((s) => s.whiteboards.histories[entry] ?? null, app.store);
  const read = useCallback(() => {
    void loadBoard(app.tasks, location, BOARD_FIRST);
    void loadHistory(app.tasks, location, entry);
  }, [app, location, entry]);
  useEffect(read, [read]);
  const versions = useMemo(
    () => projectBoard(scope, location, [], null, true).entries.get(entry)?.versions ?? [],
    [scope, location, entry],
  );
  const items = useMemo(() => versionItems(versions), [versions]);
  const name = useCallback((principal: string) => personName(t, directory, principal), [directory, t]);
  const paging = historyPaging(app.tasks, location, entry, load);
  const failed = load?.status === 'error' ? load.code : board?.status === 'error' ? board.code : null;
  const reading = load === null || load.status === 'loading' || board === null || board.status === 'loading';
  const retry = paging.failed && paging.hasMore ? paging.loadMore : read;
  return (
    <NameContext.Provider value={name}>
      <FullListPage<VersionItem>
        title={t('whiteboard.history.title')}
        back={{ to: boardPath(location), label: t('watching.page.back') }}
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
