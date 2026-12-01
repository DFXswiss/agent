// Home of an organization (06-web.md sections 4.0 and 4.1, route `/o/:org`, right `org:member`): one overview of all
// tasks, then the composer, then the subscriptions.
//
// - First the overview (`Overview.tsx`, `core/attention/tiles.ts`): one set of tiles over every org and workgroup the
//   user reads – one per situation of the open tasks (HOT-53: "Waiting for an answer", "With a person", "Waiting for
//   the merge", "Needs a decision", "Stuck", "Paused", "Result ready", "No agent started", "Running"; every open task in exactly one,
//   their sum "open") and "Finished today". A tile is a switch
//   (`?show=answer|person|merge|decision|stuck|paused|result|todo|working|done`,
//   "Waiting for an answer" while the address names none): right below it the list of exactly its tasks of this org,
//   a windowed list paged by the hub
//   (`AttentionGroup.tsx`). The switch "By situation | By person" (section 4.0a, ADR-095 section 5; kept in the URL as
//   `?by=person`) shows one row per person with their main agents instead of the list (`people/PeopleView.tsx`).
// - The list of the tile "Needs a decision" (`decision`) starts with the user's subscriptions that need a login or a check for
//   humans (`SubscriptionRequests`, 2026-12-01), counted in the number of that tile (not in the sum of the open tasks:
//   they are no task); they stay until the hub no longer names the need.
// - Then a compact composer (section 4.1): the context line with the organization and the workgroup selector
//   (preselected with the default workgroup; only workgroups with `wg:write`) and the prompt field. The suggestion
//   chips are shown while the organization has no task yet, otherwise behind "Suggestions". A user without write
//   access anywhere sees a short note instead (controls the rights do not allow are not rendered, section 1). Next to
//   it "Optimize processes" (ADR-097 section 6): an analysis of the organization, in the default workgroup unless
//   chosen otherwise.
// - Last the card "My subscriptions" with every subscription of the user (KOR-68, `ui/subscriptions/`): its provider
//   line is the one count of the subscriptions on the platform (ADR-091 section 3b); the counter "Subscriptions: n
//   available · m used up" above it counted other subscriptions under the same name and is gone.
// Live `attention` frames update the entries and the counters (batched in the store, counters at most once a second).
import { useId, useMemo, useState, type MouseEvent, type ReactNode } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { FIRST_TILE, isTile, type Tile, tileList, tileSplit } from '../../../core/attention/tiles';
import { selectNoTask } from '../../../core/attention/view';
import { formatNumber } from '../../../core/i18n';
import { ownerRequests } from '../../../core/subscriptions/subscriptions';
import { writableWorkgroups } from '../../../core/tasks/send';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { Composer } from '../../composer/Composer';
import { AnalysisButton } from '../../analysis/AnalysisButton';
import { Seg } from '../../design/Seg';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useOrgView } from '../tasks/hooks';
import '../../../core/i18n/lazy/mainagent';
import { AttentionGroup } from './AttentionGroup';
import { type GroupBy, Overview, useOrgs } from './Overview';
import { PeopleView } from './people/PeopleView';
import { SubscriptionsCard } from '../../subscriptions/SubscriptionsCard';
import { SubscriptionRequests } from '../../subscriptions/SubscriptionRequests';
import { useSubscriptions } from '../../subscriptions/useSubscriptions';

/** The tile whose tasks are shown (`?show=`; anything else: the first tile). */
/** The tiles of before HOT-53 that an old address or bookmark may name, and the tile that holds their tasks now. */
const FORMER_TILES: Readonly<Record<string, Tile>> = { no_agent: 'stuck', waiting: 'answer' };

export const shownTile = (value: string | null): Tile =>
  isTile(value) ? value : (FORMER_TILES[value ?? ''] ?? FIRST_TILE);

