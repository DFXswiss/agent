// The task dashboard (ADR-108; built on the task overview of KOR-32, route `/o/:org/tasks`, right `org:member`):
// every task the user can read, in every organization of `GET /v1/me` whose log is verified and every workgroup there
// the user can read (from the verified membership logs; the others are never requested) – captured tasks without an
// agent and agent tasks in one list. Filters: organization, workgroup (only those lists are loaded), state, the
// start page's three groups of the open tasks (in progress, waiting for a question, no agent - the hub's one rule over
// the attention records; a captured task that was never started has no agent), status, urgency (the priority), person
// and topic (hub side), "only mine", the title search and the GitHub organisation and repository (in the browser:
// sealed; bounded per request, `scan.ts`). Order: latest activity, newest, or most urgent first. On top the counters
// per group, status and urgency (`TaskCounters.tsx`); a click on one filters. "Capture task"
// records a task without an agent in a writable workgroup of the route's organization (E-41).
// Filters live in the screen's state, not in the URL: a search text in the address would reach the hub on a reload.
// The harmless presentation (`?view=board`; list is the default) and the situation are the exceptions. With a
// situation (`?situation=mine|blocked|working|done`, `core/attention/situation.ts`) chosen,
// the list shows exactly the tasks of that situation, as the hub's
// attention list of the route's organization (across the readable workgroups, paged by the hub), and the other filters
// give way to it.
import { useId, useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { isSituation, type Situation, SITUATIONS, situationList } from '../../../core/attention/situation';
import { formatNumber } from '../../../core/i18n';
import type { TaskCounts } from '../../../core/tasks/counts';
import { ORDERS, OVERVIEWS, type Order } from '../../../core/tasks/filters';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { writableWorkgroups } from '../../../core/tasks/send';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { AttentionGroup } from '../home/AttentionGroup';
import { BOARD_OF_SITUATION, type BoardStage } from './board';
import { CaptureForm } from './CaptureForm';
import { useDirectories, useDirectory, useOrgView } from './hooks';
import { TaskCounters, useTaskCounts } from './TaskCounters';
import { StateFilter, TaskTable } from './TaskTable';
import { hubKey, NO_FILTERS, type TicketFilterValues, TicketFilters, ticketFiltered } from './TicketFilters';
import { selectLogs } from './tickets';
import type { OverviewPresentation } from './OverviewPresentation';

const FIELD = 'flex w-full min-w-0 max-w-full items-center gap-2 sm:w-auto';
const SELECT = 'min-h-11 min-w-0 max-w-full flex-1 rounded border border-gray-300 px-2 sm:flex-initial';

/** Open stages sum `byOverview` through `BOARD_OF_SITUATION`. Closed has no counter. */
function stageCount(counts: TaskCounts, stage: BoardStage): number | undefined {
  if (stage === 'closed') return undefined;
  let total = 0;
  for (const name of OVERVIEWS) {
    if (BOARD_OF_SITUATION[name] === stage) total += counts.byOverview[name];
  }
  return total;
}

/** List-only status: the four stage words. Counts stay blank while they load or the request failed. */
function StageFilter({
  value,
  onChange,
  loaded,
}: {
  readonly value: BoardStage | null;
  readonly onChange: (stage: BoardStage | null) => void;
  readonly loaded: { readonly counts: TaskCounts | null; readonly failed: boolean };
}) {
  const { t, locale } = useI18n();
  const id = useId();
  const counts = loaded.counts;
  const ready = counts !== null && !loaded.failed;
  const text = (label: string, count: number | undefined) =>
    ready && count !== undefined
      ? t('tasks.filter.stage.counted', { label, count: formatNumber(count, locale) })
      : label;
  const countOf = (stage: BoardStage) => (counts === null ? undefined : stageCount(counts, stage));
  return (
    <label className="dw-filter-field" htmlFor={id}>
      <span>{t('tasks.filter.stage')}</span>
      <select
        id={id}
        value={value ?? ''}
        onChange={(event) => {
          const next = event.target.value;
          onChange(next === 'waiting' || next === 'working' || next === 'no-agent' || next === 'closed' ? next : null);
        }}
        data-testid="tasks.filter"
      >
        <option value="">{text(t('tasks.filter.stage.all'), counts === null ? undefined : counts.total)}</option>
        <option value="waiting">{text(t('tasks.board.stage.waiting'), countOf('waiting'))}</option>
        <option value="working">{text(t('tasks.board.stage.working'), countOf('working'))}</option>
        <option value="no-agent">{text(t('tasks.board.stage.no-agent'), countOf('no-agent'))}</option>
        <option value="closed">{text(t('tasks.board.stage.closed'), countOf('closed'))}</option>
      </select>
    </label>
  );
}

interface Place {
  readonly org: string;
  readonly wg: string;
}

/** The situation filter: every task, or the tasks of one situation. */
function SituationFilter({
  value,
  onChange,
}: {
  readonly value: Situation | null;
  readonly onChange: (value: Situation | null) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  return (
    <div className={FIELD}>
      <label htmlFor={id} className="text-sm">
        {t('tasks.filter.situation')}
      </label>
      <select
        id={id}
        className={SELECT}
        value={value ?? ''}
        onChange={(event) => onChange(isSituation(event.target.value) ? event.target.value : null)}
        data-testid="tasks.filter.situation"
      >
        <option value="">{t('tasks.filter.situation.all')}</option>
        {SITUATIONS.map((name) => (
          <option key={name} value={name}>
            {t(`attention.counter.${name}`)}
          </option>
        ))}
      </select>
    </div>
  );
}

export function OverviewScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const orgId = useId();
  const wgId = useId();
  const searchId = useId();
  const orderId = useId();
  const { state, userId } = useOrgView(org);
  const profile = useStore((store) => store.me.profile, app.store);
  // every organization of the user, the route's first
  const allKey = [org, ...meOrgs(profile).flatMap((item) => (item.org_id === org ? [] : [item.org_id]))].join(',');
  const all = useMemo(() => allKey.split(','), [allKey]);
  const selectAll = useMemo(() => selectLogs(allKey), [allKey]);
  const logs = useStore(selectAll, app.store);
  const directories = useDirectories(all);
  const [chosenOrg, setChosenOrg] = useState('');
  const directory = useDirectory(org, state !== null);
  const now = useNow(true, 30_000);
  const [params, setParams] = useSearchParams();
  const asked = params.get('situation');
  const situation = isSituation(asked) ? asked : null;
  const presentation: OverviewPresentation = params.get('view') === 'board' ? 'board' : 'list';
  const [filter, setFilter] = useState<string | null>(null);
  const [stage, setStage] = useState<BoardStage | null>(null);
  const [chosen, setChosen] = useState('');
  const [mine, setMine] = useState(false);
  const [search, setSearch] = useState('');
  const [tickets, setTickets] = useState<TicketFilterValues>(NO_FILTERS);
  const [order, setOrder] = useState<Order>('activity');
  // the organizations with a verified log (the others appear once verified); one when chosen
  const verified = all.filter((id) => logs.has(id));
  const shown = verified.includes(chosenOrg) ? [chosenOrg] : verified;
  const places: Place[] =
    userId === null
      ? []
      : shown.flatMap((id) => readableWorkgroups(logs.get(id)!, userId).map((wg) => ({ org: id, wg })));
  // a workgroup that is no longer readable or shown (rights or the organization changed meanwhile) falls back to all
  const place = places.find((item) => item.wg === chosen) ?? null;
  const visiblePlaces = place === null ? places : [place];
  const wgs = visiblePlaces.map((item) => item.wg);
  // The route organization owns the one live channel; visible workgroups of every other organization need the
  // Board's bounded fallback refresh instead.
  const fallbackWgs = visiblePlaces.filter((item) => item.org !== org).map((item) => item.wg);
  const listOrgs = place === null ? shown : [place.org];
  const key = hubKey(filter, tickets, order);
  const loaded = useTaskCounts(listOrgs, key, place?.wg ?? null, wgs);
  // until the route's log is verified and the user is known (two checks, KOR-32: the merged coverage of Vitest and
  // the browser counts each condition on its own)
  const choose = (next: Situation | null) => {
    const changed = new URLSearchParams(params);
    if (next === null) changed.delete('situation');
    else changed.set('situation', next);
    setParams(changed, { replace: true });
  };
  const choosePresentation = (next: OverviewPresentation) => {
    const changed = new URLSearchParams(params);
    if (next === 'list') changed.delete('view');
    else changed.set('view', next);
    setParams(changed);
  };
  const loading = (
    <p className="p-4" data-testid="tasks.loading">
      {t('tasks.loading')}
    </p>
  );
  if (state === null) return loading;
  if (userId === null) return loading;
  const several = verified.length > 1;
  // `directories` names every organization of `all`
  const orgName = (id: string) => directories.get(id)!.orgName ?? t('home.org.unnamed');
  const wgName = (id: string, wg: string) => {
    const label = directories.get(id)!.workgroups.get(wg) ?? t('tasks.wg.unnamed');
    return logs.get(id)!.writable(wg) ? label : t('tasks.overview.archived', { name: label });
  };
  const filtered =
    shown.length !== verified.length ||
    filter !== null ||
    stage !== null ||
    place !== null ||
    mine ||
    search.trim() !== '' ||
    ticketFiltered(tickets);
  const reset = () => {
    setChosenOrg('');
    setFilter(null);
    setStage(null);
    setChosen('');
    setMine(false);
    setSearch('');
    setTickets(NO_FILTERS);
    setOrder('activity');
  };
  const writable = writableWorkgroups(state, userId);
  const home = `/o/${encodeURIComponent(org)}`;
  const title = (
    <h1 className="self-start text-xl font-semibold" data-testid="tasks.overview.title">
      {t('tasks.overview.title')}
    </h1>
  );
  if (situation !== null) {
    const list = situationList(situation, userId, now);
    return (
      <main
        className="dw-simple-page dw-tasks mx-auto flex w-full max-w-3xl flex-col gap-4"
        data-testid="tasks.overview"
      >
        <div className="flex flex-col gap-1">
          {title}
          <p className="text-sm text-gray-700">{t('tasks.overview.intro')}</p>
        </div>
        <div className="flex flex-wrap items-end gap-x-4 gap-y-2" data-testid="tasks.filters">
          <SituationFilter value={situation} onChange={choose} />
        </div>
        <AttentionGroup
          org={org}
          category={list.category}
          filter={list.filter}
          title={t(`attention.counter.${situation}`)}
          empty={t(`tasks.situation.empty.${situation}`)}
          state={state}
          userId={userId}
          directory={directory}
          now={now}
        />
      </main>
    );
  }
  const advancedCount =
    (shown.length === verified.length ? 0 : 1) +
    (order === 'activity' ? 0 : 1) +
    Object.values(tickets).filter((value) => value.trim() !== '').length;
  return (
    <main className="dw-simple-page dw-tasks mx-auto flex w-full max-w-7xl flex-col gap-4" data-testid="tasks.overview">
      <div className="dw-tasks-head">
        <h1 data-testid="tasks.overview.title">{t('tasks.overview.title')}</h1>
        <div className="dw-tasks-tools">
          <CaptureForm org={org} wgs={writable} name={(wg) => wgName(org, wg)} />
          <div className="dw-view-switch" role="group" aria-label={t('tasks.view.label')}>
            <button
              type="button"
              aria-pressed={presentation === 'list'}
              onClick={() => choosePresentation('list')}
              data-testid="tasks.view.list"
            >
              {t('tasks.view.list')}
            </button>
            <button
              type="button"
              aria-pressed={presentation === 'board'}
              onClick={() => choosePresentation('board')}
              data-testid="tasks.view.board"
            >
              {t('tasks.view.board')}
            </button>
          </div>
        </div>
      </div>
      <div className="dw-card dw-tasks-filters" data-testid="tasks.filters">
        <label className="dw-filter-field dw-filter-search" htmlFor={searchId}>
          <span>{t('tasks.search.label')}</span>
          <input
            id={searchId}
            type="search"
            value={search}
            placeholder={t('tasks.search.placeholder')}
            onChange={(event) => setSearch(event.target.value)}
            data-testid="tasks.search"
          />
        </label>
        <label className="dw-filter-field" htmlFor={wgId}>
          <span>{t('tasks.filter.wg')}</span>
          <select
            id={wgId}
            value={place?.wg ?? ''}
            onChange={(event) => setChosen(event.target.value)}
            data-testid="tasks.filter.wg"
          >
            <option value="">{t('tasks.filter.wg.all')}</option>
            {places.map((item) => (
              <option key={item.wg} value={item.wg}>
                {several ? `${orgName(item.org)} · ${wgName(item.org, item.wg)}` : wgName(item.org, item.wg)}
              </option>
            ))}
          </select>
        </label>
        {presentation === 'list' ? <StageFilter value={stage} onChange={setStage} loaded={loaded} /> : null}
        <label className="dw-mine-filter">
          <input
            type="checkbox"
            checked={mine}
            onChange={(event) => setMine(event.target.checked)}
            data-testid="tasks.filter.mine"
          />
          {t('tasks.filter.mine')}
        </label>
      </div>
      <details className="dw-card dw-tasks-more" data-testid="tasks.filters.more" data-active={advancedCount}>
        <summary>
          {advancedCount === 0 ? t('tasks.filters.more') : t('tasks.filters.more-active', { count: advancedCount })}
        </summary>
        <div className="flex flex-col gap-4 border-t border-gray-200 p-4">
          <TaskCounters
            loaded={loaded}
            overview={tickets.overview}
            status={tickets.status}
            urgency={tickets.urgency}
            onOverview={(overview) => setTickets({ ...tickets, overview })}
            onStatus={(status) => setTickets({ ...tickets, status })}
            onUrgency={(urgency) => setTickets({ ...tickets, urgency })}
          />
          <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
            <StateFilter value={filter} onChange={setFilter} testId="tasks.filter.state" />
            <SituationFilter value={null} onChange={choose} />
            {several && (
              <div className={FIELD}>
                <label htmlFor={orgId} className="text-sm">
                  {t('tasks.filter.org')}
                </label>
                <select
                  id={orgId}
                  className={SELECT}
                  value={shown.length === 1 ? shown[0] : ''}
                  onChange={(event) => setChosenOrg(event.target.value)}
                  data-testid="tasks.filter.org"
                >
                  <option value="">{t('tasks.filter.org.all')}</option>
                  {verified.map((id) => (
                    <option key={id} value={id}>
                      {orgName(id)}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <div className={FIELD}>
              <label htmlFor={orderId} className="text-sm">
                {t('tasks.order.label')}
              </label>
              <select
                id={orderId}
                className={SELECT}
                value={order}
                onChange={(event) => setOrder(event.target.value as Order)}
                data-testid="tasks.order"
              >
                {ORDERS.map((value) => (
                  <option key={value} value={value}>
                    {t(`tasks.order.${value}`)}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <TicketFilters org={org} orgs={listOrgs} values={tickets} onChange={setTickets} />
        </div>
      </details>
      <TaskTable
        org={org}
        orgs={listOrgs}
        listId="tasks.overview"
        wgs={wgs}
        fallbackWgs={fallbackWgs}
        state={key}
        mine={mine ? userId : null}
        search={search}
        githubOrg={tickets.githubOrg}
        githubRepo={tickets.githubRepo}
        showWorkgroup
        presentation={presentation}
        listStage={stage}
        empty={
          filtered ? (
            <div className="flex flex-wrap items-center gap-2 text-gray-700">
              <p>{t('tasks.overview.no-match')}</p>
              <button type="button" className="min-h-11 underline" onClick={reset} data-testid="tasks.filter.reset">
                {t('tasks.filter.reset')}
              </button>
            </div>
          ) : (
            <div className="flex flex-col items-start gap-2 text-gray-700">
              <p>{t('tasks.overview.empty')}</p>
              <p>{t('tasks.overview.how')}</p>
              <Link
                className="flex min-h-11 items-center rounded bg-blue-700 px-4 text-white"
                to={home}
                data-testid="tasks.overview.create"
              >
                {t('tasks.overview.create')}
              </Link>
            </div>
          )
        }
      />
    </main>
  );
}
