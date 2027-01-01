// The sub-page of every start of checks of one pull request in one workgroup (docs/platform/pull-request-records.md,
// "The comments end"; `/github/:owner/:repo/pull/:number/ci-starts/:wg`), below the section "Start checks" of the pull
// request's page (`CiStartSection.tsx`), which shows the newest few.
//
// - The starts come from the Agent API only (`core/cistart/api.ts` `listStarts`), 20 a page, newest first: the end of
//   the list asks for the page before the last start read (`before`) while the hub says that older ones follow (`cut`).
//   A page that could not be read leaves the starts read before it, with "Try again" at the end.
// - In the shared sub-page shell (`FullListPage`, list `ci.starts`): search over the state words, the head and the
//   check names, the orders newest and oldest first, the way back to the pull request's page.
// - While the hub has the switch `ci_start_action` off the page says so and reads nothing; an address whose pull
//   request or workgroup is malformed says that it is none.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { type CiStart, listStarts } from '../../core/cistart/api';
import { pullLabel } from '../../core/pulls/address';
import { deepLinkPath, deepLinkRef } from '../../core/pulls/deeplink';
import { requestErrorCode } from '../../core/requests/client';
import { ciStartOn } from '../../core/work/features';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { useWholeList } from '../calm/orders';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { StartItem } from './CiStartSection';
import '../../core/i18n/lazy/ci';

/** The starts of one page of the hub. */
const PAGE = 20;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const NONE: readonly CiStart[] = [];

const startKey = (start: CiStart): string => start.id;
/** The hub's order (newest first, by the time and then the ID of a start), and its reverse. */
const newest = (a: CiStart, b: CiStart): number => b.createdAt.localeCompare(a.createdAt) || b.id.localeCompare(a.id);

type Read =
  | { readonly kind: 'loading' }
  | {
      readonly kind: 'ready';
      readonly starts: readonly CiStart[];
      readonly cut: boolean;
      /** The next page is being read, or its last read failed: the starts read before it stay. */
      readonly more: boolean;
      readonly failed: boolean;
    }
  | { readonly kind: 'failed'; readonly code: string };

/** The paging before the first page is read. */
const NO_PAGE = { cut: false, more: false, failed: false };

/** The sub-page of the route (module comment). */
export function CiStartsAllScreen() {
  const { owner, repo, number, wg } = useParams();
  const pull = useMemo(() => deepLinkRef({ owner, repo, number }), [owner, repo, number]);
  const { app } = useAppEnv();
  const on = useStore(ciStartOn, app.store);
  const place = wg !== undefined && UUID.test(wg) ? wg : null;
  if (pull === null || place === null) return <Shell back="/app" name="" testState="invalid" />;
  return (
    <Starts key={`${pull.repo} ${pull.number} ${place}`} repo={pull.repo} number={pull.number} wg={place} on={on} />
  );
}

/** The page without a list: a malformed address, or the switch off (module comment). */
function Shell({
  back,
  name,
  testState,
}: {
  readonly back: string;
  readonly name: string;
  readonly testState: string;
}) {
  const { t } = useI18n();
  return (
    <FullListPage<CiStart>
      title={t('ci.starts.all.title', { name })}
      back={{ to: back, label: t('ci.starts.all.back', { name }) }}
      listId="ci.starts"
      items={NONE}
      getKey={startKey}
      Row={StartItem}
      ready={false}
      testId="ci.starts.all"
      empty={
        <p className="text-sm text-gray-700" data-testid="ci.starts.off" data-state={testState}>
          {t(testState === 'invalid' ? 'ci.starts.all.invalid' : 'ci.starts.all.off')}
        </p>
      }
    />
  );
}

function Starts({
  repo,
  number,
  wg,
  on,
}: {
  readonly repo: string;
  readonly number: number;
  readonly wg: string;
  readonly on: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [read, setRead] = useState<Read>({ kind: 'loading' });
  const name = pullLabel({ repo, number });
  const back = deepLinkPath({ repo, number });

  useEffect(() => {
    if (!on) return undefined;
    let live = true;
    void listStarts(app.tasks, wg, repo, number, PAGE).then(
      (page) => {
        if (live) setRead({ kind: 'ready', starts: page.starts, cut: page.cut, more: false, failed: false });
      },
      (caught: unknown) => {
        if (live) setRead({ kind: 'failed', code: requestErrorCode(caught) });
      },
    );
    return () => {
      live = false;
    };
  }, [app, on, wg, repo, number]);

  const starts = read.kind === 'ready' ? read.starts : NONE;
  // the list calls it only while older starts follow (`hasMore`) and no page is being read (`loading`)
  const loadMore = useCallback(() => {
    const last = starts[starts.length - 1];
    if (last === undefined) return;
    const held = { kind: 'ready', starts, cut: true } as const;
    setRead({ ...held, more: true, failed: false });
    void listStarts(app.tasks, wg, repo, number, PAGE, last.id).then(
      (page) => {
        // a start read again (the hub's page moved by a new start) is shown once
        const seen = new Set(starts.map(startKey));
        setRead({
          kind: 'ready',
          starts: [...starts, ...page.starts.filter((item) => !seen.has(item.id))],
          cut: page.cut,
          more: false,
          failed: false,
        });
      },
      () => setRead({ ...held, more: false, failed: true }),
    );
  }, [app, starts, wg, repo, number]);

  const sorts = useMemo<readonly SortDef<CiStart>[]>(
    () => [
      { id: 'newest', label: t('ci.starts.all.sort.newest'), compare: newest },
      { id: 'oldest', label: t('ci.starts.all.sort.oldest'), compare: (a, b) => newest(b, a) },
    ],
    [t],
  );
  const { cut: hasMore, more: loading, failed } = read.kind === 'ready' ? read : NO_PAGE;
  useWholeList(sorts, { hasMore, loading, failed, loadMore });
  const text = useCallback(
    (item: CiStart) =>
      [t(`ci.start.state.${item.state}`), item.headSha, item.checks.join(' ') || t('ci.start.every')].join(' '),
    [t],
  );

  if (!on) return <Shell back={back} name={name} testState="off" />;
  return (
    <FullListPage<CiStart>
      title={t('ci.starts.all.title', { name })}
      back={{ to: back, label: t('ci.starts.all.back', { name }) }}
      listId="ci.starts"
      items={starts}
      getKey={startKey}
      Row={StartItem}
      text={text}
      searchLabel={t('ci.starts.all.search')}
      searchPlaceholder={t('ci.starts.all.search')}
      sorts={sorts}
      ready={read.kind === 'ready'}
      hasMore={hasMore}
      loading={loading}
      failed={failed}
      onLoadMore={loadMore}
      testId="ci.starts.all"
      empty={
        read.kind === 'failed' ? (
          <p role="status" className="text-sm text-amber-900" data-testid="ci.starts.all.failed" data-code={read.code}>
            {t('ci.start.list_failed')}
          </p>
        ) : (
          <p className="text-sm text-gray-700" data-testid="ci.starts.all.empty" data-status={read.kind}>
            {t(read.kind === 'loading' ? 'ci.starts.all.loading' : 'ci.starts.all.empty')}
          </p>
        )
      }
    />
  );
}
