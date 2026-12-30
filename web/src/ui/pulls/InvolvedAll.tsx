// Every task of one workgroup that worked on a pull request (ADR-650; calm pages C4): the list "Who worked on it" of a
// pull-request row and of the lookup shows the ten newest (`Involved.tsx`). It has two addresses:
//
// - `InvolvedAll`, on the sub-page of the pull request
//   (`/github/:owner/:repo/pull/:number/all?list=involved&org=&wg=`);
// - `InvolvedOfLink`, on the list page of the workgroup (`/o/:org/w/:wg/pulls/all?list=involved&epoch=&tag=`), for a
//   link that names no pull request here (an older version registered it, or its body does not open): it reads by the
//   epoch and the tag of the link, as the row does.
//
// The same rows in one of the hub's two orders (`taken.ts`), the task that took part last first or the other way round,
// read page by page while the reader scrolls. The search looks through the pages read, over the titles the browser holds
// and the models. While the key it needs is not held yet the page says so and reads nothing; an address
// without a valid organization, workgroup or link finds nobody.
import '../../core/i18n/lazy/pulls';
import { useCallback, useMemo } from 'react';
import { rowModel } from '../../core/chat/claude';
import { type PullRef, pullLabel } from '../../core/pulls/address';
import { deepLinkPath, EPOCH_KEY, TAG_KEY } from '../../core/pulls/deeplink';
import { type Involvement, linkPlace, readInvolvement, type Target } from '../../core/pulls/involvement';
import { heldEpochs } from '../../core/pulls/links';
import { isUuid } from '../../core/records/model';
import type { StoreState } from '../../core/store/store';
import { selectTitle } from '../../core/tasks/directory';
import { FullListPage } from '../calm/FullListPage';
import { useQueryParam } from '../calm/useQuery';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useHubPages } from '../merges/pages';
import { ListState } from '../merges/parts';
import { useAppEnv } from '../shell/context';
import { involvedAttributes, type InvolvedItem, involvedKey, InvolvedNotes, InvolvedRow } from './Involved';
import { atLastPlace, useTakenOrder } from './taken';

/** The titles of the tasks the browser holds ('' without one), read as one text that stays equal while none changes. */
function useTitlesOf(items: readonly InvolvedItem[]): ReadonlyMap<string, string> {
  const { app } = useAppEnv();
  const select = useCallback(
    (state: StoreState): string =>
      JSON.stringify(
        items.map(({ task }) => {
          const row = state.tasks.tasks[task.taskId];
          const title = row === undefined ? null : selectTitle(row.wg_id, row.task_id, row.title_event_id)(state);
          return title?.status === 'verified' ? title.text : '';
        }),
      ),
    [items],
  );
  const encoded = useStore(select, app.store);
  return useMemo(() => {
    const titles = JSON.parse(encoded) as string[];
    return new Map(items.map((item, index) => [involvedKey(item), titles[index]!]));
  }, [items, encoded]);
}

interface ListProps {
  readonly org: string;
  readonly wg: string;
  /** What is read; null for an address that names nothing. */
  readonly target: Target | null;
  /** The keys the browser holds for the read: a new one may open further rows. None: the page waits for it. */
  readonly held: number;
  readonly title: string;
  readonly back: { readonly to: string; readonly label: string };
}

function InvolvedList({ org, wg, target, held, title: heading, back }: ListProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = target !== null && held > 0;
  const { oldest, sorts } = useTakenOrder<InvolvedItem>();
  const read = useHubPages<Involvement>(
    `involved ${org} ${wg} ${JSON.stringify(target)} ${held} ${oldest}`,
    target !== null && held > 0 ? (before) => readInvolvement(app.tasks, org, wg, target, before, oldest) : null,
  );
  const { pages } = read;
  const items = useMemo(
    () =>
      atLastPlace(
        pages.flatMap(({ tasks }) => tasks.map((task): InvolvedItem => ({ org, task, own: false }))),
        involvedKey,
      ),
    [pages, org],
  );
  const titles = useTitlesOf(items);
  // every row is one of `items`, so the map holds its title
  const title = (item: InvolvedItem): string => titles.get(involvedKey(item))!;
  const notes = {
    unverified: pages.reduce((sum, page) => sum + page.unverified, 0),
    truncated: pages.some((page) => page.truncated),
  };
  return (
    <FullListPage<InvolvedItem>
      title={heading}
      back={back}
      listId="pulls.deeplink"
      items={items}
      getKey={involvedKey}
      Row={InvolvedRow}
      rowAttributes={involvedAttributes}
      text={(item) =>
        [title(item), ...item.task.sessions.map((session) => `${rowModel(session, '')} ${session.modelId ?? ''}`)].join(
          ' ',
        )
      }
      searchLabel={t('pulls.involved.all.search')}
      searchPlaceholder={t('pulls.involved.all.search')}
      sorts={sorts}
      ready={read.status === 'ready'}
      hasMore={read.hasMore}
      // the last page read, and still more: the oldest epochs are left out, which the notes say
      incomplete={pages.some((page) => page.next === null && page.more)}
      loading={read.loading}
      failed={read.failed}
      onLoadMore={read.loadMore}
      intro={<InvolvedNotes found={notes} />}
      testId="pulls.involved.all"
      empty={
        <ListState
          on
          read={on ? read : { status: 'ready', code: null }}
          words={{
            loading: 'pulls.involved.loading',
            failed: 'pulls.involved.all.failed',
            none:
              target !== null && held === 0
                ? 'pulls.deeplink.locked.one'
                : pages[0]?.older === true
                  ? 'pulls.involved.older'
                  : 'pulls.involved.none',
          }}
          testId="pulls.involved.all"
        />
      }
    />
  );
}

export function InvolvedAll({ pull }: { readonly pull: PullRef }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [org] = useQueryParam('org');
  const [wg] = useQueryParam('wg');
  const known = isUuid(org) && isUuid(wg);
  const held = useStore(() => (known ? heldEpochs(app.store, org, wg).length : 0), app.store);
  const name = pullLabel(pull);
  return (
    <InvolvedList
      org={org}
      wg={wg}
      target={known ? { ref: pull } : null}
      held={held}
      title={t('pulls.involved.all.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
    />
  );
}

/** The tasks of one link by its epoch and tag; `back`: the page of the workgroup's pull requests. */
export function InvolvedOfLink({
  org,
  wg,
  back,
}: {
  readonly org: string;
  readonly wg: string;
  readonly back: ListProps['back'];
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [epoch] = useQueryParam(EPOCH_KEY);
  const [tag] = useQueryParam(TAG_KEY);
  const place = linkPlace(epoch, tag);
  const wanted = place?.epoch ?? 0;
  // only the key of the link's own epoch opens its rows
  const held = useStore(() => (heldEpochs(app.store, org, wg).includes(wanted) ? 1 : 0), app.store);
  return (
    <InvolvedList
      org={org}
      wg={wg}
      target={place === null ? null : { place }}
      held={held}
      title={t('pulls.involved.title')}
      back={back}
    />
  );
}