export function HomeScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const selectId = useId();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const { app } = useAppEnv();
  const orgs = useOrgs(org);
  const summaries = useStore((store) => store.attention.summaries, app.store);
  const empty = useStore(
    useMemo(() => selectNoTask(org), [org]),
    app.store,
  );
  const now = useNow(true, 30_000);
  // loaded once for the card "My subscriptions" and for "Needs a decision"
  const subscriptions = useSubscriptions();
  const [chosen, setChosen] = useState<string | null>(null);
  const [chips, setChips] = useState(false);
  const [search, setSearch] = useSearchParams();
  const by: GroupBy = search.get('by') === 'person' ? 'person' : 'situation';
  const show = shownTile(search.get('show'));
  const group = (next: GroupBy) => {
    const params = new URLSearchParams(search);
    if (next === 'person') params.set('by', 'person');
    else params.delete('by');
    setSearch(params);
  };
  // a tile shows its tasks (and leaves "By person")
  const choose = (next: Tile) => {
    const params = new URLSearchParams(search);
    params.delete('by');
    if (next === FIRST_TILE) params.delete('show');
    else params.set('show', next);
    setSearch(params);
  };
  const loading = (
    <p className="p-4" data-testid="home.loading">
      {t('home.loading')}
    </p>
  );
  // two checks (KOR-32): the merged coverage of Vitest and the browser counts each condition on its own
  if (state === null) return loading;
  if (userId === null) return loading;
  const founder = state.member(userId)?.sig === state.founder;
  const writable = writableWorkgroups(state, userId);
  const wg = chosen !== null && writable.includes(chosen) ? chosen : writable[0];
  const wgName = (id: string) =>
    directory.workgroups.get(id) ?? (id === state.defaultWg ? t('home.wg.default') : t('home.wg.unnamed'));
  const list = tileList(show, userId, now);
  // the subscriptions that need their owner: first in the list of "Needs a decision" and counted in its tile
  const requests = subscriptions.rows === null ? 0 : ownerRequests(subscriptions.rows).length;
  // the tile counts every org, the list only this one: where they differ the list names the split right at its head
  // (the subscriptions stand in both, so they count on both sides)
  const split = tileSplit(show, org, orgs, summaries, show === 'decision' ? requests : 0);
  const scope =
    split !== null && split.total > split.here
      ? t('attention.overview.list.scope', {
          here: formatNumber(split.here, locale),
          other: formatNumber(split.total - split.here, locale),
          total: formatNumber(split.total, locale),
        })
      : undefined;
  const allTasks = (
    <Link
      className="flex min-h-11 items-center text-sm underline"
      to={`/o/${encodeURIComponent(org)}/w/${encodeURIComponent(state.defaultWg)}`}
      data-testid="home.all-tasks"
    >
      {t('attention.all-tasks', { wg: wgName(state.defaultWg) })}
    </Link>
  );
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4" data-testid="home.screen">
      <Overview org={org} show={show} onShow={choose} by={by} onBy={group} requests={requests} />
      {by === 'person' ? (
        <PeopleView org={org} state={state} userId={userId} directory={directory} now={now} />
      ) : (
        <AttentionGroup
          key={show}
          org={org}
          category={list.category}
          filter={list.filter}
          title={t(`attention.overview.list.${show}`)}
          empty={t(`attention.overview.empty.${show}`)}
          state={state}
          userId={userId}
          directory={directory}
          now={now}
          scope={scope}
          {...(show === 'done' && { extra: allTasks })}
          {...(show === 'decision' && {
            lead: <SubscriptionRequests rows={subscriptions.rows} now={now} />,
            leading: requests,
          })}
        />
      )}
      <section className="flex flex-col gap-2" data-testid="attention.compose">
        <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="home.context">
          <span data-testid="home.org">{directory.orgName ?? t('home.org.unnamed')}</span>
          <span aria-hidden="true">/</span>
          {wg !== undefined && (
            <>
              <label htmlFor={selectId} className="sr-only">
                {t('home.wg.label')}
              </label>
              <select
                id={selectId}
                className="min-h-11 rounded border border-gray-300 px-2"
                value={wg}
                onChange={(event) => setChosen(event.target.value)}
                data-testid="home.wg"
              >
                {writable.map((id) => (
                  <option key={id} value={id}>
                    {wgName(id)}
                  </option>
                ))}
              </select>
              {!empty && (
                <button
                  type="button"
                  className="min-h-11 px-2 text-blue-800 underline"
                  aria-expanded={chips}
                  onClick={() => setChips(!chips)}
                  data-testid="home.suggestions"
                >
                  {writable.map((id) => (
                    <option key={id} value={id}>
                      {wgName(id)}
                    </option>
                  ))}
                </select>
                {!empty && (
                  <button
                    type="button"
                    className="dw-btn dw-btn-ghost min-h-11"
                    aria-expanded={chips}
                    onClick={() => setChips(!chips)}
                    data-testid="home.suggestions"
                  >
                    {t('attention.suggestions')}
                  </button>
                )}
                <AnalysisButton org={org} scope="org" workgroups={writable} initial={writable[0]!} name={wgName} />
              </>
            )}
          </div>
          {wg === undefined ? (
            <>
              <div className="dw-ctx" data-testid="home.context">
                <b data-testid="home.org">{directory.orgName ?? t('home.org.unnamed')}</b>
              </div>
              <p className="text-gray-700" data-testid="home.read-only">
                {t('home.read-only')}
              </p>
            </>
          ) : (
            <Composer
              org={org}
              wg={wg}
              suggestions={empty || chips}
              context={(placement) => (
                <div className="dw-ctx" data-testid="home.context">
                  <b data-testid="home.org">{directory.orgName ?? t('home.org.unnamed')}</b>
                  <span aria-hidden="true">·</span>
                  <label htmlFor={selectId} className="sr-only">
                    {t('home.wg.label')}
                  </label>
                  <select
                    id={selectId}
                    className="min-h-11"
                    value={wg}
                    onChange={(event) => setChosen(event.target.value)}
                    data-testid="home.wg"
                  >
                    {writable.map((id) => (
                      <option key={id} value={id}>
                        {wgName(id)}
                      </option>
                    ))}
                  </select>
                  {!empty && (
                    <button
                      type="button"
                      className="dw-btn dw-btn-ghost min-h-11"
                      aria-expanded={chips}
                      onClick={() => setChips(!chips)}
                      data-testid="home.suggestions"
                    >
                      {t('attention.suggestions')}
                    </button>
                  )}
                  {placement}
                </div>
              )}
              bar={<AnalysisButton org={org} scope="org" workgroups={writable} initial={writable[0]!} name={wgName} />}
            />
          )}
        </section>
        <Overview org={org} show={show} onShow={choose} />
        <div className="dw-cols">
          <div className="dw-card dw-groups">
            <div className="dw-groups-intro flex flex-col gap-1" data-testid="attention.screen">
              <h2 className="text-xl font-semibold">{t('attention.title')}</h2>
              <p className="text-sm text-gray-700">{t('attention.intro')}</p>
              {/* the task dashboard with every task of every organization, one click away (ADR-108) */}
              <Link
                className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
                to={`/o/${encodeURIComponent(org)}/tasks`}
                data-testid="home.dashboard"
              >
                {t('home.dashboard')}
              </Link>
            </div>
            {show !== null && (
              <AttentionGroup
                key={show}
                org={org}
                category={OVERVIEW_LIST[show]}
                state={state}
                userId={userId}
                directory={directory}
                now={now}
                count={overviewCount(summary, show)}
                extra={showAll}
              />
            )}
            {show === null && by === 'person' && (
              <PeopleView org={org} state={state} userId={userId} directory={directory} now={now} />
            )}
            {show === null &&
              by === 'situation' &&
              CATEGORIES.map((category) => (
                <AttentionGroup
                  key={category}
                  org={org}
                  category={category}
                  state={state}
                  userId={userId}
                  directory={directory}
                  now={now}
                  {...(category !== 'done' && { count: counts[category] ?? null })}
                  {...(category === 'done' && { extra: allTasks })}
                />
              ))}
          </div>
          <div className="dw-side-col">
            <QuotaCounter org={org} />
            <Counters org={org} />
            <div className="dw-subs">
              <SubscriptionsCard />
            </div>
          </div>
        </div>
        {wg === undefined ? (
          <p className="text-gray-700" data-testid="home.read-only">
            {t('home.read-only')}
          </p>
        ) : (
          <Composer org={org} wg={wg} suggestions={empty || chips} />
        )}
      </section>
      <SubscriptionsCard state={subscriptions} />
    </main>
  );
}
