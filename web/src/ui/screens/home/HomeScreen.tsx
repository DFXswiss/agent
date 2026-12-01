// Home of an organization (06-web.md sections 4.0 and 4.1, route `/o/:org`, right `org:member`): one overview of all
// tasks, its selected list (or people), the composer and the subscriptions.
//
// - The overview (`Overview.tsx`, `core/attention/tiles.ts`) has four tiles over every org and workgroup the user reads:
//   "Needs a decision", "No agent", "Running" and "Finished today". A tile is a switch
//   (`?show=waiting|no_agent|working|done`, with "Needs a decision" as the default) and the one list directly below it
//   contains exactly its tasks of this org. "By person" (`?by=person`) replaces that list with one row per person.
// - The list of "Needs a decision" starts with the user's subscriptions that need a login or a human check. They count
//   in that tile, but not in the open-task sum, because they are not tasks.
// - The DFX Work page head, welcome state and composer keep the approved native interaction: organization/workgroup,
//   device placement, suggestions and process analysis. The welcome identifies a private org only for its founder.
// - The organization's quota and the user's subscriptions follow the work area. Live `attention` frames update the
//   overview and list; there is no second set of counters or parallel start-page groups.
import { useId, useMemo, useState, type MouseEvent, type ReactNode } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { FIRST_TILE, isTile, type Tile, tileList, tileSplit } from '../../../core/attention/tiles';
import { selectNoTask } from '../../../core/attention/view';
import { formatNumber } from '../../../core/i18n';
import { ownerRequests } from '../../../core/subscriptions/subscriptions';
import { writableWorkgroups } from '../../../core/tasks/send';
import { AnalysisButton } from '../../analysis/AnalysisButton';
import { Composer } from '../../composer/Composer';
import { useNow } from '../../countdown/useNow';
import { Seg } from '../../design/Seg';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import '../../../core/i18n/lazy/mainagent';
import { useAppEnv } from '../../shell/context';
import { SubscriptionsCard } from '../../subscriptions/SubscriptionsCard';
import { SubscriptionRequests } from '../../subscriptions/SubscriptionRequests';
import { useSubscriptions } from '../../subscriptions/useSubscriptions';
import { useTaskCounts } from '../tasks/TaskCounters';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { AttentionGroup } from './AttentionGroup';
import { type GroupBy, Overview, useOrgs } from './Overview';
import { PeopleView } from './people/PeopleView';
import { QuotaCounter } from './QuotaCounter';

/** The tile whose tasks are shown (`?show=`; anything else: the first tile). */
/** The tiles of before HOT-53 that an old address or bookmark may name, and the tile that holds their tasks now. */
const FORMER_TILES: Readonly<Record<string, Tile>> = { no_agent: 'stuck', waiting: 'answer' };

export const shownTile = (value: string | null): Tile =>
  isTile(value) ? value : (FORMER_TILES[value ?? ''] ?? FIRST_TILE);

/** Moves the caret into the composer when it is on the page. A reader has no field, so the link's hash stands. */
function focusComposer(event: MouseEvent<HTMLAnchorElement>) {
  const field = document.querySelector<HTMLTextAreaElement>('[data-testid="composer.prompt"]');
  if (field === null) return;
  event.preventDefault();
  field.focus();
}

function StepIcon({ children }: { readonly children: ReactNode }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {children}
    </svg>
  );
}

/** Shown only while the organization has no task: the available ways into what already exists. */
function Welcome(props: {
  readonly org: string;
  readonly personal: boolean;
  readonly canWrite: boolean;
  readonly canInvite: boolean;
}) {
  const { org, personal, canWrite, canInvite } = props;
  const { t } = useI18n();
  return (
    <section className="dw-card dw-welcome" data-testid="home.welcome">
      <div>
        <h2>{t('home.welcome.title')}</h2>
        <p>{t(personal ? 'home.welcome.body' : 'home.welcome.body.neutral')}</p>
      </div>
      <ul className="dw-first">
        {canWrite && (
          <li>
            <a href="#composer-prompt" onClick={focusComposer} data-testid="home.welcome.task">
              <b>
                <StepIcon>
                  <path d="M12 20h9" />
                  <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z" />
                </StepIcon>
                {t('home.welcome.task')}
              </b>
              <span>{t('home.welcome.task.hint')}</span>
            </a>
          </li>
        )}
        <li>
          <Link to="/settings#settings-subscription-logins" data-testid="home.welcome.subscription">
            <b>
              <StepIcon>
                <path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7" />
                <path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7" />
              </StepIcon>
              {t('home.welcome.subscription')}
            </b>
            <span>{t('home.welcome.subscription.hint')}</span>
          </Link>
        </li>
        {canInvite && (
          <li>
            <Link to={`/o/${encodeURIComponent(org)}/members`} data-testid="home.welcome.people">
              <b>
                <StepIcon>
                  <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
                  <circle cx="9" cy="7" r="4" />
                  <path d="M19 8v6M22 11h-6" />
                </StepIcon>
                {t('home.welcome.people')}
              </b>
              <span>{t('home.welcome.people.hint')}</span>
            </Link>
          </li>
        )}
      </ul>
    </section>
  );
}

/** The welcome after the canonical all-time task count has proved that this organization never had a task. */
function FirstSteps(
  props: {
    readonly wgs: readonly string[];
  } & Parameters<typeof Welcome>[0],
) {
  const { wgs, ...welcome } = props;
  const loaded = useTaskCounts([props.org], null, null, wgs);
  if (loaded.failed || loaded.counts?.total !== 0) return null;
  return <Welcome {...welcome} />;
}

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
  // A tile shows its tasks and leaves "By person". The first tile is the canonical URL without `show`.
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
  // Two checks (KOR-32): the merged coverage of Vitest and the browser counts each condition on its own.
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
        </div>
      </header>
      <div className="dw-start-wrap" data-testid="home.content">
        <Overview org={org} show={show} onShow={choose} by={by} requests={requests} />
        <div className={by === 'person' ? 'dw-card dw-groups' : undefined} data-testid="attention.screen">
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
              {...(show === 'done' && { extra: allTasks })}
              {...(show === 'waiting' && {
                lead: <SubscriptionRequests rows={subscriptions.rows} now={now} />,
                leading: requests,
              })}
            />
          )}
        </div>
        {empty && (
          <FirstSteps
            key={org}
            org={org}
            personal={state.private && founder}
            canWrite={wg !== undefined}
            canInvite={canManage(state, userId)}
            wgs={[...state.workgroups.keys()]}
          />
        )}
        <section className="dw-card dw-start-composer" id="composer-prompt" data-testid="attention.compose">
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
        <div className="flex min-w-0 flex-col gap-4">
          <QuotaCounter org={org} />
          <div className="dw-subs">
            <SubscriptionsCard state={subscriptions} />
          </div>
        </div>
      </div>
    </main>
  );
}
