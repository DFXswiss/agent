// Every task of one workgroup that worked on a pull request (ADR-650; calm pages C4), on the sub-page of its page
// (`/github/:owner/:repo/pull/:number/all?list=involved&org=&wg=`): the list "Who worked on it" of a pull-request row and
// of the lookup shows the ten newest (`Involved.tsx`). The same rows, newest first, oldest first or by the title of the
// task, with a search over the titles the browser holds and the models. The hub names at most 100 tasks and says when it
// left some out. While no key of the workgroup is held yet the page says so and reads nothing; an address without a
// valid organization or workgroup finds nobody.
import '../../core/i18n/lazy/pulls';
import { useCallback, useMemo } from 'react';
import { type PullRef, pullLabel } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import { type Involvement, readInvolvement } from '../../core/pulls/involvement';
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
import { useListSorts } from '../screens/task/work/sorts';
import { useAppEnv } from '../shell/context';
import { involvedAttributes, type InvolvedItem, involvedKey, InvolvedNotes, InvolvedRow } from './Involved';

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

export function InvolvedAll({ pull }: { readonly pull: PullRef }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [org] = useQueryParam('org');
  const [wg] = useQueryParam('wg');
  const known = isUuid(org) && isUuid(wg);
  // the keys of the workgroup the browser holds: a new one may open further rows
  const held = useStore(() => (known ? heldEpochs(app.store, org, wg).length : 0), app.store);
  const read = useHubPages<{ readonly found: Involvement; readonly next: null }>(
    `involved ${org} ${wg} ${held}`,
    held > 0 ? async () => ({ found: await readInvolvement(app.tasks, org, wg, { ref: pull }), next: null }) : null,
  );
  const found = read.pages[0]?.found ?? null;
  const items = useMemo(
    () => (found?.tasks ?? []).map((task): InvolvedItem => ({ org, task, own: false })),
    [found, org],
  );
  const titles = useTitlesOf(items);
  // every row is one of `items`, so the map holds its title
  const title = (item: InvolvedItem): string => titles.get(involvedKey(item))!;
  const sorts = useListSorts(items, involvedKey, { given: 'newest', back: true, name: title });
  const name = pullLabel(pull);
  return (
    <FullListPage<InvolvedItem>
      title={t('pulls.involved.all.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
      listId="pulls.deeplink"
      items={items}
      getKey={involvedKey}
      Row={InvolvedRow}
      rowAttributes={involvedAttributes}
      text={(item) => [title(item), ...item.task.sessions.map((session) => session.modelId ?? '')].join(' ')}
      searchLabel={t('pulls.involved.all.search')}
      searchPlaceholder={t('pulls.involved.all.search')}
      sorts={sorts}
      ready={read.status === 'ready'}
      {...(found !== null && { intro: <InvolvedNotes found={found} /> })}
      testId="pulls.involved.all"
      empty={
        <ListState
          on
          read={held > 0 ? read : { status: 'ready', code: null }}
          words={{
            loading: 'pulls.involved.loading',
            failed: 'pulls.involved.all.failed',
            none:
              known && held === 0
                ? 'pulls.deeplink.locked.one'
                : found?.older === true
                  ? 'pulls.involved.older'
                  : 'pulls.involved.none',
          }}
          testId="pulls.involved.all"
        />
      }
    />
  );
}
