// The linked pull requests of a workgroup or of one task (KOR-48): loaded newest first (`core/pulls/links.ts`) by
// `useLinks` (each page followed by the hub's conflict auto-fix of its pull requests, ADR-1088,
// `core/pulls/autoFix.ts`), which the workgroup's landing page, its full list (calm pages WP-6) and the task's tab
// share, and shown by
// `LinkList` in the task's tab: one `PullRow` each in the design's card table (`PullHead`), the load state (`LinkState`: the load error with "Try again", the
// loading and the empty text), read on while the hub has further pages. The rows are a `WindowedList` (ADR-086
// section 1, list `task.pulls`): at most `PULLS_MAX_ROWS` rendered – and only the rendered rows read their state from the
// device – over the hub's cursor pages.
import { useCallback, useEffect, useMemo } from 'react';
import { autoFixOn } from '../../core/work/features';
import { loadLinks } from '../../core/pulls/links';
import {
  type LinkList as LinkListState,
  linkList,
  listKey,
  obligationsKey,
  filteredListKey,
  type PullLink,
} from '../../core/pulls/state';
import type { StoreState } from '../../core/store/store';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { WindowedList } from '../lists/WindowedList';
import { sameValue } from '../screens/members/lists';
import { useAppEnv } from '../shell/context';
import { BUTTON } from './look';
import { CARD } from '../calm/Card';
import { PullHead, PullRow } from './PullRow';

const ROW =
  'min-w-0 px-4 py-2 [&:has([role=dialog])]:[content-visibility:visible] [&:has([role=menu])]:[content-visibility:visible]';

/** The most rows a list of pull requests on a page of its own renders, the workgroup's full list and the task's tab. A
 *  pull request row is a heavy row (its name and title, the actions, the state words, the task, person and age, the
 *  verdict, the auto-merge and auto-fix lines and "Details"), so the lists set their window from that weight, below the
 *  200 of a table (ADR-086 section 1, "Weight, not only rows"; 06-web.md: heavy rows fewer): 175 rows of the full list
 *  measured 6 515 elements and 200 of the tab 7 436, over the page budget of 6 000 (KOR-35). */
export const PULLS_MAX_ROWS = 100;

/** Rows a move of the task's tab adds, as on the full list (`FullListPage`); it opens with two steps. */
const PULLS_STEP = 25;

/** The links of a list in its order (the same array while neither the list nor the links changed). */
export function selectLinks(key: string) {
  let last: { list: unknown; links: unknown; items: readonly PullLink[] } | null = null;
  return (state: StoreState): readonly PullLink[] => {
    const list = linkList(state.pulls, key);
    if (last !== null && last.list === list && last.links === state.pulls.links) return last.items;
    // a listed ID always has its link (`removeLink` takes it out of every list)
    const items = list.ids.map((id) => state.pulls.links[id]!);
    last = { list, links: state.pulls.links, items };
    return items;
  };
}

/** A loaded list of links with what reads it again. */
export interface Links {
  readonly list: LinkListState;
  readonly items: readonly PullLink[];
  /** The next page of the hub (nothing while a page loads or none is left). */
  readonly more: () => void;
  /** The first page again ("Try again"). */
  readonly reload: () => void;
}

/**
 * The links of `wg` (of one task with `task`; with `obligations` the workgroup's links whose merge obligation is open,
 * ADR-1153; with `person` the workgroup's list of that responsible person as the hub filters it, PULLS-ONE-PAGE; with
 * `age` only the pull requests older than it, PULLS-AGE-FILTER), the
 * first page loaded when the list is shown (module comment). With `read` false (the workgroup is being unlocked: no
 * key of its current epoch, ADR-058 section 2) nothing is read, since no body could be opened; the first page is read
 * once `read` turns true.
 */
