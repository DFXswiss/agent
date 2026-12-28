// The full list of the muted users (14-community.md section 6, calm pages C5): route `/community/mutes`, for
// moderators, behind "Show all {n}" of the dialog "Muted users" of the community. Every mute that binds, newest first,
// read in pages of 100 as the list is scrolled, each as the row of the dialog. "Unmute" reads the range loaded so far
// again. A failed read of a further page is said above the list with "Read again", a failed first read - also the
// refusal for everybody who is no moderator - instead of the list.
//
// The page is a part of the community screen: while it is open the client reads and follows the messages, whose
// newest names the rows show and the search finds, also when the page is opened directly (`Community.visitNames`). A
// user without a readable name among them shows the mark alone; a failed read of the messages is said above the list.
import { useCallback, useState } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import { type Community, type Mute, MUTES } from '../../../core/community/engine';
import type { ListPage } from '../../../core/org/pages';
import { FullListPage } from '../../calm/FullListPage';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowAttributes } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { loginTarget } from '../../shell/guard';
import { sameValue } from '../members/lists';
import { usePagedList } from '../members/usePagedList';
import { useListSorts } from '../task/work/sorts';
import { FailedRead } from '../task/work/TaskOfPage';
import { useCommunity, useVisitRead } from './CommunityScreen';
import { type MuteItem, muteKey, MuteRow, useMuteItems } from './MutedUsers';

const muteId = (mute: Mute): string => mute.user;
const muteName = (item: MuteItem): string => item.name ?? '';
const attributes = (): RowAttributes => ({ 'data-testid': 'community.mutes.item' });
const NONE: readonly Mute[] = [];
const visitNames = (engine: Community): Promise<void> => engine.visitNames();

function MutesPage() {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const engine = useCommunity();
  const names = useVisitRead(engine, true, visitNames);
  // a failed start of the client stands in the store, a failed read of its messages in the visit
  const startFailed = useStore((state) => (state.community.phase === 'error' ? state.community.code : null), app.store);
  const namesCode = typeof names.read === 'object' ? names.read.code : startFailed;
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  const read = useCallback(
    async (before: string | null): Promise<ListPage<Mute>> => {
      const page = await engine.mutes(MUTES, before);
      return { rows: [...page.rows], nextBefore: page.nextBefore, truncated: false };
    },
    [engine],
  );
  const list = usePagedList(read, muteId, round);
  const { items, code } = useMuteItems(engine, list.rows ?? NONE, again);
  const sorts = useListSorts(items, muteKey, { given: 'newest', back: true, name: muteName }, list.paging);
  const failedFirst = list.rows === null && list.code !== null;
  const failedLater = !failedFirst && list.code !== null;
  // without the list its own failure says enough
  const failedNames = list.rows !== null && namesCode !== null;
  return (
    <FullListPage<MuteItem>
      title={t('community.mutes.title')}
      back={{ to: '/community', label: t('community.mutes.back') }}
      searchLabel={t('community.mutes.search')}
      searchPlaceholder={t('community.mutes.search')}
      text={muteName}
      sorts={sorts}
      listId="community.mutes"
      items={items}
      getKey={muteKey}
      Row={MuteRow}
      same={sameValue}
      rowAttributes={attributes}
      ready={list.rows !== null}
      hasMore={list.more}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="community.mutes.page"
      {...((failedLater || failedNames || code !== null) && {
        intro: (
          <>
            {failedNames && (
              <FailedRead
                textKey="community.mutes.names-failed"
                code={namesCode}
                retry={names.retry}
                testId="community.mutes.page.names-failed"
              />
            )}
            {failedLater && (
              <FailedRead
                textKey="community.mutes.failed"
                code={list.code!}
                retry={list.paging.failed ? list.paging.loadMore : again}
                testId="community.mutes.page.more-failed"
              />
            )}
            {code !== null && (
              <p role="alert" className="text-sm text-red-800" data-testid="community.mutes.error" data-code={code}>
                {error(code).title}
              </p>
            )}
          </>
        ),
      })}
      empty={
        failedFirst ? (
          <FailedRead
            textKey="community.mutes.failed"
            code={list.code!}
            retry={again}
            testId="community.mutes.page.failed"
          />
        ) : (
          <p className="text-sm text-gray-600" data-testid="community.mutes.page.empty">
            {t(list.rows === null ? 'community.mutes.loading' : 'community.mutes.empty')}
          </p>
        )
      }
    />
  );
}

export function MutesScreen() {
  const { app } = useAppEnv();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  if (!unlocked) return <Navigate to={loginTarget(location.pathname, location.search, location.hash)} replace />;
  return <MutesPage />;
}
