// The list page of the deploy targets of a workgroup (ADR-849 section 4; `/o/:org/w/:wg/settings/deploy-targets`), below
// its settings, whose card (`DeployTargetsSection.tsx`) shows the newest ten: every target, newest first, the hub's
// pages one after the other while scrolling, with the same row as the card. The search is over the targets read so far:
// label, repository and target string, which only this browser opens. A writer of the workgroup changes the people to
// ask and retires a target here as on the card; the row then shows it in its place.
import { useCallback, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { type DeployTarget, type TargetPage, targetsPage } from '../../core/deploy/targets';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../calm/orders';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { useI18n } from '../i18n';
import { PAGE_ROWS, useHubPages } from '../merges/pages';
import { ListState } from '../merges/parts';
import { useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { readersOf, type TargetEntry, targetKey, TargetRow } from './DeployTargetsSection';
import '../../core/i18n/lazy/release';
import '../../core/i18n/lazy/wg-settings';

const entryText = ({ target: { id, secret } }: TargetEntry): string =>
  secret === null ? id : `${secret.label} ${secret.repository} ${secret.target}`;

export function DeployTargetsAllScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const { state: log, userId } = useOrgView(org);
  const writer = log !== null && userId !== null && log.canWriteWg(userId, wg);
  const members = useMemo(() => (log === null ? [] : readersOf(log, wg)), [log, wg]);
  // a record opens only with the verified log: nothing is read before it
  const read = useHubPages<TargetPage>(
    `${org} ${wg}`,
    log === null
      ? null
      : (before) => targetsPage(app.tasks, org, wg, { limit: PAGE_ROWS, before, people: OVERVIEW_LIMIT }),
  );
  // the targets changed here: their rows say it in their place
  const [changed, setChanged] = useState<Readonly<Record<string, DeployTarget>>>({});
  const onRetired = useCallback(
    (target: DeployTarget) => setChanged((known) => ({ ...known, [target.id]: target })),
    [],
  );
  const items = read.pages
    .flatMap((page) => page.targets)
    .map((target): TargetEntry => ({ org, target: changed[target.id] ?? target, writer, members, onRetired }));
  const sorts = useMemo<readonly SortDef<TargetEntry>[]>(
    () => [
      { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven },
      {
        id: 'name',
        label: t('calm.list.sort.name'),
        compare: byText(({ target }) => target.secret?.label ?? '', locale),
      },
    ],
    [t, locale],
  );
  useWholeList(sorts, read);
  return (
    <FullListPage<TargetEntry>
      title={t('release.targets.title')}
      back={{
        to: `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/settings`,
        label: t('wg-settings.title'),
      }}
      listId="deploy.targets"
      items={items}
      getKey={targetKey}
      Row={TargetRow}
      text={entryText}
      searchLabel={t('release.targets.search')}
      searchPlaceholder={t('release.targets.search')}
      sorts={sorts}
      ready={read.status === 'ready'}
      hasMore={read.hasMore}
      loading={read.loading}
      failed={read.failed}
      onLoadMore={read.loadMore}
      testId="release.targets.all"
      empty={
        <ListState
          on
          read={read}
          words={{
            loading: 'release.targets.loading',
            failed: 'release.targets.failed',
            none: 'release.targets.empty',
          }}
          testId="release.targets.all"
        />
      }
    />
  );
}