export function useLinks(
  org: string,
  wg: string,
  task: string | null,
  read = true,
  obligations = false,
  person: string | null = null,
  age: string | null = null,
): Links {
  const { app } = useAppEnv();
  const filtered = task === null ? filteredListKey(wg, person, age, obligations) : null;
  const key = filtered ?? (obligations ? obligationsKey(wg) : listKey(wg, task));
  const list = useStore((state) => linkList(state.pulls, key), app.store);
  const select = useMemo(() => selectLinks(key), [key]);
  const items = useStore(select, app.store);
  // the rows show their pull requests' conflict auto-fix: each load reads it from the hub (ADR-1088), and the list is
  // read anew when the hub switches the feature on
  const fixOn = useStore(autoFixOn, app.store);
  const more = useCallback(
    () => void loadLinks(app.tasks, org, wg, task, true, { autoFix: true, obligations, person, age }),
    [app, org, wg, task, obligations, person, age],
  );
  const reload = useCallback(
    () => void loadLinks(app.tasks, org, wg, task, false, { autoFix: true, obligations, person, age }),
    [app, org, wg, task, obligations, person, age],
  );
  useEffect(() => {
    if (read) reload();
  }, [reload, read, fixOn]);
  return { list, items, more, reload };
}

/** The load error with "Try again" (also above rows loaded before, when a further page or a new read failed). */
export function LinkError({ links }: { readonly links: Links }) {
  const { t, error } = useI18n();
  const { list } = links;
  if (list.status !== 'error') return null;
  return (
    <div className="flex flex-col gap-2" role="alert" data-testid="pulls.error.list" data-code={list.code!}>
      <p className="text-sm text-red-800">{t('pulls.load-failed', { reason: error(list.code!).title })}</p>
      <button type="button" className={BUTTON} onClick={links.reload} data-testid="pulls.reload">
        {t('pulls.reload')}
      </button>
    </div>
  );
}

/** The load error with "Try again", the loading text before the first page, and the empty text of a read list. */
export function LinkState({ links, empty }: { readonly links: Links; readonly empty: string }) {
  const { t } = useI18n();
  const { list, items } = links;
  return (
    <>
      <LinkError links={links} />
      {list.status === 'loading' && items.length === 0 && (
        <p className="text-sm text-gray-600" data-testid="pulls.loading">
          {t('pulls.loading')}
        </p>
      )}
      {list.status === 'ready' && items.length === 0 && (
        <p className="text-sm text-gray-700" data-testid="pulls.empty">
          {empty}
        </p>
      )}
    </>
  );
}

/** What a row shows. */
export interface LinkEntry {
  readonly org: string;
  readonly link: PullLink;
  readonly writer: boolean;
  readonly showTask: boolean;
}

export function LinkRow({ item }: { readonly item: LinkEntry }) {
  return <PullRow org={item.org} link={item.link} writer={item.writer} showTask={item.showTask} table />;
}

export const linkKey = (entry: LinkEntry) => `${entry.link.epoch} ${entry.link.tag}`;

/** The links of one task (the task's tab "Pull requests"). */
export function LinkList({
  org,
  wg,
  task,
  writer,
}: {
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  readonly writer: boolean;
}) {
  const { t } = useI18n();
  const links = useLinks(org, wg, task);
  const { list, items } = links;
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: false })),
    [items, org, writer],
  );
  return (
    <div className="flex flex-col gap-2">
      <LinkState links={links} empty={t('pulls.empty.task')} />
      {/* the design's card table: the head of the columns and the rows in one card */}
      {entries.length > 0 && (
        <div className={CARD}>
          <PullHead />
          <WindowedList
            listId="task.pulls"
            items={entries}
            getKey={linkKey}
            Row={LinkRow}
            same={sameValue}
            newest="start"
            page={PULLS_STEP}
            maxRows={PULLS_MAX_ROWS}
            testId="pulls.list"
            className="flex flex-col divide-y divide-gray-200"
            rowHeight="md"
            // a row whose action menu is open (`ActionGroup`) paints beyond its own box (as in `FullListPage`)
            rowClassName={ROW}
            hasMore={list.nextCursor !== null}
            loading={list.status === 'loading'}
            failed={list.status === 'error'}
            onLoadMore={links.more}
          />
        </div>
      )}
    </div>
  );
}
